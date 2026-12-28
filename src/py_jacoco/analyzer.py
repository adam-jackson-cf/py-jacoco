"""End-to-end JVM repository coverage and reachability analyzer."""

from __future__ import annotations

import os
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path, PurePosixPath

from py_jacoco.build_graph import discover_build_graph
from py_jacoco.classifier import (
    JVM_SOURCE_EXTENSIONS,
    classify_jvm_file,
    collect_harness_signals,
    language_for_path,
)
from py_jacoco.merger import merge_reports
from py_jacoco.models import (
    Counter,
    CounterType,
    CoverageReport,
    FileAnalysisRecord,
    PackageCoverage,
    ReportMode,
    SessionInfo,
    SourceFileCoverage,
    empty_counters,
    sum_counters,
)
from py_jacoco.parsers import parse_jacoco_csv, parse_jacoco_xml, parse_scoverage_xml
from py_jacoco.reachability import compute_jvm_reachability
from py_jacoco.runner import DEFAULT_COLLECTION_TIMEOUT_SECONDS, collect_coverage
from py_jacoco.xml_safety import decode_xml_bytes

_PRUNE_DIRS: frozenset[str] = frozenset({
    ".git",
    ".hg",
    ".svn",
    ".idea",
    ".vscode",
    ".gradle",
    ".mvn",
    ".enaible",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".repo-test-suite",
})

def _read_source_file(
    path: Path,
    rel_path: str,
    *,
    max_bytes: int | None = None,
) -> tuple[str, str | None]:
    """Read a JVM source file in full (default) or up to ``max_bytes`` with explicit truncation warning."""
    try:
        with path.open("rb") as fh:
            if max_bytes is None:
                raw = fh.read()
                return raw.decode("utf-8-sig", errors="replace"), None
            raw = fh.read(max_bytes + 1)
    except OSError as exc:
        return "", f"Failed to read source file {rel_path}: {exc}"

    if len(raw) > max_bytes:
        try:
            actual_size = path.stat().st_size
        except OSError:
            actual_size = len(raw)
        warning = (
            f"Source file truncated at {max_bytes} bytes ({actual_size} bytes total): {rel_path}; "
            "late declarations, symbols, or test annotations may be omitted."
        )
        return raw[:max_bytes].decode("utf-8-sig", errors="replace"), warning

    return raw.decode("utf-8-sig", errors="replace"), None


def _is_jacoco_xml_artifact(rel_posix: str) -> bool:
    name = PurePosixPath(rel_posix).name
    lower = rel_posix.lower()
    if name in {"jacoco.xml", "jacocotestreport.xml"} or name == "jacocoTestReport.xml":
        return True
    return name.endswith(".xml") and "jacoco" in lower and (
        "/target/site/" in f"/{lower}" or "/build/reports/" in f"/{lower}"
    )


def _is_jacoco_csv_artifact(rel_posix: str) -> bool:
    name = PurePosixPath(rel_posix).name
    lower = rel_posix.lower()
    return name in {"jacoco.csv", "jacocoTestReport.csv"} or (
        name.endswith(".csv") and "jacoco" in lower
    )


def _is_scoverage_xml_artifact(rel_posix: str) -> bool:
    name = PurePosixPath(rel_posix).name.lower()
    return name == "scoverage.xml"


