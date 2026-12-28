"""Zero-dependency CLI entrypoint for py-jacoco."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from py_jacoco import __version__
from py_jacoco.analyzer import analyze_repository
from py_jacoco.check import check_rules, parse_check_rule
from py_jacoco.exec_reader import merge_exec_files, parse_jacoco_exec, write_jacoco_exec
from py_jacoco.merger import merge_reports
from py_jacoco.models import COUNTER_TYPES, CoverageReport, ExecData
from py_jacoco.parsers import parse_jacoco_csv, parse_jacoco_xml, parse_scoverage_xml
from py_jacoco.serializers import to_enaible_json, to_jacoco_csv


def _load_report(path: Path) -> CoverageReport:
    lower = path.name.lower()
    if lower.endswith(".csv"):
        return parse_jacoco_csv(path)
    if lower == "scoverage.xml":
        return parse_scoverage_xml(path)
    head = path.read_text(encoding="utf-8-sig", errors="replace")[:512]
    if "<scoverage" in head:
        return parse_scoverage_xml(path)
    return parse_jacoco_xml(path)


def _format_report_text(report: CoverageReport) -> str:
    lines: list[str] = [
        f"Report: {report.name} (mode={report.mode}, format={report.source_format})",
    ]
    if report.artifacts:
        lines.append(f"Artifacts: {', '.join(report.artifacts)}")

    if report.mode != "static_reachability":
        lines.append("Counters:")
        for ct in COUNTER_TYPES:
            c = report.counter(ct)
            pct = f"{c.covered_pct:.2f}%" if c.covered_pct is not None else "n/a"
            lines.append(f"  {ct:<11} covered={c.covered:<7} missed={c.missed:<7} total={c.total:<7} ({pct})")

    if report.files:
        prod = [f for f in report.files if f.role == "production"]
        measured = sum(1 for f in prod if f.status == "measured")
        unmeasured = sum(1 for f in prod if f.status == "unmeasured")
        lines.append(
            f"Files: prod={len(prod)} (measured={measured}, unmeasured={unmeasured}), "
            f"tests={len(report.test_files)}, test_helpers={len(report.test_helper_files)}, "
            f"excluded_non_prod={len(report.excluded_non_prod_files)}"
        )
    return "\n".join(lines)


def _format_exec_info_text(exec_data: ExecData, label: str) -> str:
    lines: list[str] = [
        f"Exec file: {label} (format=0x{exec_data.format_version:04x})",
        f"Sessions: {len(exec_data.sessions)}, Classes: {exec_data.total_classes}, "
        f"Probes: {exec_data.hit_probes}/{exec_data.total_probes}",
        "CLASS ID         HITS/PROBES   CLASS NAME",
    ]
    for sess in exec_data.sessions:
        lines.append(f'Session "{sess.id}": {sess.start_time} - {sess.dump_time}')
    for cls in exec_data.classes:
        lines.append(
            f"{cls.class_id_hex} {cls.hit_count:4d} of {cls.probe_count:4d}   {cls.class_name}"
        )
    return "\n".join(lines)


def _exec_data_to_dict(exec_data: ExecData) -> dict[str, Any]:
    return {
        "format_version": f"0x{exec_data.format_version:04x}",
        "total_sessions": len(exec_data.sessions),
        "total_classes": exec_data.total_classes,
        "total_probes": exec_data.total_probes,
        "hit_probes": exec_data.hit_probes,
        "sessions": [
            {"id": s.id, "start_time": s.start_time, "dump_time": s.dump_time}
            for s in exec_data.sessions
        ],
        "classes": [
            {
                "class_id": c.class_id,
                "class_id_hex": c.class_id_hex,
                "class_name": c.class_name,
                "hit_probes": c.hit_count,
                "total_probes": c.probe_count,
            }
            for c in exec_data.classes
        ],
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="py-jacoco",
        description="Zero-dependency pure-Python JaCoCo (.exec, XML, CSV) & Scoverage analyzer",
    )
    parser.add_argument("--version", action="version", version=f"py-jacoco {__version__}")

    sub = parser.add_subparsers(dest="command", required=True)

    p_report = sub.add_parser("report", help="Parse and summarize JaCoCo XML/CSV or Scoverage XML reports")
    p_report.add_argument("artifacts", nargs="+", type=Path, help="Coverage report file(s)")
    p_report.add_argument("--format", choices=("text", "json", "csv"), default="text")
    p_report.add_argument("--enaible-json", action="store_true", help="Alias for --format json")

    p_exec = sub.add_parser("exec-info", help="Inspect JaCoCo binary .exec file(s)")
    p_exec.add_argument("exec_files", nargs="+", type=Path, help="JaCoCo .exec file(s)")
    p_exec.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")

    p_merge = sub.add_parser("merge", help="Merge multiple JaCoCo/Scoverage reports or .exec files")
    p_merge.add_argument("inputs", nargs="+", type=Path, help="Input report or .exec files")
    p_merge.add_argument("--format", choices=("json", "csv", "exec"), default="json")
    p_merge.add_argument("--output", "-o", type=Path, default=None, help="Output file path")
    p_merge.add_argument("--name", default="merged", help="Merged report name")

    p_check = sub.add_parser("check", help="Evaluate JaCoCo check limit/ratio rules")
    p_check.add_argument("artifacts", nargs="+", type=Path, help="Coverage report file(s)")
    p_check.add_argument(
        "--rule",
        action="append",
        required=True,
        help="Rule spec: ELEMENT:COUNTER:VALUE:min=<v>|max=<v>[:include=...][:exclude=...]",
    )
    p_check.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")

    p_analyze = sub.add_parser("analyze", help="Analyze a JVM repository (runtime + static reachability)")
    p_analyze.add_argument("repo_root", type=Path, nargs="?", default=Path("."), help="Repository path")
    p_analyze.add_argument("--artifact", action="append", type=Path, default=None, help="Explicit artifact path(s)")
    p_analyze.add_argument(
        "--run-tests",
        action="store_true",
        default=False,
        help="Opt-in: run Maven/Gradle/sbt coverage when no fresh report exists",
    )
    p_analyze.add_argument(
        "--timeout",
        type=int,
        default=300,
        help="Timeout in seconds for --run-tests (default: 300)",
    )
    p_analyze.add_argument("--format", choices=("text", "json", "csv"), default="text")
    p_analyze.add_argument("--enaible-json", action="store_true", help="Alias for --format json")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "report":
            reports = [_load_report(p) for p in args.artifacts]
            merged = reports[0] if len(reports) == 1 else merge_reports(reports)
            fmt = "json" if args.enaible_json else args.format
            if fmt == "json":
                print(json.dumps(to_enaible_json(merged), indent=2))
            elif fmt == "csv":
                sys.stdout.write(to_jacoco_csv(merged))
            else:
                print(_format_report_text(merged))
            return 0

        if args.command == "exec-info":
            exec_data = (
                parse_jacoco_exec(args.exec_files[0])
                if len(args.exec_files) == 1
                else merge_exec_files(args.exec_files)
            )
            if args.as_json:
                print(json.dumps(_exec_data_to_dict(exec_data), indent=2))
            else:
                label = ", ".join(str(p) for p in args.exec_files)
                print(_format_exec_info_text(exec_data, label))
            return 0

        if args.command == "merge":
            if args.format == "exec" or all(p.suffix.lower() == ".exec" for p in args.inputs):
                merged_exec = merge_exec_files(args.inputs)
                if args.output is None:
                    raise ValueError("--output is required when merging binary .exec files")
                write_jacoco_exec(merged_exec, args.output)
                print(
                    f"Merged {len(args.inputs)} .exec file(s) -> {args.output} "
                    f"({merged_exec.total_classes} classes, {merged_exec.hit_probes}/{merged_exec.total_probes} probes)"
                )
                return 0

            reports = [_load_report(p) for p in args.inputs]
            merged = merge_reports(reports, name=args.name)
            rendered = (
                to_jacoco_csv(merged)
                if args.format == "csv"
                else json.dumps(to_enaible_json(merged), indent=2) + "\n"
            )
            if args.output is not None:
                args.output.parent.mkdir(parents=True, exist_ok=True)
                args.output.write_text(rendered, encoding="utf-8")
            else:
                sys.stdout.write(rendered)
            return 0

        if args.command == "check":
            reports = [_load_report(p) for p in args.artifacts]
            merged = reports[0] if len(reports) == 1 else merge_reports(reports)
            rules = [parse_check_rule(spec) for spec in args.rule]
            result = check_rules(merged, rules)
            if args.as_json:
                payload = {
                    "passed": result.passed,
                    "checked_elements": result.checked_elements,
                    "violations": [
                        {
                            "element": v.rule.element,
                            "element_name": v.element_name,
                            "counter": v.rule.counter,
                            "value": v.rule.value,
                            "actual": v.actual,
                            "minimum": v.rule.minimum,
                            "maximum": v.rule.maximum,
                            "message": v.message,
                        }
                        for v in result.violations
                    ],
                }
                print(json.dumps(payload, indent=2))
            else:
                if result.passed:
                    print(f"PASS: checked {result.checked_elements} element(s), 0 violations.")
                else:
                    for v in result.violations:
                        print(f"FAIL: {v.message}", file=sys.stderr)
            return 0 if result.passed else 1

        if args.command == "analyze":
            report = analyze_repository(
                args.repo_root,
                artifacts=args.artifact,
                run_tests=bool(args.run_tests),
                timeout_seconds=int(args.timeout),
            )
            fmt = "json" if args.enaible_json else args.format
            if fmt == "json":
                print(json.dumps(to_enaible_json(report), indent=2))
            elif fmt == "csv":
                sys.stdout.write(to_jacoco_csv(report))
            else:
                print(_format_report_text(report))
            return 0

    except (OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    return 2
