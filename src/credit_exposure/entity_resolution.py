"""Multi-stage Entity Resolution combining canonicalization, Wikidata SPARQL, and RapidFuzz."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import pandas as pd
import requests
from rapidfuzz import fuzz, process

from credit_exposure.config import (
    LEGAL_SUFFIXES,
    PROCESSED_DATA_DIR,
    WIKIDATA_SPARQL_ENDPOINT,
)


_DBA_RE = re.compile(r"\b(D/?B/?A|TRADING AS|T/A)\b.*$", flags=re.IGNORECASE)
_PUNCT_RE = re.compile(r"[^A-Z0-9\s]")
_SPACE_RE = re.compile(r"\s+")
_SUFFIX_SET = set(LEGAL_SUFFIXES)


def normalize_company_name(name: str) -> str:
    """Normalize legal name by stripping DBA clauses, punctuation, and legal suffixes."""
    if not isinstance(name, str):
        return ""
    cleaned = name.upper().strip()
    cleaned = cleaned.replace("&", " AND ")
    cleaned = _DBA_RE.sub("", cleaned)
    cleaned = cleaned.replace(".", "")
    cleaned = _PUNCT_RE.sub(" ", cleaned)
    tokens = [tok for tok in _SPACE_RE.sub(" ", cleaned).strip().split(" ") if tok]

    # Strip trailing corporate suffixes iteratively (e.g. "Holdings Corp")
    while len(tokens) > 1 and tokens[-1] in _SUFFIX_SET:
        tokens.pop()
    return " ".join(tokens)


@dataclass
class ResolutionSummary:
    total_loans: int
    resolved_loans: int
    match_rate_pct: float
    exact_matches: int
    normalized_matches: int
    wikidata_matches: int
    fuzzy_matches: int
    accuracy_against_ground_truth_pct: Optional[float]


def query_live_wikidata_aliases(
    entity_names: list[str],
    endpoint: str = WIKIDATA_SPARQL_ENDPOINT,
    cache_path: Optional[Path] = PROCESSED_DATA_DIR / "wikidata_live_cache.json",
    timeout_s: int = 12,
    max_queries: int = 100,
) -> dict[str, dict[str, str]]:
    """Query live Wikidata SPARQL for corporate LEIs (P1278) & parent orgs (P749/P127)."""
    if not entity_names:
        return {}

    cached: dict[str, dict[str, str]] = {}
    if cache_path and cache_path.exists():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
        except Exception:
            cached = {}

    unique_names = []
    seen_norm = set()
    for name in entity_names:
        norm = normalize_company_name(name)
        if norm and norm not in cached and norm not in seen_norm:
            seen_norm.add(norm)
            unique_names.append(name.strip())

    # Batch in groups of 20 labels up to max_queries
    to_fetch = unique_names[:max_queries]
    headers = {
        "Accept": "application/sparql-results+json",
        "User-Agent": "CreditExposureKG/0.1 (entity-resolution-research)",
    }

    for i in range(0, len(to_fetch), 20):
        batch = to_fetch[i : i + 20]
        escaped = [n.replace("\\", "").replace('"', "") for n in batch if n]
        if not escaped:
            continue
        values_clause = " ".join(f'"{n}"@en' for n in escaped)
        query = f"""
        SELECT ?label ?item ?lei ?parentLabel ?parentLei WHERE {{
          VALUES ?label {{ {values_clause} }}
          ?item rdfs:label|skos:altLabel ?label .
          OPTIONAL {{ ?item wdt:P1278 ?lei . }}
          OPTIONAL {{
            ?item wdt:P749|wdt:P127 ?parent .
            OPTIONAL {{ ?parent wdt:P1278 ?parentLei . }}
            ?parent rdfs:label ?parentLabel .
            FILTER(LANG(?parentLabel) = "en")
          }}
        }}
        LIMIT 100
        """
        try:
            resp = requests.get(
                endpoint,
                params={"query": query, "format": "json"},
                headers=headers,
                timeout=timeout_s,
            )
            resp.raise_for_status()
            data = resp.json()
            for binding in data.get("results", {}).get("bindings", []):
                lbl = binding.get("label", {}).get("value", "")
                norm = normalize_company_name(lbl)
                if not norm:
                    continue
                cached[norm] = {
                    "qid": binding.get("item", {}).get("value", "").rsplit("/", 1)[-1],
                    "lei": binding.get("lei", {}).get("value", ""),
                    "parent_label": binding.get("parentLabel", {}).get("value", ""),
                    "parent_lei": binding.get("parentLei", {}).get("value", ""),
                }
        except Exception:
            break

    if cache_path and to_fetch:
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(json.dumps(cached, indent=2), encoding="utf-8")
        except Exception:
            pass

    return cached


class CorporateEntityResolver:
    """Resolves noisy SBA borrower names to GLEIF Legal Entities & Ultimate Parents."""

    def __init__(
        self,
        entities_df: pd.DataFrame,
        wikidata_df: Optional[pd.DataFrame] = None,
        fuzzy_threshold: float = 84.0,
        use_live_wikidata: bool = False,
    ) -> None:
        self.fuzzy_threshold = fuzzy_threshold
        self.use_live_wikidata = use_live_wikidata

        self.entities_df = entities_df.copy()
        self.entities_df["norm_name"] = self.entities_df["legal_name"].map(normalize_company_name)
        self.entities_df["state_code"] = self.entities_df["jurisdiction"].astype(str).str[-2:]

        # Lookup indexes
        self.lei_map: dict[str, dict] = {}
        self.raw_exact_map: dict[str, dict] = {}
        self.norm_exact_map: dict[str, dict] = {}
        self.by_state_choices: dict[str, list[tuple[str, dict]]] = {}
        self.by_token_choices: dict[str, list[tuple[str, dict]]] = {}
        self.all_choices: list[tuple[str, dict]] = []

        for rec in self.entities_df.to_dict("records"):
            self.lei_map[str(rec["lei"])] = rec
            raw_key = str(rec["legal_name"]).strip().lower()
            norm_key = rec["norm_name"]
            self.raw_exact_map.setdefault(raw_key, rec)
            if norm_key:
                self.norm_exact_map.setdefault(norm_key, rec)
                self.all_choices.append((norm_key, rec))
                self.by_state_choices.setdefault(rec["state_code"], []).append((norm_key, rec))
                first_tok = norm_key.split(" ", 1)[0]
                if len(first_tok) >= 2:
                    self.by_token_choices.setdefault(first_tok, []).append((norm_key, rec))

        # Wikidata / Linked Data alias index (trade aliases + former names -> LEI)
        self.wikidata_alias_map: dict[str, dict] = {}
        if wikidata_df is not None and len(wikidata_df) > 0:
            for wd in wikidata_df.to_dict("records"):
                ent = self.lei_map.get(str(wd["lei"]))
                if not ent:
                    continue
                ent_with_lei = {**ent, "wikidata_qid": wd.get("wikidata_qid", "")}
                for col in ("trade_alias", "former_name", "canonical_label"):
                    val = wd.get(col)
                    if isinstance(val, str) and val.strip():
                        norm_alias = normalize_company_name(val)
                        self.wikidata_alias_map.setdefault(norm_alias, ent_with_lei)
                        self.wikidata_alias_map.setdefault(val.strip().lower(), ent_with_lei)

    def _fuzzy_match_candidates(
        self,
        norm_b: str,
        b_state: str,
    ) -> Optional[tuple[dict, float]]:
        # 1. Fast first-token + state block when catalog is large
        first_tok = norm_b.split(" ", 1)[0] if norm_b else ""
        token_bucket = self.by_token_choices.get(first_tok, [])
        if token_bucket:
            cand_names = [item[0] for item in token_bucket]
            hit = process.extractOne(norm_b, cand_names, scorer=fuzz.token_set_ratio)
            if hit and hit[1] >= self.fuzzy_threshold:
                return token_bucket[hit[2]][1], round(hit[1] / 100.0, 4)

        # 2. State-blocked fuzzy matching (bounded for massive real GLEIF tables)
        state_bucket = self.by_state_choices.get(b_state, [])
        if state_bucket and len(state_bucket) <= 5000:
            cand_names = [item[0] for item in state_bucket]
            hit = process.extractOne(norm_b, cand_names, scorer=fuzz.token_set_ratio)
            if hit and hit[1] >= self.fuzzy_threshold:
                return state_bucket[hit[2]][1], round(hit[1] / 100.0, 4)

        # 3. Global fallback on small/medium catalogs
        if len(self.all_choices) <= 5000:
            cand_names = [item[0] for item in self.all_choices]
            hit = process.extractOne(norm_b, cand_names, scorer=fuzz.token_sort_ratio)
            if hit and hit[1] >= max(self.fuzzy_threshold + 4.0, 88.0):
                return self.all_choices[hit[2]][1], round(hit[1] / 100.0, 4)

        return None

    def resolve_loans(self, loans_df: pd.DataFrame) -> tuple[pd.DataFrame, ResolutionSummary]:
        """Resolve all loan borrower names to GLEIF LEIs and ultimate parents."""
        resolved_rows: list[dict] = []
        counts = {
            "EXACT_SQL": 0,
            "CANONICAL_NORM": 0,
            "WIKIDATA_LINKED": 0,
            "FUZZY_TOKEN": 0,
            "UNRESOLVED": 0,
        }

        cache: dict[tuple[str, str], tuple[Optional[dict], str, float]] = {}
        unmatched_names: list[str] = []

        for row in loans_df.to_dict("records"):
            b_name = str(row["borrower_name"]).strip()
            b_state = str(row.get("borrower_state", "")).strip()
            key = (b_name, b_state)

            if key not in cache:
                matched_ent: Optional[dict] = None
                method = "UNRESOLVED"
                confidence = 0.0

                raw_hit = self.raw_exact_map.get(b_name.lower())
                if raw_hit is not None:
                    matched_ent = raw_hit
                    method = "EXACT_SQL"
                    confidence = 1.0
                else:
                    norm_b = normalize_company_name(b_name)
                    norm_hit = self.norm_exact_map.get(norm_b)
                    if norm_hit is not None:
                        matched_ent = norm_hit
                        method = "CANONICAL_NORM"
                        confidence = 0.97
                    else:
                        wd_hit = self.wikidata_alias_map.get(norm_b) or self.wikidata_alias_map.get(
                            b_name.lower()
                        )
                        if wd_hit is not None:
                            matched_ent = wd_hit
                            method = "WIKIDATA_LINKED"
                            confidence = 0.95
                        else:
                            fuzzy_hit = self._fuzzy_match_candidates(norm_b, b_state)
                            if fuzzy_hit is not None:
                                matched_ent, confidence = fuzzy_hit
                                method = "FUZZY_TOKEN"
                            else:
                                unmatched_names.append(b_name)

                cache[key] = (matched_ent, method, confidence)

            matched_ent, method, confidence = cache[key]
            resolved_rows.append(
                {
                    **row,
                    "resolved_lei": matched_ent["lei"] if matched_ent else None,
                    "resolved_legal_name": matched_ent["legal_name"] if matched_ent else None,
                    "resolved_ultimate_parent_lei": (
                        matched_ent["ultimate_parent_lei"] if matched_ent else None
                    ),
                    "resolution_method": method,
                    "resolution_confidence": confidence,
                }
            )

        # Optional live Wikidata SPARQL pass for still-unresolved borrowers
        if self.use_live_wikidata and unmatched_names:
            wd_live = query_live_wikidata_aliases(unmatched_names)
            for row in resolved_rows:
                if row["resolved_lei"] is not None:
                    continue
                norm_b = normalize_company_name(str(row["borrower_name"]))
                wd_info = wd_live.get(norm_b)
                if not wd_info:
                    continue
                ent = (
                    self.lei_map.get(wd_info.get("lei", ""))
                    or self.lei_map.get(wd_info.get("parent_lei", ""))
                    or self.norm_exact_map.get(normalize_company_name(wd_info.get("parent_label", "")))
                )
                if ent is not None:
                    row["resolved_lei"] = ent["lei"]
                    row["resolved_legal_name"] = ent["legal_name"]
                    row["resolved_ultimate_parent_lei"] = ent["ultimate_parent_lei"]
                    row["resolution_method"] = "WIKIDATA_LINKED"
                    row["resolution_confidence"] = 0.92

        for row in resolved_rows:
            counts[row["resolution_method"]] += 1

        resolved_df = pd.DataFrame(resolved_rows)
        total = len(resolved_df)
        matched_total = int(resolved_df["resolved_lei"].notna().sum())
        match_rate = round(100.0 * matched_total / max(total, 1), 2)

        acc: Optional[float] = None
        if "true_entity_lei" in resolved_df.columns:
            evaluable = resolved_df[resolved_df["true_entity_lei"].notna()]
            if len(evaluable) > 0:
                correct = (evaluable["resolved_lei"] == evaluable["true_entity_lei"]).sum()
                acc = round(100.0 * float(correct) / len(evaluable), 2)

        summary = ResolutionSummary(
            total_loans=total,
            resolved_loans=matched_total,
            match_rate_pct=match_rate,
            exact_matches=counts["EXACT_SQL"],
            normalized_matches=counts["CANONICAL_NORM"],
            wikidata_matches=counts["WIKIDATA_LINKED"],
            fuzzy_matches=counts["FUZZY_TOKEN"],
            accuracy_against_ground_truth_pct=acc,
        )
        return resolved_df, summary