def discover_coverage_artifacts(repo_root: Path) -> list[Path]:
    """Recursively discover JaCoCo XML/CSV and Scoverage XML coverage artifacts.

    Applies smart deduplication:
    - Ignores ``jacoco.csv`` when a sibling ``jacoco.xml`` exists in the same directory.
    - Avoids double-counting ``jacoco-aggregate/jacoco.xml`` when per-module ``jacoco.xml``
      reports are also present (prefers per-module reports for accurate module attribution,
      or uses the aggregate report when it is the only report).
    """
    resolved_root = repo_root.resolve()
    xml_paths: list[Path] = []
    csv_paths: list[Path] = []
    scoverage_paths: list[Path] = []

    for dirpath, dirnames, filenames in os.walk(resolved_root, followlinks=False):
        dir_p = Path(dirpath)
        dirnames[:] = sorted(
            d for d in dirnames
            if d not in _PRUNE_DIRS
            and not (dir_p / d).is_symlink()
            and not (d in {"classes", "test-classes", "generated-sources"} and dir_p.name in {"target", "build"})
        )
        for fname in sorted(filenames):
            if not fname.endswith((".xml", ".csv")):
                continue
            full = dir_p / fname
            if full.is_symlink():
                continue
            try:
                real_full = full.resolve(strict=True)
            except OSError:
                continue
            if not real_full.is_file() or not real_full.is_relative_to(resolved_root):
                continue
            try:
                rel = full.relative_to(resolved_root).as_posix()
            except ValueError:
                continue
            if _is_jacoco_xml_artifact(rel):
                xml_paths.append(full)
            elif _is_scoverage_xml_artifact(rel):
                scoverage_paths.append(full)
            elif _is_jacoco_csv_artifact(rel):
                csv_paths.append(full)

    # Prefer jacoco.xml over sibling jacoco.csv in the same directory
    xml_dirs = {p.parent for p in xml_paths}
    filtered_csv = [p for p in csv_paths if p.parent not in xml_dirs]

    # Avoid double-counting jacoco-aggregate alongside per-module jacoco.xml reports
    non_agg_xml = [p for p in xml_paths if "jacoco-aggregate" not in p.as_posix().lower()]
    selected_xml = non_agg_xml if non_agg_xml else xml_paths

    return sorted(selected_xml + filtered_csv + scoverage_paths)


def _parse_any_artifact(path: Path) -> CoverageReport:
    name_l = path.name.lower()
    if name_l.endswith(".csv"):
        return parse_jacoco_csv(path)
    if name_l == "scoverage.xml":
        return parse_scoverage_xml(path)
    # Inspect XML root safely (supporting UTF-8 and UTF-16/UTF-32 BOM)
    try:
        head = decode_xml_bytes(path.read_bytes()[:1024])
    except (OSError, ValueError):
        try:
            head = path.read_bytes()[:512].decode("utf-8-sig", errors="replace")
        except OSError:
            head = ""
    if "<scoverage" in head:
        return parse_scoverage_xml(path)
    return parse_jacoco_xml(path)


