"""Tests for FIBO RDF Knowledge Graph construction and pySHACL validation."""

from decimal import Decimal
from rdflib import Literal
from rdflib.namespace import XSD

from credit_exposure.config import CREDIT, DEFAULT_SHACL_PATH, ENTITY, LOAN_NS, FIBO_OAC
from credit_exposure.data_generator import generate_corporate_and_loan_data
from credit_exposure.entity_resolution import CorporateEntityResolver
from credit_exposure.knowledge_graph import build_corporate_credit_kg
from credit_exposure.shacl_validator import run_shacl_validation


def test_clean_knowledge_graph_conforms_to_shacl():
    ds = generate_corporate_and_loan_data(n_trees=10, n_loans=250, seed=11)
    resolver = CorporateEntityResolver(ds.entities, ds.wikidata_links)
    resolved_df, _ = resolver.resolve_loans(ds.loans)

    graph = build_corporate_credit_kg(
        entities_df=ds.entities,
        relationships_df=ds.relationships,
        resolved_loans_df=resolved_df,
        wikidata_df=ds.wikidata_links,
    )
    report = run_shacl_validation(graph, DEFAULT_SHACL_PATH)
    assert report.conforms is True
    assert report.violation_count == 0


def test_shacl_catches_invalid_pd_and_ownership_cycle():
    ds = generate_corporate_and_loan_data(n_trees=5, n_loans=100, seed=12)
    resolver = CorporateEntityResolver(ds.entities, ds.wikidata_links)
    resolved_df, _ = resolver.resolve_loans(ds.loans)

    graph = build_corporate_credit_kg(
        entities_df=ds.entities,
        relationships_df=ds.relationships,
        resolved_loans_df=resolved_df,
        wikidata_df=ds.wikidata_links,
    )

    # Inject a PD > 1.0 violation on an existing matched loan
    first_loan_id = resolved_df[resolved_df["resolved_lei"].notna()]["loan_id"].iloc[0]
    loan_uri = LOAN_NS[first_loan_id]
    graph.set((loan_uri, CREDIT.probabilityOfDefault, Literal(Decimal("1.45"), datatype=XSD.decimal)))

    # Inject an ownership self-cycle on an entity
    first_lei = ds.entities["lei"].iloc[0]
    ent_uri = ENTITY[first_lei]
    graph.add((ent_uri, FIBO_OAC.isOwnedBy, ent_uri))

    report = run_shacl_validation(graph, DEFAULT_SHACL_PATH)
    assert report.conforms is False
    assert report.violation_count >= 2
