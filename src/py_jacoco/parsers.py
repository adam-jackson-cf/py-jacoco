"""Parsers for JaCoCo XML, JaCoCo CSV, and Scoverage XML coverage reports."""

from __future__ import annotations

import csv
import io
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path, PurePosixPath

from py_jacoco.models import (
    COUNTER_TYPES,
    ClassCoverage,
    Counter,
    CounterType,
    CoverageReport,
    LineCoverage,
    MethodCoverage,
    PackageCoverage,
    SessionInfo,
    SourceFileCoverage,
    empty_counters,
    sum_counters,
)
from py_jacoco.xml_safety import local_tag, parse_xml_safe

_VALID_COUNTER_TYPES: frozenset[str] = frozenset(COUNTER_TYPES)

_JACOCO_CSV_REQUIRED_COLUMNS: tuple[str, ...] = (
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


def _read_xml_source(source: Path | str | bytes) -> tuple[str | bytes, str | None]:
    """Return ``(raw_or_str_xml, artifact_path_or_none)`` preserving raw bytes for UTF-16/UTF-32 detection."""
    if isinstance(source, bytes):
        return source, None
    if isinstance(source, Path):
        return source.read_bytes(), str(source)
    stripped = source.lstrip("\ufeff \t\r\n")
    if stripped.startswith("<"):
        return source, None
    path = Path(source)
    return path.read_bytes(), str(path)


def _read_text_source(source: Path | str | bytes, *, xml_hint: bool = False) -> tuple[str, str | None]:
    """Return ``(content, artifact_path_or_none)`` from a Path, file path string, or inline payload."""
    if isinstance(source, bytes):
        return source.decode("utf-8-sig", errors="replace"), None
    if isinstance(source, Path):
        return source.read_text(encoding="utf-8-sig"), str(source)
    stripped = source.lstrip()
    if xml_hint and stripped.startswith("<"):
        return source, None
    if not xml_hint and "\n" in source:
        return source, None
    path = Path(source)
    return path.read_text(encoding="utf-8-sig"), str(path)


def _parse_int(value: str | None, default: int = 0) -> int:
    if value is None or value == "":
        return default
    return int(value)


def _parse_non_negative_int(value: str | None, default: int = 0) -> int:
    parsed = _parse_int(value, default)
    return max(0, parsed)


def _extract_counters(element: ET.Element) -> dict[CounterType, Counter]:
    counters = empty_counters()
    for child in element:
        if local_tag(child.tag) != "counter":
            continue
        raw_type = child.attrib.get("type", "").upper()
        if raw_type not in _VALID_COUNTER_TYPES:
            continue
        ct: CounterType = raw_type  # type: ignore[assignment]
        missed = _parse_non_negative_int(child.attrib.get("missed"))
        covered = _parse_non_negative_int(child.attrib.get("covered"))
        counters[ct] = Counter(type=ct, missed=missed, covered=covered)
    return counters


def _has_counter_children(element: ET.Element) -> bool:
    return any(local_tag(child.tag) == "counter" for child in element)


def _parse_package_element(pkg_el: ET.Element) -> PackageCoverage:
    pkg_name = pkg_el.attrib.get("name", "")
    classes: list[ClassCoverage] = []
    sourcefiles: list[SourceFileCoverage] = []

    for child in pkg_el:
        tag = local_tag(child.tag)
        if tag == "class":
            cls_name = child.attrib.get("name", "")
            src_name = child.attrib.get("sourcefilename")
            methods: list[MethodCoverage] = []
            for m_el in child:
                if local_tag(m_el.tag) != "method":
                    continue
                line_attr = m_el.attrib.get("line")
                parsed_m_line = int(line_attr) if line_attr is not None and line_attr != "" else None
                m_line = parsed_m_line if parsed_m_line is not None and parsed_m_line > 0 else None
                methods.append(
                    MethodCoverage(
                        name=m_el.attrib.get("name", ""),
                        desc=m_el.attrib.get("desc", ""),
                        line=m_line,
                        counters=_extract_counters(m_el),
                    )
                )
            cls_counters = (
                _extract_counters(child)
                if _has_counter_children(child)
                else sum_counters([m.counters for m in methods])
            )
            classes.append(
                ClassCoverage(
                    name=cls_name,
                    sourcefilename=src_name,
                    methods=tuple(methods),
                    counters=cls_counters,
                )
            )
        elif tag == "sourcefile":
            sf_name = child.attrib.get("name", "")
            lines: list[LineCoverage] = []
            for l_el in child:
                if local_tag(l_el.tag) != "line":
                    continue
                nr_attr = l_el.attrib.get("nr")
                if nr_attr is None or nr_attr == "":
                    continue
                nr = _parse_int(nr_attr)
                if nr <= 0:
                    continue
                lines.append(
                    LineCoverage(
                        nr=nr,
                        mi=_parse_non_negative_int(l_el.attrib.get("mi")),
                        ci=_parse_non_negative_int(l_el.attrib.get("ci")),
                        mb=_parse_non_negative_int(l_el.attrib.get("mb")),
                        cb=_parse_non_negative_int(l_el.attrib.get("cb")),
                    )
                )
            sf_counters = _extract_counters(child)
            sourcefiles.append(
                SourceFileCoverage(
                    name=sf_name,
                    package_name=pkg_name,
                    lines=tuple(lines),
                    counters=sf_counters,
                )
            )

    pkg_counters = (
        _extract_counters(pkg_el)
        if _has_counter_children(pkg_el)
        else sum_counters([c.counters for c in classes])
    )
    return PackageCoverage(
        name=pkg_name,
        classes=tuple(classes),
        sourcefiles=tuple(sourcefiles),
        counters=pkg_counters,
    )


def _collect_packages_from_node(node: ET.Element, out: list[PackageCoverage]) -> None:
    for child in node:
        tag = local_tag(child.tag)
        if tag == "package":
            out.append(_parse_package_element(child))
        elif tag == "group":
            _collect_packages_from_node(child, out)


def parse_jacoco_xml(source: Path | str | bytes) -> CoverageReport:
    """Parse a JaCoCo XML report (``jacoco.xml`` / ``jacocoTestReport.xml``)."""
    content, artifact = _read_xml_source(source)
    root = parse_xml_safe(content, allow_jacoco_dtd=True)
    if local_tag(root.tag) != "report":
        raise ValueError(f"Expected <report> root element in JaCoCo XML, got <{root.tag}>")

    report_name = root.attrib.get("name", "")
    sessions: list[SessionInfo] = []
    for child in root:
        if local_tag(child.tag) == "sessioninfo":
            sessions.append(
                SessionInfo(
                    id=child.attrib.get("id", ""),
                    start_time=_parse_int(child.attrib.get("start")),
                    dump_time=_parse_int(child.attrib.get("dump")),
                )
            )

    packages: list[PackageCoverage] = []
    _collect_packages_from_node(root, packages)

    report_counters = (
        _extract_counters(root)
        if _has_counter_children(root)
        else sum_counters([p.counters for p in packages])
    )

    return CoverageReport(
        name=report_name,
        mode="runtime",
        source_format="jacoco_xml",
        sessions=tuple(sessions),
        packages=tuple(packages),
        counters=report_counters,
        artifacts=(artifact,) if artifact else (),
    )


def parse_jacoco_csv(source: Path | str) -> CoverageReport:
    """Parse a JaCoCo CSV report (``jacoco.csv``)."""
    content, artifact = _read_text_source(source, xml_hint=False)
    reader = csv.DictReader(io.StringIO(content))
    if reader.fieldnames is None:
        raise ValueError("Empty JaCoCo CSV file")

    missing_cols = [c for c in _JACOCO_CSV_REQUIRED_COLUMNS if c not in reader.fieldnames]
    if missing_cols:
        raise ValueError(f"Invalid JaCoCo CSV header; missing columns: {', '.join(missing_cols)}")

    report_name = ""
    pkg_classes: dict[str, list[ClassCoverage]] = defaultdict(list)

    for row in reader:
        group = (row.get("GROUP") or "").strip()
        if group and not report_name:
            report_name = group
        pkg_dotted = (row.get("PACKAGE") or "").strip()
        pkg_internal = pkg_dotted.replace(".", "/")
        cls_simple = (row.get("CLASS") or "").strip()
        if not cls_simple:
            continue

        # JaCoCo CSV prints inner classes with '.' (e.g. Semver.Builder); XML uses '$'
        cls_internal_simple = cls_simple.replace(".", "$")
        cls_full = f"{pkg_internal}/{cls_internal_simple}" if pkg_internal else cls_internal_simple

        inst_m = _parse_non_negative_int(row.get("INSTRUCTION_MISSED"))
        inst_c = _parse_non_negative_int(row.get("INSTRUCTION_COVERED"))
        br_m = _parse_non_negative_int(row.get("BRANCH_MISSED"))
        br_c = _parse_non_negative_int(row.get("BRANCH_COVERED"))
        line_m = _parse_non_negative_int(row.get("LINE_MISSED"))
        line_c = _parse_non_negative_int(row.get("LINE_COVERED"))
        comp_m = _parse_non_negative_int(row.get("COMPLEXITY_MISSED"))
        comp_c = _parse_non_negative_int(row.get("COMPLEXITY_COVERED"))
        meth_m = _parse_non_negative_int(row.get("METHOD_MISSED"))
        meth_c = _parse_non_negative_int(row.get("METHOD_COVERED"))
        cls_covered = 1 if (meth_c > 0 or inst_c > 0 or line_c > 0) else 0
        cls_missed = 1 - cls_covered

        counters: dict[CounterType, Counter] = {
            "INSTRUCTION": Counter("INSTRUCTION", missed=inst_m, covered=inst_c),
            "BRANCH": Counter("BRANCH", missed=br_m, covered=br_c),
            "LINE": Counter("LINE", missed=line_m, covered=line_c),
            "COMPLEXITY": Counter("COMPLEXITY", missed=comp_m, covered=comp_c),
            "METHOD": Counter("METHOD", missed=meth_m, covered=meth_c),
            "CLASS": Counter("CLASS", missed=cls_missed, covered=cls_covered),
        }
        pkg_classes[pkg_internal].append(
            ClassCoverage(name=cls_full, sourcefilename=None, methods=(), counters=counters)
        )

    packages: list[PackageCoverage] = []
    for pkg_name, classes in pkg_classes.items():
        packages.append(
            PackageCoverage(
                name=pkg_name,
                classes=tuple(classes),
                sourcefiles=(),
                counters=sum_counters([c.counters for c in classes]),
            )
        )

    return CoverageReport(
        name=report_name or "jacoco-csv",
        mode="runtime",
        source_format="jacoco_csv",
        sessions=(),
        packages=tuple(packages),
        counters=sum_counters([p.counters for p in packages]),
        artifacts=(artifact,) if artifact else (),
    )


def parse_scoverage_xml(source: Path | str | bytes) -> CoverageReport:
    """Parse a Scoverage XML report (``scoverage.xml``) into a ``CoverageReport``."""
    content, artifact = _read_xml_source(source)
    root = parse_xml_safe(content, allow_jacoco_dtd=False)
    if local_tag(root.tag) != "scoverage":
        raise ValueError(f"Expected <scoverage> root element in Scoverage XML, got <{root.tag}>")

    packages_el: ET.Element | None = None
    for child in root:
        if local_tag(child.tag) == "packages":
            packages_el = child
            break

    packages: list[PackageCoverage] = []
    if packages_el is not None:
        for pkg_el in packages_el:
            if local_tag(pkg_el.tag) != "package":
                continue
            pkg_dotted = pkg_el.attrib.get("name", "")
            pkg_internal = pkg_dotted.replace(".", "/")

            classes: list[ClassCoverage] = []
            # Group statements by source file within this package
            sf_lines_map: dict[str, dict[int, list[tuple[bool, bool]]]] = defaultdict(
                lambda: defaultdict(list)
            )
            sf_counters_map: dict[str, list[dict[CounterType, Counter]]] = defaultdict(list)

            classes_container: ET.Element | None = None
            for child in pkg_el:
                if local_tag(child.tag) == "classes":
                    classes_container = child
                    break

            if classes_container is not None:
                for cls_el in classes_container:
                    if local_tag(cls_el.tag) != "class":
                        continue
                    cls_dotted = cls_el.attrib.get("name", "")
                    cls_internal = cls_dotted.replace(".", "/")
                    filename_raw = cls_el.attrib.get("filename", "")
                    normalized_filename = filename_raw.replace("\\", "/")
                    sf_name = (
                        PurePosixPath(normalized_filename).name
                        if normalized_filename
                        else f"{cls_internal.rsplit('/', 1)[-1]}.scala"
                    )

                    methods: list[MethodCoverage] = []
                    cls_line_hits: dict[int, list[tuple[bool, bool]]] = defaultdict(list)
                    cls_stmt_covered = 0
                    cls_stmt_missed = 0
                    cls_br_covered = 0
                    cls_br_missed = 0
                    cls_meth_covered = 0
                    cls_meth_missed = 0

                    methods_container: ET.Element | None = None
                    for c_child in cls_el:
                        if local_tag(c_child.tag) == "methods":
                            methods_container = c_child
                            break

                    if methods_container is not None:
                        for m_el in methods_container:
                            if local_tag(m_el.tag) != "method":
                                continue
                            m_name = m_el.attrib.get("name", "")
                            m_stmt_cov = 0
                            m_stmt_mis = 0
                            m_br_cov = 0
                            m_br_mis = 0
                            m_lines: dict[int, list[bool]] = defaultdict(list)
                            first_line: int | None = None

                            stmts_container: ET.Element | None = None
                            for m_child in m_el:
                                if local_tag(m_child.tag) == "statements":
                                    stmts_container = m_child
                                    break

                            if stmts_container is not None:
                                for st_el in stmts_container:
                                    if local_tag(st_el.tag) != "statement":
                                        continue
                                    if st_el.attrib.get("ignored", "false").lower() == "true":
                                        continue
                                    invoked = _parse_int(st_el.attrib.get("invocation-count")) > 0
                                    is_branch = st_el.attrib.get("branch", "false").lower() == "true"
                                    line_nr = _parse_int(st_el.attrib.get("line"))
                                    if line_nr > 0:
                                        if first_line is None or line_nr < first_line:
                                            first_line = line_nr
                                        m_lines[line_nr].append(invoked)
                                        cls_line_hits[line_nr].append((invoked, is_branch))
                                        sf_lines_map[sf_name][line_nr].append((invoked, is_branch))
                                    if invoked:
                                        m_stmt_cov += 1
                                        if is_branch:
                                            m_br_cov += 1
                                    else:
                                        m_stmt_mis += 1
                                        if is_branch:
                                            m_br_mis += 1

                            m_line_cov = sum(1 for hits in m_lines.values() if any(hits))
                            m_line_mis = len(m_lines) - m_line_cov
                            m_executed = m_stmt_cov > 0
                            if m_stmt_cov + m_stmt_mis > 0:
                                if m_executed:
                                    cls_meth_covered += 1
                                else:
                                    cls_meth_missed += 1
                            m_counters: dict[CounterType, Counter] = {
                                "INSTRUCTION": Counter("INSTRUCTION", missed=m_stmt_mis, covered=m_stmt_cov),
                                "BRANCH": Counter("BRANCH", missed=m_br_mis, covered=m_br_cov),
                                "LINE": Counter("LINE", missed=m_line_mis, covered=m_line_cov),
                                "COMPLEXITY": Counter(
                                    "COMPLEXITY",
                                    missed=(0 if m_executed else 1) + m_br_mis,
                                    covered=(1 if m_executed else 0) + m_br_cov,
                                ),
                                "METHOD": Counter(
                                    "METHOD",
                                    missed=0 if m_executed else (1 if m_stmt_cov + m_stmt_mis > 0 else 0),
                                    covered=1 if m_executed else 0,
                                ),
                                "CLASS": Counter("CLASS", missed=0, covered=0),
                            }
                            methods.append(
                                MethodCoverage(name=m_name, desc="", line=first_line, counters=m_counters)
                            )
                            cls_stmt_covered += m_stmt_cov
                            cls_stmt_missed += m_stmt_mis
                            cls_br_covered += m_br_cov
                            cls_br_missed += m_br_mis

                    # Fallback when <class> attributes are present but no <statements> children exist
                    if cls_stmt_covered == 0 and cls_stmt_missed == 0:
                        attr_total = _parse_non_negative_int(cls_el.attrib.get("statement-count"))
                        attr_cov = min(
                            attr_total,
                            _parse_non_negative_int(cls_el.attrib.get("statements-invoked")),
                        )
                        if attr_total > 0:
                            cls_stmt_covered = attr_cov
                            cls_stmt_missed = max(0, attr_total - attr_cov)

                    cls_line_cov = sum(
                        1 for hits in cls_line_hits.values() if any(inv for inv, _ in hits)
                    )
                    cls_line_mis = len(cls_line_hits) - cls_line_cov
                    if not cls_line_hits and (cls_stmt_covered + cls_stmt_missed) > 0:
                        cls_line_cov = cls_stmt_covered
                        cls_line_mis = cls_stmt_missed

                    cls_has_stmts = (cls_stmt_covered + cls_stmt_missed) > 0
                    cls_executed = cls_stmt_covered > 0
                    cls_counters: dict[CounterType, Counter] = {
                        "INSTRUCTION": Counter("INSTRUCTION", missed=cls_stmt_missed, covered=cls_stmt_covered),
                        "BRANCH": Counter("BRANCH", missed=cls_br_missed, covered=cls_br_covered),
                        "LINE": Counter("LINE", missed=cls_line_mis, covered=cls_line_cov),
                        "COMPLEXITY": Counter(
                            "COMPLEXITY",
                            missed=cls_meth_missed + cls_br_missed,
                            covered=cls_meth_covered + cls_br_covered,
                        ),
                        "METHOD": Counter("METHOD", missed=cls_meth_missed, covered=cls_meth_covered),
                        "CLASS": Counter(
                            "CLASS",
                            missed=0 if cls_executed else (1 if cls_has_stmts else 0),
                            covered=1 if cls_executed else 0,
                        ),
                    }
                    classes.append(
                        ClassCoverage(
                            name=cls_internal,
                            sourcefilename=sf_name,
                            methods=tuple(methods),
                            counters=cls_counters,
                        )
                    )
                    sf_counters_map[sf_name].append(cls_counters)

            sourcefiles: list[SourceFileCoverage] = []
            for sf_name, sf_cls_counters in sf_counters_map.items():
                line_map = sf_lines_map.get(sf_name, {})
                line_records: list[LineCoverage] = []
                for nr in sorted(line_map):
                    entries = line_map[nr]
                    ci = sum(1 for inv, _ in entries if inv)
                    mi = sum(1 for inv, _ in entries if not inv)
                    cb = sum(1 for inv, br in entries if br and inv)
                    mb = sum(1 for inv, br in entries if br and not inv)
                    line_records.append(LineCoverage(nr=nr, mi=mi, ci=ci, mb=mb, cb=cb))
                sf_sum = sum_counters(sf_cls_counters)
                if line_records:
                    sf_line_cov = sum(1 for lr in line_records if lr.ci > 0)
                    sf_line_mis = len(line_records) - sf_line_cov
                    sf_sum["LINE"] = Counter("LINE", missed=sf_line_mis, covered=sf_line_cov)
                sourcefiles.append(
                    SourceFileCoverage(
                        name=sf_name,
                        package_name=pkg_internal,
                        lines=tuple(line_records),
                        counters=sf_sum,
                    )
                )

            packages.append(
                PackageCoverage(
                    name=pkg_internal,
                    classes=tuple(classes),
                    sourcefiles=tuple(sourcefiles),
                    counters=sum_counters([c.counters for c in classes]),
                )
            )

    report_counters = sum_counters([p.counters for p in packages])
    # Fallback to root attributes if no <packages> were present
    if not packages:
        stmt_total = _parse_non_negative_int(root.attrib.get("statement-count"))
        stmt_cov = min(
            stmt_total,
            _parse_non_negative_int(root.attrib.get("statements-invoked")),
        )
        if stmt_total > 0:
            report_counters["INSTRUCTION"] = Counter(
                "INSTRUCTION", missed=max(0, stmt_total - stmt_cov), covered=stmt_cov
            )
            report_counters["LINE"] = Counter(
                "LINE", missed=max(0, stmt_total - stmt_cov), covered=stmt_cov
            )

    return CoverageReport(
        name="scoverage",
        mode="runtime",
        source_format="scoverage_xml",
        sessions=(),
        packages=tuple(packages),
        counters=report_counters,
        artifacts=(artifact,) if artifact else (),
    )
