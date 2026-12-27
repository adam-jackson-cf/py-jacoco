"""Serializers for JaCoCo CSV and unified Enaible JSON coverage reports."""

from __future__ import annotations

import csv
import io
from collections import Counter as PyCounter
from typing import Any

from py_jacoco.models import (
    COUNTER_TYPES,
    Counter,
    CounterType,
    CoverageReport,
    FileAnalysisRecord,
    TestHarnessSignals,
)

_JACOCO_CSV_HEADER: tuple[str, ...] = (
    "GROUP",
    "PACKAGE",
    "CLASS",
    "INSTRUCTION_MISSED",
    "INSTRUCTION_COVERED",
    "BRANCH_MISSED",
    "BRANCH_COVERED",
    "LINE_MISSED",
    "LINE_COVERED",
    "COMPLEXITY_MISSED",
    "COMPLEXITY_COVERED",
    "METHOD_MISSED",
    "METHOD_COVERED",
)


def _format_counter_dict(counters: dict[CounterType, Counter]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for ct in COUNTER_TYPES:
        c = counters.get(ct, Counter(type=ct))
        result[ct.lower()] = {
            "missed": c.missed,
            "covered": c.covered,
            "total": c.total,
            "covered_pct": round(c.covered_pct, 4) if c.covered_pct is not None else None,
        }
    return result


def _format_harness_signals(signals: TestHarnessSignals | None) -> dict[str, Any] | None:
    if signals is None:
        return None
    return {
        "spi_files_count": signals.spi_files_count,
        "spi_registrations_count": len(signals.spi_registrations),
        "spring_boot_tests": signals.spring_boot_tests,
        "quarkus_tests": signals.quarkus_tests,
        "integration_tag_tests": signals.integration_tag_tests,
        "failsafe_it_tests": signals.failsafe_it_tests,
        "arquillian_tests": signals.arquillian_tests,
        "testcontainers_tests": signals.testcontainers_tests,
        "ducktape_tests": signals.ducktape_tests,
        "playwright_tests": signals.playwright_tests,
        "oss_fuzz_targets": signals.oss_fuzz_targets,
    }


def _file_record_to_dict(rec: FileAnalysisRecord) -> dict[str, Any]:
    return {
        "path": rec.rel_path,
        "language": rec.language,
        "module": rec.module,
        "package": rec.package_name.replace("/", "."),
        "role": rec.role,
        "status": rec.status,
        "lines_total": rec.lines_total,
        "lines_covered": rec.lines_covered,
        "coverage_pct": round(rec.coverage_pct, 4) if rec.coverage_pct is not None else None,
        "counters": _format_counter_dict(rec.counters) if rec.status == "measured" else None,
        "reachability": rec.reachability,
        "linked_tests": list(rec.linked_tests),
        "link_reasons": list(rec.link_reasons),
        "classification_reason": rec.classification_reason,
    }


def to_jacoco_csv(report: CoverageReport) -> str:
    """Serialize a ``CoverageReport`` into standard JaCoCo CSV format."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(_JACOCO_CSV_HEADER)

    group = report.name
    for pkg in report.packages:
        pkg_dotted = pkg.name.replace("/", ".")
        for cls in pkg.classes:
            c_inst = cls.counters.get("INSTRUCTION", Counter("INSTRUCTION"))
            c_br = cls.counters.get("BRANCH", Counter("BRANCH"))
            c_line = cls.counters.get("LINE", Counter("LINE"))
            c_comp = cls.counters.get("COMPLEXITY", Counter("COMPLEXITY"))
            c_meth = cls.counters.get("METHOD", Counter("METHOD"))
            # Match JaCoCo CSVGroupHandler: skip classes without executable code (e.g. pure interfaces)
            if c_inst.total == 0 and c_line.total == 0 and c_meth.total == 0:
                continue
            cls_name = cls.simple_name.replace("$", ".")
            writer.writerow(
                (
                    group,
                    pkg_dotted,
                    cls_name,
                    c_inst.missed,
                    c_inst.covered,
                    c_br.missed,
                    c_br.covered,
                    c_line.missed,
                    c_line.covered,
                    c_comp.missed,
                    c_comp.covered,
                    c_meth.missed,
                    c_meth.covered,
                )
            )
    return buf.getvalue()


def to_enaible_json(report: CoverageReport, *, version: str | None = None) -> dict[str, Any]:
    """Serialize a ``CoverageReport`` to the unified Enaible coverage JSON schema."""
    if version is None:
        from py_jacoco import __version__

        version = __version__

    # Synthesize per-file entries from sourcefiles when invoked on a standalone parsed report
    file_records: list[FileAnalysisRecord] = list(report.files)
    if not file_records and report.packages:
        for pkg in report.packages:
            for sf in pkg.sourcefiles:
                rel = sf.resolved_path or sf.qualified_name
                line_c = sf.counters.get("LINE", Counter("LINE"))
                inst_c = sf.counters.get("INSTRUCTION", Counter("INSTRUCTION"))
                cov_pct = line_c.covered_pct if line_c.total > 0 else inst_c.covered_pct
                lang = "scala" if sf.name.endswith(".scala") else ("kotlin" if sf.name.endswith(".kt") else "java")
                file_records.append(
                    FileAnalysisRecord(
                        rel_path=rel,
                        language=lang,
                        module=".",
                        package_name=sf.package_name,
                        role="production",
                        status="measured",
                        counters=sf.counters,
                        lines_total=line_c.total,
                        lines_covered=line_c.covered,
                        coverage_pct=cov_pct,
                        reachability=None,
                        linked_tests=(),
                        link_reasons=(),
                        classification_reason="coverage_report_sourcefile",
                    )
                )

    prod_records = [f for f in file_records if f.role == "production"]
    measured_count = sum(1 for f in prod_records if f.status == "measured")
    unmeasured_count = sum(1 for f in prod_records if f.status == "unmeasured")
    non_exec_count = sum(1 for f in file_records if f.status == "non_executable")
    languages = sorted({f.language for f in prod_records}) or ["java"]

    reach_counts = PyCounter(
        f.reachability for f in prod_records if f.reachability is not None
    )

    return {
        "tool": "py-jacoco",
        "version": version,
        "language": "jvm",
        "languages": languages,
        "name": report.name,
        "mode": report.mode,
        "source_format": report.source_format,
        "artifacts": list(report.artifacts),
        "summary": {
            "line_coverage_pct": (
                round(report.line_coverage_pct, 4) if report.line_coverage_pct is not None else None
            ),
            "instruction_coverage_pct": (
                round(report.instruction_coverage_pct, 4)
                if report.instruction_coverage_pct is not None
                else None
            ),
            "branch_coverage_pct": (
                round(report.branch_coverage_pct, 4)
                if report.branch_coverage_pct is not None
                else None
            ),
            "counters": _format_counter_dict(report.counters) if report.mode != "static_reachability" else None,
            "production_files": len(prod_records),
            "measured_files": measured_count,
            "unmeasured_files": unmeasured_count,
            "non_executable_files": non_exec_count,
            "test_files": len(report.test_files),
            "test_helper_files": len(report.test_helper_files),
            "excluded_non_prod_files": len(report.excluded_non_prod_files),
            "reachability_counts": dict(sorted(reach_counts.items())),
        },
        "harness_signals": _format_harness_signals(report.harness_signals),
        "files": [_file_record_to_dict(f) for f in file_records],
        "warnings": list(report.warnings),
    }
