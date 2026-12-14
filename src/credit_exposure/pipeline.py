"""End-to-end Corporate Credit Exposure & Entity Resolution Engine pipeline."""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

import pandas as pd

from credit_exposure.config import (
    DEFAULT_DB_PATH,
    DEFAULT_GRAPH_PATH,
    DEFAULT_SHACL_PATH,
    EXPORTS_DIR,
    PipelineConfig,
    RAW_DATA_DIR,
)
from credit_exposure.data_generator import (
    generate_corporate_and_loan_data,
    save_generated_datasets,
)
from credit_exposure.data_sync import sync_real_datasets
from credit_exposure.duckdb_store import CreditDuckDBStore
from credit_exposure.entity_resolution import CorporateEntityResolver
from credit_exposure.knowledge_graph import build_corporate_credit_kg
from credit_exposure.real_data_loader import discover_real_files, load_real_gleif_and_sba
from credit_exposure.shacl_validator import ShaclValidationSummary, run_shacl_validation
from credit_exposure.sparql_rollups import compute_parent_rollups_sparql


@dataclass
class PipelineMetrics:
    data_source: str
    total_entities: int
    total_relationships: int
    total_loans: int
    baseline_sql_match_rate_pct: float
    baseline_recursive_cte_latency_s: float
    kg_resolved_match_rate_pct: float
    resolution_accuracy_pct: Optional[float]
    exact_matches: int
    normalized_matches: int
    wikidata_matches: int
    fuzzy_matches: int
    rdf_triple_count: int
    shacl_conforms: bool
    shacl_violation_count: int
    shacl_elapsed_s: float
    sparql_rollup_elapsed_s: float
    duckdb_serving_latency_s: float
    total_consolidated_exposure_usd: float
    portfolio_weighted_pd: float
    limit_breach_count: int


