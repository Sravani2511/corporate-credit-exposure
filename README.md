# Corporate Credit Exposure & Entity Resolution Engine

An end-to-end credit risk analytics and entity resolution platform integrating **GLEIF Level 1/2 corporate ownership trees** with **SBA commercial loan records** using **DuckDB**, **Python (`rdflib`, `rapidfuzz`)**, **FIBO-aligned RDF Knowledge Graphs**, **SPARQL property-path rollups**, **pySHACL** data quality validation, and an interactive **Streamlit** dashboard (with **Power BI**-ready star-schema exports).

---

## Architecture

```
GLEIF L1/L2 CSVs + SBA Loans + Wikidata Links
        │
        ▼
  [DuckDB Store]  ──► Baseline SQL Exact Join (~64% match rate) + Recursive CTE Benchmark
        │
        ▼
  [Entity Resolution Engine]  (Canonicalization + Wikidata Linked Aliases + RapidFuzz)
        │                      └─► ~97% Subsidiary-to-Parent Match Rate
        ▼
  [FIBO-Aligned RDF Knowledge Graph]  (fibo-be:LegalEntity, fibo-oac:isOwnedBy, fibo-loan:Loan)
        ├──► [pySHACL Validator]  (shapes/corporate_credit_shacl.ttl)
        └──► [SPARQL Property-Path Rollups]  (fibo-oac:isOwnedBy*)
                │
                ▼
     [DuckDB Materialized Marts (<0.4s Query Serving)]
                ├──► Streamlit Executive Dashboard (app/dashboard.py)
                └──► Power BI CSV / Parquet Exports (exports/)
```

---

## Quickstart

### 1. Install Dependencies
```powershell
pip install -e ".[dev]"
```

### 2. Run the End-to-End Pipeline
**Option A — Built-in Synthetic Demo Dataset:**
```powershell
python -m credit_exposure.pipeline --regenerate
```

**Option B — Automated Sync of Real Public Datasets (GLEIF Golden Copy + SBA 7(a)/504 FOIA + Live Wikidata):**
Pulls the latest official daily GLEIF Golden Copy L1/L2 zipped CSVs (`goldencopy.gleif.org`) and quarterly SBA 7(a)/504 FOIA CSVs (`data.sba.gov`), skipping re-downloads when `sync_manifest.json` matches upstream:
```powershell
python -m credit_exposure.pipeline --sync-real --country US --live-wikidata
```
Or click **Auto-Sync Live GLEIF + SBA Data** in the Streamlit sidebar. You can also drop manually downloaded CSVs into `data/raw/` and run with `--source real`:
```powershell
python -m credit_exposure.pipeline --source real --country US --live-wikidata
```
> **Note on real SBA + GLEIF overlap:** Public SBA 7(a)/504 records represent small businesses, many of which do not carry a global LEI. Match rates on raw SBA files reflect true corporate/LEI-registered overlap, whereas the synthetic mode benchmarks multi-tier corporate subsidiary resolution (`~65% -> ~97%`). Public SBA FOIA files also lack bank-internal PD ratings, so `real_data_loader.py` calibrates proxy PDs from SBA `LoanStatus` and `ChargeOffDate`.

### 3. Launch the Streamlit Risk Dashboard
```powershell
python -m streamlit run app/dashboard.py
```

### 4. Run Tests
```powershell
python -m pytest -v
```

---

## Key Capabilities
- **Entity Resolution Lift (`~64% -> ~97%`)**: Combines legal suffix/DBA normalization, Wikidata SPARQL/linked-data alias lookup, and state-blocked `RapidFuzz` token matching.
- **FIBO Alignment & SPARQL Property Paths**: Models multi-tier corporate trees via `fibo-oac:isOwnedBy*` instead of brittle ad-hoc recursive SQL CTEs at dashboard query time.
- **pySHACL Data Governance**: Enforces ISO 17442 20-character LEI format, non-negative credit limits, cycle detection (`isOwnedBy+`), valid 6-digit NAICS codes, and PD bounds `[0, 1]`.
- **BI-Ready Outputs**: Materializes `fact_resolved_loans`, `dim_gleif_entities`, `agg_parent_credit_exposure`, and `agg_naics_concentration` in `exports/` as both CSV and Parquet for Power BI.
