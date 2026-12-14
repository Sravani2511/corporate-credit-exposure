"""pySHACL validation runner for FIBO corporate hierarchy and commercial loan quality."""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
import pyshacl
from rdflib import Graph, RDF
from rdflib.namespace import SH


@dataclass
class ShaclValidationSummary:
    conforms: bool
    violation_count: int
    elapsed_s: float
    report_df: pd.DataFrame
    report_text: str


def run_shacl_validation(
    data_graph: Graph,
    shacl_path: Path,
) -> ShaclValidationSummary:
    """Validate the RDF Knowledge Graph against SHACL shapes and return structured findings."""
    shapes_graph = Graph().parse(str(shacl_path), format="turtle")

    t0 = time.perf_counter()
    conforms, results_graph, results_text = pyshacl.validate(
        data_graph=data_graph,
        shacl_graph=shapes_graph,
        inference="none",
        abort_on_first=False,
        allow_infos=True,
        allow_warnings=True,
    )
    elapsed_s = round(time.perf_counter() - t0, 4)

    rows: list[dict] = []
    for result_node in results_graph.subjects(RDF.type, SH.ValidationResult):
        focus = results_graph.value(result_node, SH.focusNode)
        path = results_graph.value(result_node, SH.resultPath)
        severity = results_graph.value(result_node, SH.resultSeverity)
        message = results_graph.value(result_node, SH.resultMessage)
        value = results_graph.value(result_node, SH.value)
        rows.append(
            {
                "focus_node": str(focus) if focus else "",
                "property_path": str(path) if path else "",
                "severity": str(severity).split("#")[-1] if severity else "Violation",
                "value": str(value) if value else "",
                "message": str(message) if message else "",
            }
        )

    columns = ["focus_node", "property_path", "severity", "value", "message"]
    report_df = pd.DataFrame(rows, columns=columns)

    return ShaclValidationSummary(
        conforms=bool(conforms),
        violation_count=len(report_df),
        elapsed_s=elapsed_s,
        report_df=report_df,
        report_text=results_text,
    )