def _resolve_sourcefiles_to_repo(
    report: CoverageReport,
    prod_rel_paths: list[str],
    prod_packages: dict[str, str],
) -> tuple[CoverageReport, dict[str, dict[CounterType, Counter]]]:
    """Map JaCoCo ``(package_name, sourcefile_name)`` entries to repo-relative production file paths.

    Works seamlessly across multi-module ``submod/src/main/{java,kotlin,scala,java\\d+}/`` roots.
    """
    # Build lookup index: (pkg_internal, filename) -> list[rel_path]
    by_pkg_and_name: dict[tuple[str, str], list[str]] = defaultdict(list)
    by_name_only: dict[str, list[str]] = defaultdict(list)

    for rel in prod_rel_paths:
        fname = PurePosixPath(rel).name
        pkg = prod_packages.get(rel, "")
        by_pkg_and_name[(pkg, fname)].append(rel)
        by_name_only[fname].append(rel)

    measured_counters_by_path: dict[str, dict[CounterType, Counter]] = {}
    updated_packages: list[PackageCoverage] = []

    for pkg_cov in report.packages:
        updated_sfs: list[SourceFileCoverage] = []
        matched_from_sf: set[str] = set()

        for sf in pkg_cov.sourcefiles:
            candidates = by_pkg_and_name.get((pkg_cov.name, sf.name), [])
            if not candidates and len(by_name_only.get(sf.name, [])) == 1:
                candidates = by_name_only[sf.name]

            resolved = candidates[0] if candidates else None
            if resolved is not None:
                matched_from_sf.add(resolved)
                measured_counters_by_path[resolved] = sf.counters
                # If MR-JAR has duplicate (pkg, name) like java/ and java11/, attach to exact matches
                for extra in candidates[1:]:
                    if extra not in measured_counters_by_path:
                        measured_counters_by_path[extra] = sf.counters
                        matched_from_sf.add(extra)

            updated_sfs.append(
                SourceFileCoverage(
                    name=sf.name,
                    package_name=sf.package_name,
                    resolved_path=resolved,
                    lines=sf.lines,
                    counters=sf.counters,
                )
            )

        # Fallback for CSV-only reports (which have classes but no <sourcefile> nodes)
        if not pkg_cov.sourcefiles and pkg_cov.classes:
            cls_by_stem: dict[str, list[dict[CounterType, Counter]]] = defaultdict(list)
            for cls in pkg_cov.classes:
                top_cls = cls.simple_name.split("$", 1)[0]
                cls_by_stem[top_cls].append(cls.counters)
            for stem, cmaps in cls_by_stem.items():
                for ext in (".java", ".kt", ".scala", ".groovy"):
                    cands = by_pkg_and_name.get((pkg_cov.name, f"{stem}{ext}"), [])
                    if cands:
                        merged_c = sum_counters(cmaps)
                        for rel in cands:
                            if rel not in measured_counters_by_path:
                                measured_counters_by_path[rel] = merged_c
                        break

        updated_packages.append(
            PackageCoverage(
                name=pkg_cov.name,
                classes=pkg_cov.classes,
                sourcefiles=tuple(updated_sfs),
                counters=pkg_cov.counters,
            )
        )

    updated_report = CoverageReport(
        name=report.name,
        mode=report.mode,
        source_format=report.source_format,
        sessions=report.sessions,
        packages=tuple(updated_packages),
        counters=report.counters,
        artifacts=report.artifacts,
        warnings=report.warnings,
    )
    return updated_report, measured_counters_by_path


