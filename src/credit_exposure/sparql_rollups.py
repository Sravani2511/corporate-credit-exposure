"""SPARQL property-path multi-hop credit risk rollups over the FIBO Knowledge Graph."""

from __future__ import annotations

import time
from typing import Tuple

import pandas as pd
from rdflib import Graph


# Multi-hop ownership traversal using SPARQL 1.1 property path (fibo-oac:isOwnedBy*)
# Replaces recursive SQL CTEs over GLEIF Level 2 parent-subsidiary edges.
SPARQL_OWNERSHIP_PATH_QUERY = """
PREFIX skos: <http://www.w3.org/2004/02/skos/core#>
PREFIX fibo-be: <https://spec.edmcouncil.org/fibo/ontology/BE/LegalEntities/LegalPersons/>
PREFIX fibo-oac: <https://spec.edmcouncil.org/fibo/ontology/BE/OwnershipAndControl/CorporateOwnership/>
PREFIX credit: <https://example.org/ontology/credit-exposure#>

SELECT
    ?parentLei
    ?parentName
    ?naicsSector
    ?creditLimit
    ?watchlistFlag
    ?subsidiaryLei
WHERE {
    ?parent a fibo-be:LegalEntity ;
            credit:isUltimateParent true ;
            credit:lei ?parentLei ;
            skos:prefLabel ?parentName ;
            credit:naicsSector ?naicsSector ;
            credit:creditLimitUSD ?creditLimit ;
            credit:watchlistFlag ?watchlistFlag .

    ?subsidiary fibo-oac:isOwnedBy* ?parent ;
                credit:lei ?subsidiaryLei .
}
"""

SPARQL_LOAN_FACTS_QUERY = """
PREFIX fibo-loan: <https://spec.edmcouncil.org/fibo/ontology/LOAN/LoansGeneral/Loans/>
PREFIX credit: <https://example.org/ontology/credit-exposure#>

SELECT
    ?subsidiaryLei
    (COUNT(DISTINCT ?loan) AS ?loanCount)
    (SUM(?exposure) AS ?totalExposureUSD)
    (SUM(?exposure * ?pd) AS ?weightedPdNumerator)
    (SUM(IF(?status = "DELINQUENT" || ?status = "CHARGED_OFF", ?exposure, 0)) AS ?delinquentExposureUSD)
    (SUM(IF(?status = "WATCHLIST", ?exposure, 0)) AS ?watchlistExposureUSD)
WHERE {
    ?loan a fibo-loan:Loan ;
          credit:hasBorrower ?subsidiary ;
          credit:grossExposureUSD ?exposure ;
          credit:probabilityOfDefault ?pd ;
          credit:loanStatus ?status .
    ?subsidiary credit:lei ?subsidiaryLei .
}
GROUP BY ?subsidiaryLei
"""

SPARQL_TREE_ENTITIES_QUERY = """
PREFIX xsd: <http://www.w3.org/2001/XMLSchema#>
PREFIX skos: <http://www.w3.org/2004/02/skos/core#>
PREFIX fibo-be: <https://spec.edmcouncil.org/fibo/ontology/BE/LegalEntities/LegalPersons/>
PREFIX fibo-oac: <https://spec.edmcouncil.org/fibo/ontology/BE/OwnershipAndControl/CorporateOwnership/>
PREFIX credit: <https://example.org/ontology/credit-exposure#>

SELECT DISTINCT
    ?parentLei
    ?entityLei
    ?entityName
    ?directParentLei
WHERE {
    ?parent a fibo-be:LegalEntity ;
            credit:lei ?parentLei ;
            credit:isUltimateParent true .

    ?entity fibo-oac:isOwnedBy* ?parent ;
            credit:lei ?entityLei ;
            skos:prefLabel ?entityName .

    OPTIONAL {
        ?entity fibo-oac:isOwnedBy ?directParent .
        ?directParent credit:lei ?directParentLei .
    }
}
ORDER BY ?entityName
"""


