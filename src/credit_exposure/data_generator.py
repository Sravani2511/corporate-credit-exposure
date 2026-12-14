"""Realistic synthetic GLEIF Level 1/2 + SBA commercial loan dataset generator.

Also supports loading user-supplied CSV files when pointed at real GLEIF / SBA exports.
"""

from __future__ import annotations

import random
import string
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Tuple

import numpy as np
import pandas as pd


NAICS_SECTORS: dict[str, tuple[str, list[str]]] = {
    "31-33": ("Manufacturing", ["332710", "334413", "336411", "325412"]),
    "42": ("Wholesale Trade", ["423830", "424410", "423450"]),
    "48-49": ("Transportation & Warehousing", ["484121", "493110", "488510"]),
    "51": ("Information & Software", ["511210", "518210", "517311"]),
    "54": ("Professional & Technical Services", ["541511", "541330", "541611"]),
    "62": ("Healthcare & Social Assistance", ["621111", "621511", "622110"]),
    "23": ("Construction", ["236220", "237310", "238210"]),
    "72": ("Accommodation & Food Services", ["721110", "722511"]),
}

ROOT_PREFIXES = [
    "Apex", "Beacon", "Crestview", "Delta", "Evergreen", "Frontier", "Granite",
    "Harbor", "Ironclad", "Keystone", "Liberty", "Meridian", "Northstar", "Oakridge",
    "Pinnacle", "Quantum", "Redwood", "Summit", "Titan", "Vanguard", "Westward",
    "Zenith", "Atlas", "Cascade", "Horizon", "Monarch", "Pacific", "Sterling",
]

ROOT_CORES = [
    "Industries", "Logistics", "Biotech", "Systems", "Manufacturing", "Capital",
    "Energy", "MedTech", "Materials", "Foods", "Aerospace", "Dynamics",
    "Semiconductor", "Infrastructure", "Health", "Technologies",
]

LEGAL_FORMS = ["Inc.", "Corp.", "LLC", "Holdings Inc.", "Group Ltd.", "Corporation"]

SUB_DIVISIONS = [
    "North America", "Midwest", "Operations", "Distribution", "Services",
    "Solutions", "Components", "Supply Chain", "Labs", "Regional",
]

US_STATES = ["CA", "TX", "NY", "IL", "FL", "OH", "PA", "WA", "NC", "GA", "MA", "NJ"]


def _make_lei(rng: random.Random) -> str:
    prefix = "".join(rng.choices(string.ascii_uppercase + string.digits, k=18))
    digits = "".join(rng.choices(string.digits, k=2))
    return f"{prefix}{digits}"


@dataclass
class GeneratedDatasets:
    entities: pd.DataFrame
    relationships: pd.DataFrame
    loans: pd.DataFrame
    wikidata_links: pd.DataFrame


