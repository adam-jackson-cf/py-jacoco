"""Zero-dependency pure-Python 3.12+ port of JaCoCo (.exec, XML, CSV) and Scoverage."""

from __future__ import annotations

__version__ = "0.2.2"

from py_jacoco.analyzer import analyze_repository, discover_coverage_artifacts
from py_jacoco.build_graph import BuildGraph, ModuleInfo, discover_build_graph
from py_jacoco.check import check_rules, parse_check_rule
from py_jacoco.exec_reader import (
    FORMAT_VERSION,
    MAGIC_NUMBER,
    merge_exec_data,
    merge_exec_files,
    parse_jacoco_exec,
    serialize_jacoco_exec,
    write_jacoco_exec,
)
from py_jacoco.jvm_strip import strip_jvm_comments_and_strings
from py_jacoco.merger import merge_reports
from py_jacoco.models import (
    COUNTER_TYPES,
    CheckResult,
    CheckRule,
    CheckViolation,
    ClassCoverage,
    Counter,
    CounterType,
    CoverageReport,
    CoverageStatus,
    ElementLevel,
    ExecClassData,
    ExecData,
    FileAnalysisRecord,
    FileRole,
    LineCoverage,
    MethodCoverage,
    PackageCoverage,
    ReachabilityLevel,
    ReportMode,
    SessionInfo,
    SourceFileCoverage,
    TestHarnessSignals,
    ValueType,
)
from py_jacoco.parsers import parse_jacoco_csv, parse_jacoco_xml, parse_scoverage_xml
from py_jacoco.reachability import (
    ParsedJvmImports,
    ReachabilityEdge,
    ReachabilityResult,
    compute_jvm_reachability,
    parse_jvm_imports,
)
from py_jacoco.runner import (
    DEFAULT_COLLECTION_TIMEOUT_SECONDS,
    CollectionResult,
    collect_coverage,
    detect_coverage_command,
)
from py_jacoco.serializers import to_enaible_json, to_jacoco_csv

__all__ = [
    "COUNTER_TYPES",
    "DEFAULT_COLLECTION_TIMEOUT_SECONDS",
    "FORMAT_VERSION",
    "MAGIC_NUMBER",
    "BuildGraph",
    "CheckResult",
    "CheckRule",
    "CheckViolation",
    "ClassCoverage",
    "CollectionResult",
    "Counter",
    "CounterType",
    "CoverageReport",
    "CoverageStatus",
    "ElementLevel",
    "ExecClassData",
    "ExecData",
    "FileAnalysisRecord",
    "FileRole",
    "LineCoverage",
    "MethodCoverage",
    "ModuleInfo",
    "PackageCoverage",
    "ParsedJvmImports",
    "ReachabilityEdge",
    "ReachabilityLevel",
    "ReachabilityResult",
    "ReportMode",
    "SessionInfo",
    "SourceFileCoverage",
    "TestHarnessSignals",
    "ValueType",
    "__version__",
    "analyze_repository",
    "check_rules",
    "collect_coverage",
    "compute_jvm_reachability",
    "detect_coverage_command",
    "discover_build_graph",
    "discover_coverage_artifacts",
    "merge_exec_data",
    "merge_exec_files",
    "merge_reports",
    "parse_check_rule",
    "parse_jacoco_csv",
    "parse_jacoco_exec",
    "parse_jacoco_xml",
    "parse_jvm_imports",
    "parse_scoverage_xml",
    "serialize_jacoco_exec",
    "strip_jvm_comments_and_strings",
    "to_enaible_json",
    "to_jacoco_csv",
    "write_jacoco_exec",
]