def compute_parent_rollups_sparql(graph: Graph) -> Tuple[pd.DataFrame, float]:
    """Resolve multi-hop trees via SPARQL property paths and roll up loan risk metrics."""
    t0 = time.perf_counter()

    # 1. SPARQL property-path traversal across corporate ownership hierarchy
    tree_rows = [
        {
            "ultimate_parent_lei": str(r.parentLei),
            "parent_name": str(r.parentName),
            "naics_sector": str(r.naicsSector),
            "credit_limit_usd": float(r.creditLimit),
            "watchlist_flag": str(r.watchlistFlag).lower() == "true",
            "subsidiary_lei": str(r.subsidiaryLei),
        }
        for r in graph.query(SPARQL_OWNERSHIP_PATH_QUERY)
    ]
    tree_df = pd.DataFrame(tree_rows)

    # 2. SPARQL loan exposure aggregation per resolved subsidiary LEI
    loan_rows = [
        {
            "subsidiary_lei": str(r.subsidiaryLei),
            "loan_count": int(r.loanCount),
            "total_exposure_usd": float(r.totalExposureUSD),
            "weighted_pd_num": float(r.weightedPdNumerator),
            "delinquent_exposure_usd": float(r.delinquentExposureUSD),
            "watchlist_exposure_usd": float(r.watchlistExposureUSD),
        }
        for r in graph.query(SPARQL_LOAN_FACTS_QUERY)
    ]
    loan_df = pd.DataFrame(loan_rows)

    if tree_df.empty or loan_df.empty:
        empty_cols = [
            "ultimate_parent_lei",
            "parent_name",
            "naics_sector",
            "credit_limit_usd",
            "watchlist_flag",
            "subsidiary_count",
            "loan_count",
            "total_exposure_usd",
            "weighted_pd",
            "delinquent_exposure_usd",
            "delinquency_rate_pct",
            "watchlist_exposure_usd",
            "limit_utilization_pct",
            "limit_breach_flag",
        ]
        return pd.DataFrame(columns=empty_cols), round(time.perf_counter() - t0, 4)

    merged = tree_df.merge(loan_df, on="subsidiary_lei", how="left").fillna(
        {
            "loan_count": 0,
            "total_exposure_usd": 0.0,
            "weighted_pd_num": 0.0,
            "delinquent_exposure_usd": 0.0,
            "watchlist_exposure_usd": 0.0,
        }
    )

    grouped = (
        merged.groupby(
            [
                "ultimate_parent_lei",
                "parent_name",
                "naics_sector",
                "credit_limit_usd",
                "watchlist_flag",
            ],
            as_index=False,
        )
        .agg(
            subsidiary_count=("subsidiary_lei", "nunique"),
            loan_count=("loan_count", "sum"),
            total_exposure_usd=("total_exposure_usd", "sum"),
            weighted_pd_num=("weighted_pd_num", "sum"),
            delinquent_exposure_usd=("delinquent_exposure_usd", "sum"),
            watchlist_exposure_usd=("watchlist_exposure_usd", "sum"),
        )
        .sort_values("total_exposure_usd", ascending=False)
    )

    grouped["loan_count"] = grouped["loan_count"].astype(int)
    grouped["credit_limit_usd"] = grouped["credit_limit_usd"].round(2)
    grouped["total_exposure_usd"] = grouped["total_exposure_usd"].round(2)
    grouped["delinquent_exposure_usd"] = grouped["delinquent_exposure_usd"].round(2)
    grouped["watchlist_exposure_usd"] = grouped["watchlist_exposure_usd"].round(2)
    grouped["weighted_pd"] = (
        grouped["weighted_pd_num"] / grouped["total_exposure_usd"].replace(0, pd.NA)
    ).fillna(0.0).astype(float).round(4)
    grouped["delinquency_rate_pct"] = (
        100.0 * grouped["delinquent_exposure_usd"] / grouped["total_exposure_usd"].replace(0, pd.NA)
    ).fillna(0.0).astype(float).round(2)
    grouped["limit_utilization_pct"] = (
        100.0 * grouped["total_exposure_usd"] / grouped["credit_limit_usd"].replace(0, pd.NA)
    ).fillna(0.0).astype(float).round(2)
    grouped["limit_breach_flag"] = (grouped["credit_limit_usd"] > 0) & (
        grouped["total_exposure_usd"] > grouped["credit_limit_usd"]
    )
    grouped = grouped.drop(columns=["weighted_pd_num"]).reset_index(drop=True)

    elapsed_s = round(time.perf_counter() - t0, 4)
    return grouped, elapsed_s


def extract_corporate_tree_sparql(graph: Graph, ultimate_parent_lei: str) -> pd.DataFrame:
    """Query all multi-tier subsidiaries and exposure under a specific ultimate parent."""
    safe_lei = ultimate_parent_lei.replace('"', "")
    tree_query = SPARQL_TREE_ENTITIES_QUERY.replace(
        "WHERE {",
        f'WHERE {{\n    VALUES ?parentLei {{ "{safe_lei}" "{safe_lei}"^^xsd:string }}',
    )
    tree_rows = [
        {
            "ultimate_parent_lei": str(r.parentLei),
            "entity_lei": str(r.entityLei),
            "entity_name": str(r.entityName),
            "direct_parent_lei": str(r.directParentLei) if r.directParentLei else None,
        }
        for r in graph.query(tree_query)
    ]
    if not tree_rows:
        return pd.DataFrame(
            columns=[
                "ultimate_parent_lei",
                "entity_lei",
                "entity_name",
                "direct_parent_lei",
                "loan_count",
                "entity_exposure_usd",
                "weighted_pd",
            ]
        )

    loan_rows = [
        {
            "entity_lei": str(r.subsidiaryLei),
            "loan_count": int(r.loanCount) if r.loanCount is not None else 0,
            "entity_exposure_usd": float(r.totalExposureUSD) if r.totalExposureUSD is not None else 0.0,
            "weighted_pd_num": float(r.weightedPdNumerator) if r.weightedPdNumerator is not None else 0.0,
        }
        for r in graph.query(SPARQL_LOAN_FACTS_QUERY)
    ]

    tree_df = pd.DataFrame(tree_rows)
    if loan_rows:
        loan_df = pd.DataFrame(loan_rows)
        merged = tree_df.merge(loan_df, on="entity_lei", how="left").fillna(
            {"loan_count": 0, "entity_exposure_usd": 0.0, "weighted_pd_num": 0.0}
        )
    else:
        merged = tree_df.copy()
        merged["loan_count"] = 0
        merged["entity_exposure_usd"] = 0.0
        merged["weighted_pd_num"] = 0.0

    merged["loan_count"] = merged["loan_count"].astype(int)
    merged["entity_exposure_usd"] = merged["entity_exposure_usd"].round(2)
    merged["weighted_pd"] = (
        merged["weighted_pd_num"] / merged["entity_exposure_usd"].replace(0, pd.NA)
    ).fillna(0.0).astype(float).round(4)

    return merged.drop(columns=["weighted_pd_num"]).sort_values(
        ["direct_parent_lei", "entity_name"], na_position="first"
    ).reset_index(drop=True)
