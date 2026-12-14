"""Unit tests for company name normalization and multi-stage entity resolution."""

from credit_exposure.data_generator import generate_corporate_and_loan_data
from credit_exposure.entity_resolution import CorporateEntityResolver, normalize_company_name


def test_normalize_company_name_strips_suffixes_and_dba():
    assert normalize_company_name("Apex Industries, Inc.") == "APEX INDUSTRIES"
    assert normalize_company_name("Beacon Logistics DBA TX Ops") == "BEACON LOGISTICS"
    assert normalize_company_name("Summit & Co. L.L.C.") == "SUMMIT AND"


def test_entity_resolver_lifts_match_rate_over_exact_baseline():
    ds = generate_corporate_and_loan_data(n_trees=20, n_loans=600, seed=7)
    resolver = CorporateEntityResolver(
        entities_df=ds.entities,
        wikidata_df=ds.wikidata_links,
        fuzzy_threshold=84.0,
    )
    resolved_df, summary = resolver.resolve_loans(ds.loans)

    assert summary.total_loans == 600
    assert summary.match_rate_pct >= 94.0
    assert summary.exact_matches < summary.resolved_loans
    assert summary.wikidata_matches > 0
    assert summary.accuracy_against_ground_truth_pct is not None
    assert summary.accuracy_against_ground_truth_pct >= 93.0
    assert "resolved_ultimate_parent_lei" in resolved_df.columns