def generate_corporate_and_loan_data(
    n_trees: int = 120,
    n_loans: int = 6000,
    seed: int = 42,
) -> GeneratedDatasets:
    """Generate multi-tier GLEIF L1/L2 ownership trees, Wikidata aliases, and SBA loans."""
    rng = random.Random(seed)
    np_rng = np.random.default_rng(seed)

    entities_rows: list[dict] = []
    rel_rows: list[dict] = []
    wikidata_rows: list[dict] = []
    used_leis: set[str] = set()

    def next_lei() -> str:
        lei = _make_lei(rng)
        while lei in used_leis:
            lei = _make_lei(rng)
        used_leis.add(lei)
        return lei

    sector_keys = list(NAICS_SECTORS.keys())
    subsidiary_pool: list[dict] = []

    for tree_idx in range(n_trees):
        root_prefix = ROOT_PREFIXES[tree_idx % len(ROOT_PREFIXES)]
        root_core = ROOT_CORES[(tree_idx * 3 + tree_idx // len(ROOT_PREFIXES)) % len(ROOT_CORES)]
        suffix = f" {tree_idx // len(ROOT_PREFIXES) + 1}" if tree_idx >= len(ROOT_PREFIXES) else ""
        root_name = f"{root_prefix} {root_core}{suffix} Holdings Corp."
        root_lei = next_lei()

        sector_code = sector_keys[tree_idx % len(sector_keys)]
        sector_name, naics_list = NAICS_SECTORS[sector_code]
        primary_naics = rng.choice(naics_list)
        state = rng.choice(US_STATES)

        # Ultimate parent credit limit between $8M and $65M
        credit_limit = round(float(np_rng.uniform(8_000_000, 65_000_000)), 2)
        is_parent_watchlist = rng.random() < 0.12

        root_qid = f"Q{100000 + tree_idx * 17}"
        root_brand = f"{root_prefix}{root_core}{suffix}".replace(" ", "")

        entities_rows.append(
            {
                "lei": root_lei,
                "legal_name": root_name,
                "jurisdiction": f"US-{state}",
                "entity_status": "ACTIVE",
                "tier": 0,
                "is_ultimate_parent": True,
                "ultimate_parent_lei": root_lei,
                "primary_naics": primary_naics,
                "naics_sector": sector_name,
                "credit_limit_usd": credit_limit,
                "watchlist_flag": is_parent_watchlist,
                "wikidata_qid": root_qid,
            }
        )

        # Tier 1 -> Tier 2 -> optional Tier 3 subsidiaries (2 to 4 tiers deep)
        n_t1 = rng.randint(2, 4)
        for t1_i in range(n_t1):
            t1_lei = next_lei()
            div1 = SUB_DIVISIONS[(tree_idx + t1_i) % len(SUB_DIVISIONS)]
            t1_form = rng.choice(LEGAL_FORMS)
            t1_name = f"{root_prefix} {div1} {t1_form}"
            if suffix:
                t1_name = f"{root_prefix}{suffix} {div1} {t1_form}"
            t1_state = rng.choice(US_STATES)
            t1_naics = rng.choice(naics_list)
            t1_qid = f"Q{200000 + tree_idx * 50 + t1_i}"
            t1_brand = f"{root_prefix}{div1.replace(' ', '')} {suffix}".strip()

            entities_rows.append(
                {
                    "lei": t1_lei,
                    "legal_name": t1_name,
                    "jurisdiction": f"US-{t1_state}",
                    "entity_status": "ACTIVE",
                    "tier": 1,
                    "is_ultimate_parent": False,
                    "ultimate_parent_lei": root_lei,
                    "primary_naics": t1_naics,
                    "naics_sector": sector_name,
                    "credit_limit_usd": 0.0,
                    "watchlist_flag": is_parent_watchlist or (rng.random() < 0.05),
                    "wikidata_qid": t1_qid,
                }
            )
            rel_rows.append(
                {
                    "child_lei": t1_lei,
                    "parent_lei": root_lei,
                    "relationship_type": "IS_DIRECTLY_CONSOLIDATED_BY",
                    "ownership_pct": round(float(rng.uniform(75.0, 100.0)), 2),
                }
            )
            wikidata_rows.append(
                {
                    "wikidata_qid": t1_qid,
                    "lei": t1_lei,
                    "parent_qid": root_qid,
                    "canonical_label": t1_name,
                    "trade_alias": f"{t1_brand} Co",
                    "former_name": f"{root_prefix} {div1} Legacy Partners",
                }
            )
            subsidiary_pool.append(entities_rows[-1])

            n_t2 = rng.randint(1, 3)
            for t2_i in range(n_t2):
                t2_lei = next_lei()
                t2_state = rng.choice(US_STATES)
                t2_form = rng.choice(["LLC", "Inc.", "LP"])
                t2_name = f"{root_prefix} {div1} {t2_state} Unit {t2_i + 1} {t2_form}"
                if suffix:
                    t2_name = f"{root_prefix}{suffix} {div1} {t2_state} {t2_i + 1} {t2_form}"
                t2_qid = f"Q{500000 + tree_idx * 100 + t1_i * 10 + t2_i}"
                t2_trade = f"{root_brand}-{t2_state}{t2_i + 1} Operations"

                entities_rows.append(
                    {
                        "lei": t2_lei,
                        "legal_name": t2_name,
                        "jurisdiction": f"US-{t2_state}",
                        "entity_status": "ACTIVE",
                        "tier": 2,
                        "is_ultimate_parent": False,
                        "ultimate_parent_lei": root_lei,
                        "primary_naics": rng.choice(naics_list),
                        "naics_sector": sector_name,
                        "credit_limit_usd": 0.0,
                        "watchlist_flag": is_parent_watchlist or (rng.random() < 0.06),
                        "wikidata_qid": t2_qid,
                    }
                )
                rel_rows.append(
                    {
                        "child_lei": t2_lei,
                        "parent_lei": t1_lei,
                        "relationship_type": "IS_DIRECTLY_CONSOLIDATED_BY",
                        "ownership_pct": round(float(rng.uniform(55.0, 100.0)), 2),
                    }
                )
                wikidata_rows.append(
                    {
                        "wikidata_qid": t2_qid,
                        "lei": t2_lei,
                        "parent_qid": t1_qid,
                        "canonical_label": t2_name,
                        "trade_alias": t2_trade,
                        "former_name": f"{t2_state} {root_core} Sub-{t2_i + 1}",
                    }
                )
                subsidiary_pool.append(entities_rows[-1])

                # Occasional Tier 3 (3-hop depth from ultimate parent)
                if rng.random() < 0.4:
                    t3_lei = next_lei()
                    t3_state = rng.choice(US_STATES)
                    t3_name = f"{root_prefix} {t3_state} Field Ops {t2_i + 1} LLC"
                    if suffix:
                        t3_name = f"{root_prefix}{suffix} {t3_state} Field {t2_i + 1} LLC"
                    t3_qid = f"Q{800000 + tree_idx * 100 + t1_i * 10 + t2_i}"
                    entities_rows.append(
                        {
                            "lei": t3_lei,
                            "legal_name": t3_name,
                            "jurisdiction": f"US-{t3_state}",
                            "entity_status": "ACTIVE",
                            "tier": 3,
                            "is_ultimate_parent": False,
                            "ultimate_parent_lei": root_lei,
                            "primary_naics": rng.choice(naics_list),
                            "naics_sector": sector_name,
                            "credit_limit_usd": 0.0,
                            "watchlist_flag": is_parent_watchlist or (rng.random() < 0.08),
                            "wikidata_qid": t3_qid,
                        }
                    )
                    rel_rows.append(
                        {
                            "child_lei": t3_lei,
                            "parent_lei": t2_lei,
                            "relationship_type": "IS_DIRECTLY_CONSOLIDATED_BY",
                            "ownership_pct": round(float(rng.uniform(51.0, 100.0)), 2),
                        }
                    )
                    wikidata_rows.append(
                        {
                            "wikidata_qid": t3_qid,
                            "lei": t3_lei,
                            "parent_qid": t2_qid,
                            "canonical_label": t3_name,
                            "trade_alias": f"{root_brand} Field {t3_state}",
                            "former_name": f"{t3_state} Regional Works {t2_i + 1}",
                        }
                    )
                    subsidiary_pool.append(entities_rows[-1])

    entities_df = pd.DataFrame(entities_rows)
    rel_df = pd.DataFrame(rel_rows)
    wikidata_df = pd.DataFrame(wikidata_rows)
    alias_lookup = wikidata_df.set_index("lei").to_dict("index")

    # Generate SBA commercial loan records with realistic match noise:
    # ~64% exact legal name match, ~22% fuzzy/DBA/suffix variant,
    # ~11% Wikidata trade alias / former name, ~3% unlinked noise
    loan_rows: list[dict] = []
    start_dt = date(2021, 1, 1)

    for loan_idx in range(n_loans):
        ent = rng.choice(subsidiary_pool)
        legal_name = ent["legal_name"]
        lei = ent["lei"]
        p = rng.random()

        if p < 0.64:
            # Exact SQL join match
            borrower_name = legal_name
            match_category = "EXACT"
            true_lei = lei
        elif p < 0.86:
            # Fuzzy / legal suffix / DBA / punctuation variation
            variant_type = rng.choice(["suffix", "dba", "ampersand", "punct"])
            base = legal_name
            if variant_type == "suffix":
                borrower_name = (
                    base.replace("Inc.", "Incorporated")
                    .replace("Corp.", "Corporation")
                    .replace("LLC", "L.L.C.")
                    .replace("Ltd.", "Limited")
                )
            elif variant_type == "dba":
                stem = base.rsplit(" ", 1)[0]
                borrower_name = f"{stem} DBA {ent['jurisdiction'][-2:]} Ops"
            elif variant_type == "ampersand":
                borrower_name = base.replace(" ", "  ").upper().replace("INC.", "INC")
            else:
                borrower_name = base.replace(".", "").replace(",", "") + " Co"
            match_category = "FUZZY_NORM"
            true_lei = lei
        elif p < 0.97:
            # Brand / trade alias or former name resolved via Wikidata SPARQL link
            wd_info = alias_lookup.get(lei)
            if wd_info:
                borrower_name = wd_info["trade_alias"] if rng.random() < 0.65 else wd_info["former_name"]
            else:
                borrower_name = legal_name
            match_category = "WIKIDATA_ALIAS"
            true_lei = lei
        else:
            # Unmatched standalone small business (realistic ~3% residual)
            borrower_name = f"Independent Corner Shop #{loan_idx} LLC"
            match_category = "UNLINKED"
            true_lei = None

        # Loan exposure & risk attributes
        gross_exposure = round(float(np_rng.lognormal(mean=12.6, sigma=0.85)), 2)
        gross_exposure = float(min(max(gross_exposure, 25_000.0), 5_000_000.0))

        # Higher PD & delinquency if entity or parent is watchlisted
        if ent["watchlist_flag"]:
            pd_val = round(float(np_rng.uniform(0.06, 0.28)), 4)
            status = rng.choices(
                ["CURRENT", "WATCHLIST", "DELINQUENT", "CHARGED_OFF"],
                weights=[0.30, 0.40, 0.22, 0.08],
            )[0]
        else:
            pd_val = round(float(np_rng.uniform(0.005, 0.065)), 4)
            status = rng.choices(
                ["CURRENT", "WATCHLIST", "DELINQUENT", "CHARGED_OFF"],
                weights=[0.84, 0.09, 0.05, 0.02],
            )[0]

        orig_date = start_dt + timedelta(days=rng.randint(0, 1400))
        loan_rows.append(
            {
                "loan_id": f"SBA-{1000000 + loan_idx}",
                "borrower_name": borrower_name,
                "borrower_state": ent["jurisdiction"][-2:],
                "naics_code": ent["primary_naics"],
                "naics_sector": ent["naics_sector"],
                "gross_exposure_usd": gross_exposure,
                "probability_of_default": pd_val,
                "loan_status": status,
                "origination_date": orig_date.isoformat(),
                "true_entity_lei": true_lei,
                "expected_match_category": match_category,
            }
        )

    loans_df = pd.DataFrame(loan_rows)
    return GeneratedDatasets(
        entities=entities_df,
        relationships=rel_df,
        loans=loans_df,
        wikidata_links=wikidata_df,
    )


def save_generated_datasets(datasets: GeneratedDatasets, raw_dir: Path) -> dict[str, Path]:
    """Persist generated GLEIF L1/L2, SBA loans, and Wikidata cache CSVs."""
    raw_dir.mkdir(parents=True, exist_ok=True)
    paths = {
        "entities": raw_dir / "gleif_level1_entities.csv",
        "relationships": raw_dir / "gleif_level2_relationships.csv",
        "loans": raw_dir / "sba_commercial_loans.csv",
        "wikidata": raw_dir / "wikidata_entity_links.csv",
    }
    datasets.entities.to_csv(paths["entities"], index=False)
    datasets.relationships.to_csv(paths["relationships"], index=False)
    datasets.loans.to_csv(paths["loans"], index=False)
    datasets.wikidata_links.to_csv(paths["wikidata"], index=False)
    return paths