def analyze_repository(
    repo_root: Path | str,
    *,
    artifacts: Sequence[Path | str] | None = None,
    run_tests: bool = False,
    timeout_seconds: int = DEFAULT_COLLECTION_TIMEOUT_SECONDS,
    max_source_read_bytes: int | None = None,
    max_transitive_depth: int | None = 2,
) -> CoverageReport:
    """Analyze a Java/Kotlin/Scala/Groovy repository combining runtime JaCoCo/Scoverage artifacts
    (when present) with multi-module JVM build graph and static reachability analysis.

    Enforces strict epistemic separation:
    - Measured runtime percentages are reported ONLY when real coverage artifacts exist.
    - When ``run_tests=True`` (opt-in; default ``False``) and no fresh JaCoCo/Scoverage artifact
      exists, invokes the detected Maven, Gradle, or sbt coverage command bounded by
      ``timeout_seconds`` and fails closed with structured warnings on any error or missing tool.
    - Reads JVM source files in full by default (``max_source_read_bytes=None``); when a cap is
      configured, oversized files emit explicit truncation warnings rather than silently degrading.
    - Files not covered by a runtime artifact remain ``status="unmeasured"`` with
      ``coverage_pct=None`` (never fabricated).
    """
    if max_source_read_bytes is not None and max_source_read_bytes <= 0:
        raise ValueError(f"max_source_read_bytes must be positive, got {max_source_read_bytes}")

    resolved_root = Path(repo_root).resolve()
    if not resolved_root.is_dir():
        raise FileNotFoundError(f"Repository directory does not exist: {resolved_root}")

    build_graph = discover_build_graph(resolved_root)
    warnings: list[str] = []

    # 1. Walk repository once to collect JVM sources and auxiliary harness files
    jvm_rel_paths: list[str] = []
    all_signal_paths: list[str] = []

    for dirpath, dirnames, filenames in os.walk(resolved_root, followlinks=False):
        dir_p = Path(dirpath)
        dirnames[:] = sorted(
            d for d in dirnames
            if d not in _PRUNE_DIRS
            and d not in {"target", "build"}
            and not (dir_p / d).is_symlink()
        )
        for fname in sorted(filenames):
            full = dir_p / fname
            if full.is_symlink():
                continue
            try:
                rel = full.relative_to(resolved_root).as_posix()
            except ValueError:
                continue
            suffix = PurePosixPath(fname).suffix.lower()
            if suffix in JVM_SOURCE_EXTENSIONS:
                jvm_rel_paths.append(rel)
            if (
                "META-INF/services/" in rel
                or fname.endswith(("_test.py", ".spec.ts", ".spec.tsx", ".spec.js", "Fuzzer.java", "FuzzTest.java"))
            ):
                all_signal_paths.append(rel)

    # 2. Classify every JVM source file
    prod_contents: dict[str, str] = {}
    prod_packages: dict[str, str] = {}
    prod_modules: dict[str, str] = {}
    prod_reasons: dict[str, str] = {}

    test_contents: dict[str, str] = {}
    test_packages: dict[str, str] = {}

    test_helper_files: list[str] = []
    excluded_non_prod_files: list[str] = []
    non_executable_files: list[tuple[str, str, str, str]] = []

    for rel in jvm_rel_paths:
        content, read_warning = _read_source_file(
            resolved_root / rel,
            rel,
            max_bytes=max_source_read_bytes,
        )
        if read_warning is not None:
            warnings.append(read_warning)
        role, module, pkg, reason = classify_jvm_file(rel, content_prefix=content)
        if role == "production":
            prod_contents[rel] = content
            prod_packages[rel] = pkg
            prod_modules[rel] = module
            prod_reasons[rel] = reason
        elif role == "test":
            test_contents[rel] = content
            test_packages[rel] = pkg
        elif role == "test_helper":
            test_helper_files.append(rel)
        elif role == "non_executable":
            non_executable_files.append((rel, module, pkg, reason))
        else:
            excluded_non_prod_files.append(rel)

    # 3. Collect black-box / SPI / integration harness signals
    harness_signals = collect_harness_signals(
        resolved_root,
        test_file_contents=test_contents,
        all_rel_paths=all_signal_paths,
    )
    has_blackbox = (
        harness_signals.spring_boot_tests > 0
        or harness_signals.quarkus_tests > 0
        or harness_signals.arquillian_tests > 0
        or harness_signals.playwright_tests > 0
        or harness_signals.ducktape_tests > 0
    )

    # 4. Compute full JVM import / package / transitive / SPI reachability
    reach = compute_jvm_reachability(
        prod_files=prod_contents,
        prod_packages=prod_packages,
        test_files=test_contents,
        test_packages=test_packages,
        spi_registrations=harness_signals.spi_registrations,
        has_blackbox_harness=has_blackbox,
        max_transitive_depth=max_transitive_depth,
    )
    warnings.extend(reach.warnings)

    # 5. Discover / optionally collect / load runtime coverage artifacts
    artifact_paths: list[Path]
    if artifacts is not None:
        artifact_paths = [Path(a).resolve() for a in artifacts]
    elif run_tests:
        collection = collect_coverage(
            resolved_root,
            timeout_seconds=timeout_seconds,
            source_rel_paths=jvm_rel_paths,
            build_graph=build_graph,
        )
        warnings.extend(collection.warnings)
        artifact_paths = list(collection.artifacts)
    else:
        artifact_paths = discover_coverage_artifacts(resolved_root)

    parsed_reports: list[CoverageReport] = []
    for art_path in artifact_paths:
        try:
            parsed_reports.append(_parse_any_artifact(art_path))
        except (OSError, ValueError) as exc:
            warnings.append(f"Failed to parse coverage artifact {art_path}: {exc}")

    merged_runtime: CoverageReport | None = None
    measured_by_path: dict[str, dict[CounterType, Counter]] = {}
    if parsed_reports:
        merged_runtime = merge_reports(parsed_reports, name=resolved_root.name)
        merged_runtime, measured_by_path = _resolve_sourcefiles_to_repo(
            merged_runtime,
            sorted(prod_contents),
            prod_packages,
        )

    # 6. Build per-file analysis records with strict epistemic separation
    file_records: list[FileAnalysisRecord] = []
    measured_count = 0
    unmeasured_count = 0

    for rel in sorted(prod_contents):
        lang = language_for_path(rel)
        module = prod_modules[rel]
        pkg = prod_packages[rel]
        reason = prod_reasons[rel]
        r_level = reach.level_by_file.get(rel, "unreached")
        r_tests = reach.linked_tests_by_file.get(rel, ())
        r_reasons = reach.reasons_by_file.get(rel, ())

        if rel in measured_by_path:
            measured_count += 1
            f_counters = measured_by_path[rel]
            line_c = f_counters.get("LINE", Counter("LINE"))
            inst_c = f_counters.get("INSTRUCTION", Counter("INSTRUCTION"))
            cov_pct = line_c.covered_pct if line_c.total > 0 else inst_c.covered_pct
            file_records.append(
                FileAnalysisRecord(
                    rel_path=rel,
                    language=lang,
                    module=module,
                    package_name=pkg,
                    role="production",
                    status="measured",
                    counters=f_counters,
                    lines_total=line_c.total,
                    lines_covered=line_c.covered,
                    coverage_pct=cov_pct,
                    reachability=r_level,
                    linked_tests=r_tests,
                    link_reasons=r_reasons,
                    classification_reason=reason,
                )
            )
        else:
            unmeasured_count += 1
            file_records.append(
                FileAnalysisRecord(
                    rel_path=rel,
                    language=lang,
                    module=module,
                    package_name=pkg,
                    role="production",
                    status="unmeasured",
                    counters=empty_counters(),
                    lines_total=None,
                    lines_covered=None,
                    coverage_pct=None,
                    reachability=r_level,
                    linked_tests=r_tests,
                    link_reasons=r_reasons,
                    classification_reason=reason,
                )
            )

    for rel, module, pkg, reason in sorted(non_executable_files):
        file_records.append(
            FileAnalysisRecord(
                rel_path=rel,
                language=language_for_path(rel),
                module=module,
                package_name=pkg,
                role="non_executable",
                status="non_executable",
                counters=empty_counters(),
                lines_total=None,
                lines_covered=None,
                coverage_pct=None,
                reachability=None,
                linked_tests=(),
                link_reasons=(),
                classification_reason=reason,
            )
        )

    # Determine epistemic mode
    sessions: tuple[SessionInfo, ...]
    packages: tuple[PackageCoverage, ...]
    if merged_runtime is None:
        mode: ReportMode = "static_reachability"
        source_format = "static"
        bundle_counters = empty_counters()
        sessions = ()
        packages = ()
        rel_artifacts: tuple[str, ...] = ()
    else:
        mode = "runtime" if unmeasured_count == 0 else "hybrid"
        source_format = merged_runtime.source_format if mode == "runtime" else "hybrid"
        bundle_counters = merged_runtime.counters
        sessions = merged_runtime.sessions
        packages = merged_runtime.packages
        rel_artifacts = tuple(
            str(p.relative_to(resolved_root).as_posix()) if p.is_relative_to(resolved_root) else str(p)
            for p in artifact_paths
        )

    return CoverageReport(
        name=resolved_root.name,
        mode=mode,
        source_format=source_format,
        sessions=sessions,
        packages=packages,
        counters=bundle_counters,
        artifacts=rel_artifacts,
        files=tuple(file_records),
        test_files=tuple(sorted(test_contents)),
        test_helper_files=tuple(sorted(test_helper_files)),
        excluded_non_prod_files=tuple(sorted(excluded_non_prod_files)),
        harness_signals=harness_signals,
        warnings=tuple(warnings),
    )
