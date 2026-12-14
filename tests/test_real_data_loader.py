"""Tests for real-schema GLEIF Golden Copy L1/L2 and SBA 7(a)/504 FOIA CSV ingestion."""

import pandas as pd

from credit_exposure.config import DEFAULT_SHACL_PATH, PipelineConfig
from credit_exposure.pipeline import run_pipeline
from credit_exposure.real_data_loader import discover_real_files, load_real_gleif_and_sba


def _write_real_schema_fixtures(raw_dir):
    raw_dir.mkdir(parents=True, exist_ok=True)

    # Real GLEIF Golden Copy Level 1 dot-notation schema
    l1_df = pd.DataFrame(
        [
            {
                "LEI": "5493001KJTIIGC8Y1R12",
                "Entity.LegalName": "Northstar Global Holdings Corp.",
                "Entity.LegalAddress.Country": "US",
                "Entity.LegalAddress.Region": "US-DE",
                "Entity.EntityStatus": "ACTIVE",
            },
            {
                "LEI": "5493002KJTIIGC8Y1R34",
                "Entity.LegalName": "Northstar Logistics Inc.",
                "Entity.LegalAddress.Country": "US",
                "Entity.LegalAddress.Region": "US-TX",
                "Entity.EntityStatus": "ACTIVE",
            },
            {
                "LEI": "5493003KJTIIGC8Y1R56",
                "Entity.LegalName": "Northstar Freight Systems LLC",
                "Entity.LegalAddress.Country": "US",
                "Entity.LegalAddress.Region": "US-TX",
                "Entity.EntityStatus": "ACTIVE",
            },
            {
                "LEI": "5493004KJTIIGC8Y1R78",
                "Entity.LegalName": "EuroStandalone GmbH",
                "Entity.LegalAddress.Country": "DE",
                "Entity.LegalAddress.Region": "DE-BY",
                "Entity.EntityStatus": "ACTIVE",
            },
        ]
    )
    l1_path = raw_dir / "gleif_lei_golden_copy.csv"
    l1_df.to_csv(l1_path, index=False)

    # Real GLEIF Golden Copy Level 2 relationship schema
    l2_df = pd.DataFrame(
        [
            {
                "Relationship.StartNode.NodeID": "5493002KJTIIGC8Y1R34",
                "Relationship.EndNode.NodeID": "5493001KJTIIGC8Y1R12",
                "Relationship.RelationshipType": "IS_DIRECTLY_CONSOLIDATED_BY",
                "Relationship.RelationshipStatus": "ACTIVE",
            },
            {
                "Relationship.StartNode.NodeID": "5493003KJTIIGC8Y1R56",
                "Relationship.EndNode.NodeID": "5493002KJTIIGC8Y1R34",
                "Relationship.RelationshipType": "IS_DIRECTLY_CONSOLIDATED_BY",
                "Relationship.RelationshipStatus": "ACTIVE",
            },
            {
                "Relationship.StartNode.NodeID": "5493003KJTIIGC8Y1R56",
                "Relationship.EndNode.NodeID": "5493001KJTIIGC8Y1R12",
                "Relationship.RelationshipType": "IS_ULTIMATELY_CONSOLIDATED_BY",
                "Relationship.RelationshipStatus": "ACTIVE",
            },
        ]
    )
    l2_path = raw_dir / "gleif_rr_relationships.csv"
    l2_df.to_csv(l2_path, index=False)

    # Real SBA 7(a)/504 FOIA schema
    sba_df = pd.DataFrame(
        [
            {
                "BorrName": "Northstar Logistics Inc.",
                "BorrState": "TX",
                "NAICSCode": "484121",
                "NaicsDescription": "General Freight Trucking, Long-Distance",
                "GrossApproval": "$1,250,000.00",
                "LoanStatus": "EXEMPT",
                "ChargeOffDate": "",
                "ApprovalDate": "2023-05-10",
            },
            {
                "BorrName": "NORTHSTAR FREIGHT SYSTEMS L.L.C.",
                "BorrState": "TX",
                "NAICSCode": "48412",
                "NaicsDescription": "",
                "GrossApproval": "750000",
                "LoanStatus": "CHGOFF",
                "ChargeOffDate": "2024-08-15",
                "ApprovalDate": "2022-02-14",
            },
            {
                "BorrName": "Main Street Bakery LLC",
                "BorrState": "CA",
                "NAICSCode": "311811",
                "NaicsDescription": "Retail Bakeries",
                "GrossApproval": "120000",
                "LoanStatus": "PIF",
                "ChargeOffDate": "",
                "ApprovalDate": "2021-07-01",
            },
        ]
    )
    sba_path = raw_dir / "sba_foia_7a.csv"
    sba_df.to_csv(sba_path, index=False)
    return l1_path, l2_path, sba_path


def test_real_schema_discovery_and_end_to_end_pipeline(tmp_path):
    raw_dir = tmp_path / "raw"
    _write_real_schema_fixtures(raw_dir)

    discovered = discover_real_files(raw_dir)
    assert len(discovered["gleif_l1"]) == 1
    assert len(discovered["gleif_l2"]) == 1
    assert len(discovered["sba_loans"]) == 1

    datasets = load_real_gleif_and_sba(
        gleif_l1_paths=discovered["gleif_l1"],
        gleif_l2_paths=discovered["gleif_l2"],
        sba_paths=discovered["sba_loans"],
        country_filter="US",
    )
    # EuroStandalone GmbH (DE) filtered out; 3 US entities remain with 2-tier hierarchy
    assert len(datasets.entities) == 3
    assert len(datasets.relationships) == 2
    tier2 = datasets.entities[datasets.entities["lei"] == "5493003KJTIIGC8Y1R56"].iloc[0]
    assert tier2["tier"] == 2
    assert tier2["ultimate_parent_lei"] == "5493001KJTIIGC8Y1R12"

    # Verify 5-digit NAICS right-padded -> 484120, $-amount parsed, CHGOFF mapped
    chgoff_loan = datasets.loans[datasets.loans["loan_status"] == "CHARGED_OFF"].iloc[0]
    assert chgoff_loan["naics_code"] == "484120"
    assert chgoff_loan["gross_exposure_usd"] == 750000.0

    cfg = PipelineConfig(
        db_path=tmp_path / "processed" / "real.duckdb",
        graph_path=tmp_path / "processed" / "real_kg.ttl",
        shacl_path=DEFAULT_SHACL_PATH,
        exports_dir=tmp_path / "exports",
    )
    metrics = run_pipeline(
        config=cfg,
        raw_dir=raw_dir,
        source="real",
        country_filter="US",
    )

    assert metrics.data_source == "real"
    assert metrics.total_loans == 3
    # 1 exact match (33.33%) -> 2 resolved via canonical normalization (66.67%)
    assert metrics.baseline_sql_match_rate_pct == 33.33
    assert metrics.kg_resolved_match_rate_pct == 66.67
    assert metrics.shacl_conforms is True
    assert metrics.total_consolidated_exposure_usd == 2_000_000.0
    assert metrics.duckdb_serving_latency_s < 0.4
