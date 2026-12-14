"""FIBO-aligned (BE / LOAN) RDF Knowledge Graph builder for corporate ownership & credit."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Optional

import pandas as pd
from rdflib import Graph, Literal, RDF, RDFS, URIRef
from rdflib.namespace import OWL, XSD

from credit_exposure.config import (
    CREDIT,
    ENTITY,
    FIBO_BE,
    FIBO_LOAN,
    FIBO_OAC,
    LOAN_NS,
    SKOS,
    WD,
)


def _entity_uri(lei: str) -> URIRef:
    return ENTITY[lei]


def _loan_uri(loan_id: str) -> URIRef:
    return LOAN_NS[loan_id]


def build_corporate_credit_kg(
    entities_df: pd.DataFrame,
    relationships_df: pd.DataFrame,
    resolved_loans_df: pd.DataFrame,
    wikidata_df: Optional[pd.DataFrame] = None,
    save_path: Optional[Path] = None,
) -> Graph:
    """Construct an RDF Knowledge Graph aligned to FIBO BE, OAC, and LOAN ontologies."""
    g = Graph()
    g.bind("fibo-be", FIBO_BE)
    g.bind("fibo-oac", FIBO_OAC)
    g.bind("fibo-loan", FIBO_LOAN)
    g.bind("credit", CREDIT)
    g.bind("entity", ENTITY)
    g.bind("loan", LOAN_NS)
    g.bind("skos", SKOS)
    g.bind("wd", WD)
    g.bind("owl", OWL)

    # 1. Legal Entities (FIBO BE: LegalEntity)
    for row in entities_df.to_dict("records"):
        ent_uri = _entity_uri(str(row["lei"]))
        g.add((ent_uri, RDF.type, FIBO_BE.LegalEntity))
        g.add((ent_uri, SKOS.prefLabel, Literal(str(row["legal_name"]), datatype=XSD.string)))
        g.add((ent_uri, RDFS.label, Literal(str(row["legal_name"]), datatype=XSD.string)))
        g.add((ent_uri, CREDIT.lei, Literal(str(row["lei"]), datatype=XSD.string)))
        g.add((ent_uri, CREDIT.jurisdiction, Literal(str(row["jurisdiction"]), datatype=XSD.string)))
        g.add((ent_uri, CREDIT.naicsCode, Literal(str(row["primary_naics"]), datatype=XSD.string)))
        g.add((ent_uri, CREDIT.naicsSector, Literal(str(row["naics_sector"]), datatype=XSD.string)))
        g.add(
            (
                ent_uri,
                CREDIT.isUltimateParent,
                Literal(bool(row["is_ultimate_parent"]), datatype=XSD.boolean),
            )
        )
        g.add(
            (
                ent_uri,
                CREDIT.watchlistFlag,
                Literal(bool(row["watchlist_flag"]), datatype=XSD.boolean),
            )
        )
        limit_val = Decimal(f"{float(row['credit_limit_usd']):.2f}")
        g.add((ent_uri, CREDIT.creditLimitUSD, Literal(limit_val, datatype=XSD.decimal)))

        qid = row.get("wikidata_qid")
        if isinstance(qid, str) and qid.strip():
            g.add((ent_uri, OWL.sameAs, WD[qid.strip()]))

    # 2. GLEIF Level 2 Corporate Ownership Edges (FIBO OAC: isOwnedBy)
    for rel in relationships_df.to_dict("records"):
        child_uri = _entity_uri(str(rel["child_lei"]))
        parent_uri = _entity_uri(str(rel["parent_lei"]))
        g.add((child_uri, FIBO_OAC.isOwnedBy, parent_uri))

    # 3. Wikidata Linked Data Aliases (skos:altLabel / credit:formerName)
    if wikidata_df is not None and len(wikidata_df) > 0:
        for wd in wikidata_df.to_dict("records"):
            ent_uri = _entity_uri(str(wd["lei"]))
            for col, pred in (("trade_alias", SKOS.altLabel), ("former_name", CREDIT.formerName)):
                val = wd.get(col)
                if isinstance(val, str) and val.strip():
                    g.add((ent_uri, pred, Literal(val.strip(), datatype=XSD.string)))

    # 4. Resolved Commercial Loans (FIBO LOAN: Loan)
    matched_loans = resolved_loans_df[resolved_loans_df["resolved_lei"].notna()]
    for loan in matched_loans.to_dict("records"):
        l_uri = _loan_uri(str(loan["loan_id"]))
        b_uri = _entity_uri(str(loan["resolved_lei"]))
        g.add((l_uri, RDF.type, FIBO_LOAN.Loan))
        g.add((l_uri, CREDIT.loanId, Literal(str(loan["loan_id"]), datatype=XSD.string)))
        g.add((l_uri, CREDIT.hasBorrower, b_uri))
        g.add(
            (
                l_uri,
                CREDIT.grossExposureUSD,
                Literal(Decimal(f"{float(loan['gross_exposure_usd']):.2f}"), datatype=XSD.decimal),
            )
        )
        g.add(
            (
                l_uri,
                CREDIT.probabilityOfDefault,
                Literal(
                    Decimal(f"{float(loan['probability_of_default']):.4f}"), datatype=XSD.decimal
                ),
            )
        )
        g.add((l_uri, CREDIT.naicsCode, Literal(str(loan["naics_code"]), datatype=XSD.string)))
        g.add((l_uri, CREDIT.naicsSector, Literal(str(loan["naics_sector"]), datatype=XSD.string)))
        g.add((l_uri, CREDIT.loanStatus, Literal(str(loan["loan_status"]), datatype=XSD.string)))

    if save_path is not None:
        save_path.parent.mkdir(parents=True, exist_ok=True)
        g.serialize(destination=str(save_path), format="turtle")

    return g
