"""Configuration, directory layout, and ontology namespaces."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from rdflib import Namespace

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = PROJECT_ROOT / "data"
RAW_DATA_DIR = DATA_DIR / "raw"
PROCESSED_DATA_DIR = DATA_DIR / "processed"
EXPORTS_DIR = PROJECT_ROOT / "exports"
SHAPES_DIR = PROJECT_ROOT / "shapes"

DEFAULT_DB_PATH = PROCESSED_DATA_DIR / "credit_exposure.duckdb"
DEFAULT_GRAPH_PATH = PROCESSED_DATA_DIR / "corporate_credit_kg.ttl"
DEFAULT_SHACL_PATH = SHAPES_DIR / "corporate_credit_shacl.ttl"

# Ontology Namespaces aligned to FIBO (BE / LOAN) + Credit Exposure vocabulary
FIBO_BE = Namespace("https://spec.edmcouncil.org/fibo/ontology/BE/LegalEntities/LegalPersons/")
FIBO_OAC = Namespace(
    "https://spec.edmcouncil.org/fibo/ontology/BE/OwnershipAndControl/CorporateOwnership/"
)
FIBO_LOAN = Namespace("https://spec.edmcouncil.org/fibo/ontology/LOAN/LoansGeneral/Loans/")
CREDIT = Namespace("https://example.org/ontology/credit-exposure#")
ENTITY = Namespace("https://example.org/entity/")
LOAN_NS = Namespace("https://example.org/loan/")
SKOS = Namespace("http://www.w3.org/2004/02/skos/core#")
WD = Namespace("http://www.wikidata.org/entity/")

WIKIDATA_SPARQL_ENDPOINT = "https://query.wikidata.org/sparql"

# Legal suffixes & DBA markers stripped during entity canonicalization
LEGAL_SUFFIXES = (
    "INCORPORATED",
    "CORPORATION",
    "COMPANY",
    "LIMITED",
    "HOLDINGS",
    "HOLDING",
    "ENTERPRISES",
    "ENTERPRISE",
    "PARTNERS",
    "GROUP",
    "CORP",
    "INC",
    "LLC",
    "LLP",
    "LTD",
    "PLC",
    "GMBH",
    "CO",
    "LP",
    "SA",
    "NV",
    "AG",
)


@dataclass(frozen=True)
class PipelineConfig:
    """Runtime parameters for the end-to-end credit exposure pipeline."""

    db_path: Path = DEFAULT_DB_PATH
    graph_path: Path = DEFAULT_GRAPH_PATH
    shacl_path: Path = DEFAULT_SHACL_PATH
    exports_dir: Path = EXPORTS_DIR
    fuzzy_threshold: float = 84.0
    use_live_wikidata: bool = False
    n_corporate_trees: int = 120
    n_loans: int = 6000
    seed: int = 42
