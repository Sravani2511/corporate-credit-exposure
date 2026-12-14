"""DuckDB analytical store, baseline SQL join benchmark, and Power BI/Parquet exports."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import duckdb
import pandas as pd


class CreditDuckDBStore:
    """Manages DuckDB tables, baseline SQL comparisons, and BI mart exports."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = duckdb.connect(str(self.db_path))

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "CreditDuckDBStore":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def ingest_raw_tables(
        self,
        entities_df: pd.DataFrame,
        relationships_df: pd.DataFrame,
        loans_df: pd.DataFrame,
        wikidata_df: pd.DataFrame,
    ) -> None:
        """Load raw GLEIF L1/L2, SBA loans, and Wikidata link tables into DuckDB."""
        self.conn.register("_entities_df", entities_df)
        self.conn.register("_relationships_df", relationships_df)
        self.conn.register("_loans_df", loans_df)
        self.conn.register("_wikidata_df", wikidata_df)

        self.conn.execute("CREATE OR REPLACE TABLE gleif_entities AS SELECT * FROM _entities_df")
        self.conn.execute(
            "CREATE OR REPLACE TABLE gleif_relationships AS SELECT * FROM _relationships_df"
        )
        self.conn.execute("CREATE OR REPLACE TABLE sba_loans AS SELECT * FROM _loans_df")
        self.conn.execute("CREATE OR REPLACE TABLE wikidata_links AS SELECT * FROM _wikidata_df")

    def run_baseline_sql_benchmark(self) -> dict[str, Any]:
        """Measure baseline exact SQL join match rate and recursive CTE rollup latency."""
        exact_sql = """
        SELECT
            COUNT(*) AS total_loans,
            SUM(CASE WHEN e.lei IS NOT NULL THEN 1 ELSE 0 END) AS matched_loans,
            ROUND(
                100.0 * SUM(CASE WHEN e.lei IS NOT NULL THEN 1 ELSE 0 END) / NULLIF(COUNT(*), 0),
                2
            ) AS match_rate_pct
        FROM sba_loans l
        LEFT JOIN gleif_entities e
            ON LOWER(TRIM(l.borrower_name)) = LOWER(TRIM(e.legal_name))
        """
        row = self.conn.execute(exact_sql).fetchone()

        # Benchmark recursive SQL CTE across multi-tier parent relationships
        t0 = time.perf_counter()
        recursive_cte_sql = """
        WITH RECURSIVE ownership_tree AS (
            SELECT
                lei AS child_lei,
                lei AS ancestor_lei,
                0 AS depth
            FROM gleif_entities
            WHERE is_ultimate_parent = TRUE
            UNION ALL
            SELECT
                r.child_lei,
                t.ancestor_lei,
                t.depth + 1 AS depth
            FROM gleif_relationships r
            JOIN ownership_tree t
                ON r.parent_lei = t.child_lei
            WHERE t.depth < 6
        ),
        loan_matched AS (
            SELECT
                l.loan_id,
                l.gross_exposure_usd,
                l.probability_of_default,
                l.loan_status,
                e.lei AS entity_lei
            FROM sba_loans l
            JOIN gleif_entities e
                ON LOWER(TRIM(l.borrower_name)) = LOWER(TRIM(e.legal_name))
        )
        SELECT
            ot.ancestor_lei AS ultimate_parent_lei,
            COUNT(*) AS loan_count,
            SUM(lm.gross_exposure_usd) AS total_exposure_usd,
            SUM(lm.gross_exposure_usd * lm.probability_of_default)
                / NULLIF(SUM(lm.gross_exposure_usd), 0) AS weighted_pd
        FROM loan_matched lm
        JOIN ownership_tree ot
            ON lm.entity_lei = ot.child_lei
        GROUP BY ot.ancestor_lei
        """
        self.conn.execute(recursive_cte_sql).fetchdf()
        cte_latency_s = round(time.perf_counter() - t0, 4)

        return {
            "total_loans": int(row[0]),
            "baseline_matched_loans": int(row[1]),
            "baseline_match_rate_pct": float(row[2]),
            "baseline_recursive_cte_latency_s": cte_latency_s,
        }

    def save_resolved_loans(self, resolved_loans_df: pd.DataFrame) -> None:
        """Persist entity-resolved loan table in DuckDB."""
        self.conn.register("_resolved_df", resolved_loans_df)
        self.conn.execute(
            "CREATE OR REPLACE TABLE resolved_loans AS SELECT * FROM _resolved_df"
        )

    def save_parent_rollups(self, rollups_df: pd.DataFrame) -> None:
        """Persist SPARQL-computed parent exposure rollups for sub-second BI serving."""
        self.conn.register("_rollups_df", rollups_df)
        self.conn.execute(
            "CREATE OR REPLACE TABLE parent_exposure_rollups AS SELECT * FROM _rollups_df"
        )

    def save_shacl_report(self, shacl_df: pd.DataFrame) -> None:
        """Persist pySHACL validation findings in DuckDB."""
        self.conn.register("_shacl_df", shacl_df)
        self.conn.execute(
            "CREATE OR REPLACE TABLE shacl_validation_results AS SELECT * FROM _shacl_df"
        )

    def query_parent_rollups_fast(self) -> tuple[pd.DataFrame, float]:
        """Serve group-level delinquency and Weighted PD from materialized DuckDB view."""
        t0 = time.perf_counter()
        df = self.conn.execute(
            """
            SELECT
                p.ultimate_parent_lei,
                p.parent_name,
                p.naics_sector,
                p.credit_limit_usd,
                p.watchlist_flag,
                p.loan_count,
                p.subsidiary_count,
                p.total_exposure_usd,
                p.weighted_pd,
                p.delinquent_exposure_usd,
                p.delinquency_rate_pct,
                p.watchlist_exposure_usd,
                p.limit_utilization_pct,
                p.limit_breach_flag
            FROM parent_exposure_rollups p
            ORDER BY p.total_exposure_usd DESC
            """
        ).fetchdf()
        elapsed_s = round(time.perf_counter() - t0, 4)
        return df, elapsed_s

    def query_naics_concentration(self) -> pd.DataFrame:
        """Aggregate exposure, Weighted PD, and delinquency by NAICS sector."""
        return self.conn.execute(
            """
            SELECT
                naics_sector,
                COUNT(*) AS loan_count,
                COUNT(DISTINCT resolved_ultimate_parent_lei) AS parent_groups,
                ROUND(SUM(gross_exposure_usd), 2) AS total_exposure_usd,
                ROUND(
                    SUM(gross_exposure_usd * probability_of_default)
                    / NULLIF(SUM(gross_exposure_usd), 0),
                    4
                ) AS weighted_pd,
                ROUND(
                    100.0 * SUM(
                        CASE WHEN loan_status IN ('DELINQUENT', 'CHARGED_OFF')
                        THEN gross_exposure_usd ELSE 0 END
                    ) / NULLIF(SUM(gross_exposure_usd), 0),
                    2
                ) AS delinquency_rate_pct,
                ROUND(
                    SUM(CASE WHEN loan_status = 'WATCHLIST' THEN gross_exposure_usd ELSE 0 END),
                    2
                ) AS watchlist_exposure_usd
            FROM resolved_loans
            WHERE resolved_lei IS NOT NULL
            GROUP BY naics_sector
            ORDER BY total_exposure_usd DESC
            """
        ).fetchdf()

    def export_powerbi_marts(self, exports_dir: Path) -> dict[str, Path]:
        """Export star-schema CSV and Parquet files ready for Power BI / Streamlit."""
        exports_dir.mkdir(parents=True, exist_ok=True)
        outputs: dict[str, Path] = {}

        tables = {
            "fact_resolved_loans": "SELECT * FROM resolved_loans",
            "dim_gleif_entities": "SELECT * FROM gleif_entities",
            "dim_gleif_relationships": "SELECT * FROM gleif_relationships",
            "agg_parent_credit_exposure": "SELECT * FROM parent_exposure_rollups",
            "agg_naics_concentration": """
                SELECT
                    naics_sector,
                    COUNT(*) AS loan_count,
                    SUM(gross_exposure_usd) AS total_exposure_usd,
                    SUM(gross_exposure_usd * probability_of_default)
                        / NULLIF(SUM(gross_exposure_usd), 0) AS weighted_pd
                FROM resolved_loans
                WHERE resolved_lei IS NOT NULL
                GROUP BY naics_sector
            """,
        }

        for name, query in tables.items():
            csv_path = exports_dir / f"{name}.csv"
            parquet_path = exports_dir / f"{name}.parquet"
            df = self.conn.execute(query).fetchdf()
            df.to_csv(csv_path, index=False)
            df.to_parquet(parquet_path, index=False)
            outputs[name] = csv_path

        return outputs
