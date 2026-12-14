"""End-to-end integration tests for pipeline, SPARQL rollups, DuckDB, and exports."""

from rdflib import Graph

from credit_exposure.config import DEFAULT_SHACL_PATH, PipelineConfig
from credit_exposure.pipeline import run_pipeline
from credit_exposure.sparql_rollups import extract_corporate_tree_sparql


def test_end_to_end_pipeline_and_exports(tmp_path):
    cfg = PipelineConfig(
        db_path=tmp_path / "processed" / "credit.duckdb",
        graph_path=tmp_path / "processed" / "kg.ttl",
        shacl_path=DEFAULT_SHACL_PATH,
        exports_dir=tmp_path / "exports",
        n_corporate_trees=15,
        n_loans=500,
        seed=99,
    )

    metrics = run_pipeline(
        config=cfg,
        raw_dir=tmp_path / "raw",
        regenerate=True,
        save_ttl=True,
    )

    assert metrics.total_loans == 500
    assert 55.0 <= metrics.baseline_sql_match_rate_pct <= 75.0
    assert metrics.kg_resolved_match_rate_pct >= 94.0
    assert metrics.shacl_conforms is True
    assert metrics.duckdb_serving_latency_s < 0.4
    assert metrics.total_consolidated_exposure_usd > 0
    assert 0.0 < metrics.portfolio_weighted_pd < 0.5

    assert cfg.db_path.exists()
    assert cfg.graph_path.exists()
    assert (cfg.exports_dir / "agg_parent_credit_exposure.csv").exists()
    assert (cfg.exports_dir / "agg_parent_credit_exposure.parquet").exists()
    assert (cfg.exports_dir / "pipeline_metrics.json").exists()

    # Verify corporate tree extraction handles ultimate parents with 0 direct loans
    import pandas as pd

    rollups_df = pd.read_csv(cfg.exports_dir / "agg_parent_credit_exposure.csv")
    top_parent_lei = rollups_df["ultimate_parent_lei"].iloc[0]
    kg = Graph().parse(str(cfg.graph_path), format="turtle")
    tree_df = extract_corporate_tree_sparql(kg, top_parent_lei)
    assert len(tree_df) >= 2
    assert (tree_df["loan_count"] >= 0).all()