def _load_or_generate_raw(
    config: PipelineConfig,
    raw_dir: Path,
    regenerate: bool = False,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    ent_path = raw_dir / "gleif_level1_entities.csv"
    rel_path = raw_dir / "gleif_level2_relationships.csv"
    loan_path = raw_dir / "sba_commercial_loans.csv"
    wd_path = raw_dir / "wikidata_entity_links.csv"

    if regenerate or not all(p.exists() for p in (ent_path, rel_path, loan_path, wd_path)):
        datasets = generate_corporate_and_loan_data(
            n_trees=config.n_corporate_trees,
            n_loans=config.n_loans,
            seed=config.seed,
        )
        save_generated_datasets(datasets, raw_dir)
        return (
            datasets.entities,
            datasets.relationships,
            datasets.loans,
            datasets.wikidata_links,
        )

    return (
        pd.read_csv(ent_path, dtype={"naics_code": str, "primary_naics": str}),
        pd.read_csv(rel_path),
        pd.read_csv(loan_path, dtype={"naics_code": str}),
        pd.read_csv(wd_path),
    )


def _prune_kg_to_matched_trees(
    entities_df: pd.DataFrame,
    relationships_df: pd.DataFrame,
    resolved_loans_df: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Scope RDF/SHACL graph to corporate trees that actually hold resolved loans."""
    matched_parents = set(
        resolved_loans_df["resolved_ultimate_parent_lei"].dropna().astype(str).tolist()
    )
    matched_leis = set(resolved_loans_df["resolved_lei"].dropna().astype(str).tolist())
    if not matched_parents and not matched_leis:
        return entities_df.iloc[0:0].copy(), relationships_df.iloc[0:0].copy()

    kg_entities = entities_df[
        entities_df["ultimate_parent_lei"].isin(matched_parents)
        | entities_df["lei"].isin(matched_leis)
    ].copy()
    valid_leis = set(kg_entities["lei"].astype(str))
    kg_rels = relationships_df[
        relationships_df["child_lei"].astype(str).isin(valid_leis)
        & relationships_df["parent_lei"].astype(str).isin(valid_leis)
    ].copy()
    return kg_entities, kg_rels


def run_pipeline(
    config: Optional[PipelineConfig] = None,
    raw_dir: Path = RAW_DATA_DIR,
    regenerate: bool = False,
    save_ttl: bool = True,
    source: str = "synthetic",
    sync_real: bool = False,
    force_sync: bool = False,
    gleif_l1_paths: Optional[list[Path]] = None,
    gleif_l2_paths: Optional[list[Path]] = None,
    sba_paths: Optional[list[Path]] = None,
    country_filter: Optional[str] = "US",
    max_loans: Optional[int] = None,
    max_entities: Optional[int] = None,
    prune_kg: Optional[bool] = None,
) -> PipelineMetrics:
    """Execute ingestion, entity resolution, FIBO KG build, SHACL, SPARQL, and DuckDB export."""
    cfg = config or PipelineConfig()

    if sync_real:
        source = "real"
        manifest = sync_real_datasets(raw_dir / "real", force=force_sync)
        gleif_l1_paths = gleif_l1_paths or [Path(manifest.gleif_l1_csv)]
        gleif_l2_paths = gleif_l2_paths if gleif_l2_paths is not None else [Path(manifest.gleif_l2_csv)]
        sba_paths = sba_paths or [Path(p) for p in manifest.sba_files]

    if source == "real":
        discovered = discover_real_files(raw_dir)
        l1 = gleif_l1_paths or discovered["gleif_l1"]
        l2 = gleif_l2_paths if gleif_l2_paths is not None else discovered["gleif_l2"]
        sba = sba_paths or discovered["sba_loans"]
        datasets = load_real_gleif_and_sba(
            gleif_l1_paths=l1,
            gleif_l2_paths=l2,
            sba_paths=sba,
            country_filter=country_filter,
            max_loans=max_loans,
            max_entities=max_entities,
        )
        entities_df = datasets.entities
        relationships_df = datasets.relationships
        loans_df = datasets.loans
        wikidata_df = datasets.wikidata_links
        should_prune = True if prune_kg is None else prune_kg
    else:
        entities_df, relationships_df, loans_df, wikidata_df = _load_or_generate_raw(
            cfg, raw_dir=raw_dir, regenerate=regenerate
        )
        should_prune = False if prune_kg is None else prune_kg

    with CreditDuckDBStore(cfg.db_path) as store:
        store.ingest_raw_tables(entities_df, relationships_df, loans_df, wikidata_df)
        baseline = store.run_baseline_sql_benchmark()

        resolver = CorporateEntityResolver(
            entities_df=entities_df,
            wikidata_df=wikidata_df,
            fuzzy_threshold=cfg.fuzzy_threshold,
            use_live_wikidata=cfg.use_live_wikidata,
        )
        resolved_loans_df, res_summary = resolver.resolve_loans(loans_df)
        store.save_resolved_loans(resolved_loans_df)

        if should_prune:
            kg_entities, kg_rels = _prune_kg_to_matched_trees(
                entities_df, relationships_df, resolved_loans_df
            )
        else:
            kg_entities, kg_rels = entities_df, relationships_df

        graph = build_corporate_credit_kg(
            entities_df=kg_entities,
            relationships_df=kg_rels,
            resolved_loans_df=resolved_loans_df,
            wikidata_df=wikidata_df,
            save_path=cfg.graph_path if save_ttl else None,
        )

        shacl_summary: ShaclValidationSummary = run_shacl_validation(
            data_graph=graph,
            shacl_path=cfg.shacl_path,
        )
        store.save_shacl_report(shacl_summary.report_df)

        rollups_df, sparql_elapsed_s = compute_parent_rollups_sparql(graph)
        store.save_parent_rollups(rollups_df)

        served_df, serving_latency_s = store.query_parent_rollups_fast()
        store.export_powerbi_marts(cfg.exports_dir)

    total_exp = float(served_df["total_exposure_usd"].sum()) if len(served_df) else 0.0
    weighted_pd = (
        float((served_df["total_exposure_usd"] * served_df["weighted_pd"]).sum() / total_exp)
        if total_exp > 0
        else 0.0
    )
    breaches = int(served_df["limit_breach_flag"].sum()) if len(served_df) else 0

    metrics = PipelineMetrics(
        data_source=source,
        total_entities=len(entities_df),
        total_relationships=len(relationships_df),
        total_loans=len(loans_df),
        baseline_sql_match_rate_pct=baseline["baseline_match_rate_pct"],
        baseline_recursive_cte_latency_s=baseline["baseline_recursive_cte_latency_s"],
        kg_resolved_match_rate_pct=res_summary.match_rate_pct,
        resolution_accuracy_pct=res_summary.accuracy_against_ground_truth_pct,
        exact_matches=res_summary.exact_matches,
        normalized_matches=res_summary.normalized_matches,
        wikidata_matches=res_summary.wikidata_matches,
        fuzzy_matches=res_summary.fuzzy_matches,
        rdf_triple_count=len(graph),
        shacl_conforms=shacl_summary.conforms,
        shacl_violation_count=shacl_summary.violation_count,
        shacl_elapsed_s=shacl_summary.elapsed_s,
        sparql_rollup_elapsed_s=sparql_elapsed_s,
        duckdb_serving_latency_s=serving_latency_s,
        total_consolidated_exposure_usd=round(total_exp, 2),
        portfolio_weighted_pd=round(weighted_pd, 4),
        limit_breach_count=breaches,
    )

    cfg.exports_dir.mkdir(parents=True, exist_ok=True)
    (cfg.exports_dir / "pipeline_metrics.json").write_text(
        json.dumps(asdict(metrics), indent=2), encoding="utf-8"
    )
    return metrics


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run Corporate Credit Exposure & Entity Resolution pipeline."
    )
    parser.add_argument(
        "--source",
        choices=["synthetic", "real"],
        default="synthetic",
        help="Use 'synthetic' demo data or 'real' GLEIF Golden Copy + SBA FOIA CSVs in data/raw/.",
    )
    parser.add_argument("--gleif-l1", nargs="*", type=Path, help="Explicit GLEIF Level 1 CSV path(s).")
    parser.add_argument("--gleif-l2", nargs="*", type=Path, help="Explicit GLEIF Level 2 CSV path(s).")
    parser.add_argument("--sba-csv", nargs="*", type=Path, help="Explicit SBA 7(a)/504 FOIA CSV path(s).")
    parser.add_argument(
        "--country",
        type=str,
        default="US",
        help="Country code filter for GLEIF Level 1 (default: US; pass '' for all).",
    )
    parser.add_argument("--max-loans", type=int, default=None, help="Optional cap on SBA loans loaded.")
    parser.add_argument(
        "--max-entities", type=int, default=None, help="Optional cap on GLEIF entities loaded."
    )
    parser.add_argument("--trees", type=int, default=120, help="Number of synthetic corporate trees.")
    parser.add_argument("--loans", type=int, default=6000, help="Number of synthetic SBA loan records.")
    parser.add_argument("--seed", type=int, default=42, help="Random seed for synthetic mode.")
    parser.add_argument(
        "--regenerate",
        action="store_true",
        help="Force regeneration of synthetic GLEIF/SBA datasets.",
    )
    parser.add_argument(
        "--sync-real",
        action="store_true",
        help="Automatically fetch/update latest GLEIF L1/L2 + SBA FOIA CSVs and run pipeline.",
    )
    parser.add_argument(
        "--force-sync",
        action="store_true",
        help="Force re-download even if local sync_manifest.json matches upstream.",
    )
    parser.add_argument(
        "--live-wikidata",
        action="store_true",
        help="Query live Wikidata SPARQL endpoint for unresolved names.",
    )
    args = parser.parse_args()

    cfg = PipelineConfig(
        db_path=DEFAULT_DB_PATH,
        graph_path=DEFAULT_GRAPH_PATH,
        shacl_path=DEFAULT_SHACL_PATH,
        exports_dir=EXPORTS_DIR,
        n_corporate_trees=args.trees,
        n_loans=args.loans,
        seed=args.seed,
        use_live_wikidata=args.live_wikidata,
    )
    metrics = run_pipeline(
        config=cfg,
        regenerate=args.regenerate,
        source=args.source,
        sync_real=args.sync_real,
        force_sync=args.force_sync,
        gleif_l1_paths=args.gleif_l1,
        gleif_l2_paths=args.gleif_l2,
        sba_paths=args.sba_csv,
        country_filter=args.country or None,
        max_loans=args.max_loans,
        max_entities=args.max_entities,
    )
    print(json.dumps(asdict(metrics), indent=2))


if __name__ == "__main__":
    main()
