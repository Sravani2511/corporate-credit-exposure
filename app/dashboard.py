"""Executive Credit Risk & Corporate Entity Resolution Dashboard (Streamlit)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import altair as alt
import duckdb
import pandas as pd
import streamlit as st
from rdflib import Graph

# Ensure src/ is importable when launched via `streamlit run app/dashboard.py`
ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from credit_exposure.config import (  # noqa: E402
    DEFAULT_DB_PATH,
    DEFAULT_GRAPH_PATH,
    EXPORTS_DIR,
    PipelineConfig,
    RAW_DATA_DIR,
)
from credit_exposure.pipeline import run_pipeline  # noqa: E402
from credit_exposure.sparql_rollups import extract_corporate_tree_sparql  # noqa: E402

st.set_page_config(
    page_title="Corporate Credit Exposure & Entity Resolution Engine",
    page_icon="🏦",
    layout="wide",
)


@st.cache_data(show_spinner=False)
def load_dashboard_data(db_path_str: str, metrics_path_str: str) -> dict:
    conn = duckdb.connect(db_path_str, read_only=True)
    try:
        rollups = conn.execute(
            "SELECT * FROM parent_exposure_rollups ORDER BY total_exposure_usd DESC"
        ).fetchdf()
        loans = conn.execute("SELECT * FROM resolved_loans").fetchdf()
        entities = conn.execute("SELECT * FROM gleif_entities").fetchdf()
        relationships = conn.execute("SELECT * FROM gleif_relationships").fetchdf()
        shacl_df = conn.execute("SELECT * FROM shacl_validation_results").fetchdf()
    finally:
        conn.close()

    metrics = json.loads(Path(metrics_path_str).read_text(encoding="utf-8"))
    return {
        "rollups": rollups,
        "loans": loans,
        "entities": entities,
        "relationships": relationships,
        "shacl": shacl_df,
        "metrics": metrics,
    }


@st.cache_resource(show_spinner=False)
def load_rdf_graph(ttl_path_str: str) -> Graph | None:
    path = Path(ttl_path_str)
    if not path.exists():
        return None
    g = Graph()
    g.parse(str(path), format="turtle")
    return g


def main() -> None:
    st.title("Corporate Credit Exposure & Entity Resolution Engine")
    st.caption(
        "GLEIF Level 1/2 Ownership + SBA Commercial Loans | DuckDB + FIBO RDF/SPARQL + pySHACL"
    )

    metrics_path = EXPORTS_DIR / "pipeline_metrics.json"
    if not DEFAULT_DB_PATH.exists() or not metrics_path.exists():
        st.warning("Pipeline outputs not found yet. Generating initial dataset & Knowledge Graph...")
        with st.spinner("Running end-to-end credit risk & RDF pipeline..."):
            run_pipeline(regenerate=True)
        st.cache_data.clear()

    with st.sidebar:
        st.header("Pipeline Controls")
        if st.button("Auto-Sync Live GLEIF + SBA Data", width="stretch"):
            with st.spinner("Syncing latest GLEIF Golden Copy + SBA FOIA & rebuilding KG..."):
                cfg = PipelineConfig(use_live_wikidata=True)
                run_pipeline(config=cfg, sync_real=True, country_filter="US")
            st.cache_data.clear()
            st.cache_resource.clear()
            st.rerun()

        if st.button("Re-run Synthetic Demo", width="stretch"):
            with st.spinner("Rebuilding DuckDB + FIBO Knowledge Graph + pySHACL..."):
                run_pipeline(regenerate=True)
            st.cache_data.clear()
            st.cache_resource.clear()
            st.rerun()

        data = load_dashboard_data(str(DEFAULT_DB_PATH), str(metrics_path))
        rollups_df: pd.DataFrame = data["rollups"]
        loans_df: pd.DataFrame = data["loans"]
        entities_df: pd.DataFrame = data["entities"]
        shacl_df: pd.DataFrame = data["shacl"]
        metrics: dict = data["metrics"]

        st.info(f"Active Source: **{metrics.get('data_source', 'synthetic').upper()}**")
        manifest_path = RAW_DATA_DIR / "real" / "sync_manifest.json"
        if manifest_path.exists():
            m = json.loads(manifest_path.read_text(encoding="utf-8"))
            st.caption(f"Last GLEIF Sync: {m.get('gleif_publish_date', 'N/A')}")

        sectors = ["All Sectors"] + sorted(rollups_df["naics_sector"].dropna().unique().tolist())
        selected_sector = st.selectbox("Filter NAICS Sector", sectors)
        watchlist_only = st.checkbox("Watchlist / Limit Breach Only", value=False)

    filtered_rollups = rollups_df.copy()
    if selected_sector != "All Sectors":
        filtered_rollups = filtered_rollups[filtered_rollups["naics_sector"] == selected_sector]
    if watchlist_only:
        filtered_rollups = filtered_rollups[
            filtered_rollups["watchlist_flag"] | filtered_rollups["limit_breach_flag"]
        ]

    # Top KPI row
    total_exp = float(filtered_rollups["total_exposure_usd"].sum())
    w_pd = (
        float(
            (filtered_rollups["total_exposure_usd"] * filtered_rollups["weighted_pd"]).sum()
            / total_exp
        )
        if total_exp > 0
        else 0.0
    )
    delinq_exp = float(filtered_rollups["delinquent_exposure_usd"].sum())
    delinq_pct = (100.0 * delinq_exp / total_exp) if total_exp > 0 else 0.0
    breach_count = int(filtered_rollups["limit_breach_flag"].sum())

    k1, k2, k3, k4, k5 = st.columns(5)
    k1.metric("Consolidated Exposure", f"${total_exp / 1e6:,.2f}M")
    k2.metric("Exposure-Weighted PD", f"{w_pd * 100:.2f}%")
    k3.metric("Delinquency Rate", f"{delinq_pct:.2f}%", f"{breach_count} Limit Breaches")
    k4.metric(
        "Entity Match Rate",
        f"{metrics['kg_resolved_match_rate_pct']:.1f}%",
        f"+{metrics['kg_resolved_match_rate_pct'] - metrics['baseline_sql_match_rate_pct']:.1f}% vs SQL Join",
    )
    k5.metric(
        "Query Serving Latency",
        f"{metrics['duckdb_serving_latency_s'] * 1000:.1f} ms",
        "DuckDB Materialized",
    )

    tab1, tab2, tab3, tab4 = st.tabs(
        [
            "Parent Exposure & Limits",
            "NAICS Sector Concentration",
            "Multi-Tier Corporate Tree",
            "Entity Resolution & pySHACL",
        ]
    )

    with tab1:
        st.subheader("Consolidated Parent-Level Credit Exposure & Limit Utilization")
        top_n = filtered_rollups.head(15).copy()
        bar = (
            alt.Chart(top_n)
            .mark_bar()
            .encode(
                x=alt.X("total_exposure_usd:Q", title="Total Exposure (USD)"),
                y=alt.Y("parent_name:N", sort="-x", title="Ultimate Parent"),
                color=alt.Color(
                    "limit_breach_flag:N",
                    scale=alt.Scale(domain=[False, True], range=["#2563eb", "#dc2626"]),
                    legend=alt.Legend(title="Limit Breach"),
                ),
                tooltip=[
                    "parent_name",
                    "naics_sector",
                    "total_exposure_usd",
                    "credit_limit_usd",
                    "limit_utilization_pct",
                    "weighted_pd",
                    "delinquency_rate_pct",
                ],
            )
            .properties(height=420)
        )
        st.altair_chart(bar, width="stretch")
        st.dataframe(filtered_rollups, width="stretch", hide_index=True)

    with tab2:
        st.subheader("NAICS Sector Concentration & Weighted PD")
        resolved_only = loans_df[loans_df["resolved_lei"].notna()].copy()
        sector_agg = (
            resolved_only.groupby("naics_sector", as_index=False)
            .agg(
                loan_count=("loan_id", "count"),
                total_exposure_usd=("gross_exposure_usd", "sum"),
                weighted_pd_num=(
                    "probability_of_default",
                    lambda s: float((s * resolved_only.loc[s.index, "gross_exposure_usd"]).sum()),
                ),
                watchlist_exposure_usd=(
                    "gross_exposure_usd",
                    lambda s: float(
                        s[resolved_only.loc[s.index, "loan_status"] == "WATCHLIST"].sum()
                    ),
                ),
            )
        )
        sector_agg["weighted_pd_pct"] = (
            100.0 * sector_agg["weighted_pd_num"] / sector_agg["total_exposure_usd"]
        ).round(2)

        scatter = (
            alt.Chart(sector_agg)
            .mark_circle(opacity=0.85)
            .encode(
                x=alt.X("total_exposure_usd:Q", title="Total Sector Exposure (USD)"),
                y=alt.Y("weighted_pd_pct:Q", title="Exposure-Weighted PD (%)"),
                size=alt.Size("loan_count:Q", title="Loan Count"),
                color=alt.Color("naics_sector:N", legend=alt.Legend(title="NAICS Sector")),
                tooltip=[
                    "naics_sector",
                    "loan_count",
                    "total_exposure_usd",
                    "weighted_pd_pct",
                    "watchlist_exposure_usd",
                ],
            )
            .properties(height=400)
        )
        st.altair_chart(scatter, width="stretch")
        st.dataframe(
            sector_agg.drop(columns=["weighted_pd_num"]).sort_values(
                "total_exposure_usd", ascending=False
            ),
            width="stretch",
            hide_index=True,
        )

    with tab3:
        st.subheader("Multi-Tier Corporate Ownership Tree (SPARQL Property Path)")
        parent_options = rollups_df[["ultimate_parent_lei", "parent_name"]].drop_duplicates()
        choice = st.selectbox(
            "Select Ultimate Parent",
            parent_options["parent_name"].tolist(),
        )
        chosen_lei = parent_options.loc[
            parent_options["parent_name"] == choice, "ultimate_parent_lei"
        ].iloc[0]

        kg = load_rdf_graph(str(DEFAULT_GRAPH_PATH))
        if kg is not None:
            tree_df = extract_corporate_tree_sparql(kg, chosen_lei)
        else:
            tree_df = entities_df[entities_df["ultimate_parent_lei"] == chosen_lei]

        st.dataframe(tree_df, width="stretch", hide_index=True)

    with tab4:
        st.subheader("Entity Resolution Pipeline Lift & pySHACL Governance")
        c1, c2 = st.columns(2)
        with c1:
            method_df = (
                loans_df["resolution_method"]
                .value_counts()
                .rename_axis("method")
                .reset_index(name="loan_count")
            )
            method_chart = (
                alt.Chart(method_df)
                .mark_bar()
                .encode(
                    x=alt.X("method:N", title="Resolution Method"),
                    y=alt.Y("loan_count:Q", title="Loans"),
                    color="method:N",
                    tooltip=["method", "loan_count"],
                )
                .properties(height=320)
            )
            st.altair_chart(method_chart, width="stretch")

        with c2:
            st.metric("SHACL Conforms", "PASS" if metrics["shacl_conforms"] else "FAIL")
            st.metric("SHACL Violations", metrics["shacl_violation_count"])
            st.metric("RDF Graph Triples", f"{metrics['rdf_triple_count']:,}")
            if metrics.get("resolution_accuracy_pct") is not None:
                st.metric(
                    "Entity Match Precision vs Ground Truth",
                    f"{metrics['resolution_accuracy_pct']:.2f}%",
                )

        if len(shacl_df) > 0:
            st.dataframe(shacl_df, width="stretch", hide_index=True)
        else:
            st.success("Zero pySHACL violations detected across all LegalEntity & Loan shapes.")


if __name__ == "__main__":
    main()
