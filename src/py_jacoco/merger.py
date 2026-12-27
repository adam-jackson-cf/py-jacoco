"""Multi-module and multi-run JaCoCo/Scoverage report merging."""

from __future__ import annotations

from collections.abc import Sequence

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
    sum_counters,
)


def _union_counter(a: Counter, b: Counter) -> Counter:
    """Merge two counters for the same code element across two test runs (union coverage)."""
    total = max(a.total, b.total)
    covered = min(total, max(a.covered, b.covered))
    missed = max(0, total - covered)
    return Counter(type=a.type, missed=missed, covered=covered)


def _union_counters(
    a: dict[CounterType, Counter],
    b: dict[CounterType, Counter],
) -> dict[CounterType, Counter]:
    return {
        ct: _union_counter(
            a.get(ct, Counter(ct)),
            b.get(ct, Counter(ct)),
        )
        for ct in COUNTER_TYPES
    }


def _merge_line(a: LineCoverage, b: LineCoverage) -> LineCoverage:
    total_i = max(a.mi + a.ci, b.mi + b.ci)
    ci = min(total_i, max(a.ci, b.ci))
    mi = max(0, total_i - ci)
    total_b = max(a.mb + a.cb, b.mb + b.cb)
    cb = min(total_b, max(a.cb, b.cb))
    mb = max(0, total_b - cb)
    return LineCoverage(nr=a.nr, mi=mi, ci=ci, mb=mb, cb=cb)


def _merge_methods(
    existing: tuple[MethodCoverage, ...],
    incoming: tuple[MethodCoverage, ...],
) -> tuple[MethodCoverage, ...]:
    method_map: dict[tuple[str, str], MethodCoverage] = {}
    order: list[tuple[str, str]] = []
    for m in existing:
        key = (m.name, m.desc)
        method_map[key] = m
        order.append(key)
    for m in incoming:
        key = (m.name, m.desc)
        if key in method_map:
            prev = method_map[key]
            method_map[key] = MethodCoverage(
                name=prev.name,
                desc=prev.desc,
                line=prev.line if prev.line is not None else m.line,
                counters=_union_counters(prev.counters, m.counters),
            )
        else:
            method_map[key] = m
            order.append(key)
    return tuple(method_map[k] for k in order)


def _merge_class(existing: ClassCoverage, incoming: ClassCoverage) -> ClassCoverage:
    methods = _merge_methods(existing.methods, incoming.methods)
    counters = _union_counters(existing.counters, incoming.counters)
    if methods:
        m_sum = sum_counters([m.counters for m in methods])
        for ct in ("INSTRUCTION", "BRANCH", "COMPLEXITY", "METHOD"):
            if m_sum[ct].total > 0:
                counters[ct] = m_sum[ct]
        cls_cov = 1 if counters["METHOD"].covered > 0 or counters["INSTRUCTION"].covered > 0 else 0
        counters["CLASS"] = Counter("CLASS", missed=1 - cls_cov, covered=cls_cov)
    return ClassCoverage(
        name=existing.name,
        sourcefilename=existing.sourcefilename or incoming.sourcefilename,
        methods=methods,
        counters=counters,
    )


def _merge_sourcefile(existing: SourceFileCoverage, incoming: SourceFileCoverage) -> SourceFileCoverage:
    line_map: dict[int, LineCoverage] = {lr.nr: lr for lr in existing.lines}
    for lr in incoming.lines:
        if lr.nr in line_map:
            line_map[lr.nr] = _merge_line(line_map[lr.nr], lr)
        else:
            line_map[lr.nr] = lr

    merged_lines = tuple(line_map[nr] for nr in sorted(line_map))
    counters = _union_counters(existing.counters, incoming.counters)
    if merged_lines:
        inst_m = sum(lr.mi for lr in merged_lines)
        inst_c = sum(lr.ci for lr in merged_lines)
        br_m = sum(lr.mb for lr in merged_lines)
        br_c = sum(lr.cb for lr in merged_lines)
        line_c = sum(1 for lr in merged_lines if lr.ci > 0)
        line_m = sum(1 for lr in merged_lines if lr.ci == 0 and lr.mi > 0)
        counters["INSTRUCTION"] = Counter("INSTRUCTION", missed=inst_m, covered=inst_c)
        counters["BRANCH"] = Counter("BRANCH", missed=br_m, covered=br_c)
        counters["LINE"] = Counter("LINE", missed=line_m, covered=line_c)

    return SourceFileCoverage(
        name=existing.name,
        package_name=existing.package_name,
        resolved_path=existing.resolved_path or incoming.resolved_path,
        lines=merged_lines,
        counters=counters,
    )


def merge_reports(reports: Sequence[CoverageReport], *, name: str = "merged") -> CoverageReport:
    """Merge multiple ``CoverageReport`` instances across modules or test runs."""
    if not reports:
        return CoverageReport(name=name, mode="runtime", source_format="merged")
    if len(reports) == 1:
        single = reports[0]
        return CoverageReport(
            name=name if name != "merged" else single.name,
            mode=single.mode,
            source_format=single.source_format,
            sessions=single.sessions,
            packages=single.packages,
            counters=single.counters,
            artifacts=single.artifacts,
            files=single.files,
            test_files=single.test_files,
            test_helper_files=single.test_helper_files,
            excluded_non_prod_files=single.excluded_non_prod_files,
            harness_signals=single.harness_signals,
            warnings=single.warnings,
        )

    seen_sessions: set[SessionInfo] = set()
    sessions: list[SessionInfo] = []
    artifacts: list[str] = []
    seen_artifacts: set[str] = set()
    warnings: list[str] = []

    pkg_order: list[str] = []
    pkg_classes: dict[str, dict[str, ClassCoverage]] = {}
    pkg_class_order: dict[str, list[str]] = {}
    pkg_sfs: dict[str, dict[str, SourceFileCoverage]] = {}
    pkg_sf_order: dict[str, list[str]] = {}

    for rep in reports:
        for sess in rep.sessions:
            if sess not in seen_sessions:
                seen_sessions.add(sess)
                sessions.append(sess)
        for art in rep.artifacts:
            if art not in seen_artifacts:
                seen_artifacts.add(art)
                artifacts.append(art)
        warnings.extend(rep.warnings)

        for pkg in rep.packages:
            if pkg.name not in pkg_classes:
                pkg_order.append(pkg.name)
                pkg_classes[pkg.name] = {}
                pkg_class_order[pkg.name] = []
                pkg_sfs[pkg.name] = {}
                pkg_sf_order[pkg.name] = []

            for cls in pkg.classes:
                if cls.name in pkg_classes[pkg.name]:
                    pkg_classes[pkg.name][cls.name] = _merge_class(
                        pkg_classes[pkg.name][cls.name], cls
                    )
                else:
                    pkg_classes[pkg.name][cls.name] = cls
                    pkg_class_order[pkg.name].append(cls.name)

            for sf in pkg.sourcefiles:
                if sf.name in pkg_sfs[pkg.name]:
                    pkg_sfs[pkg.name][sf.name] = _merge_sourcefile(
                        pkg_sfs[pkg.name][sf.name], sf
                    )
                else:
                    pkg_sfs[pkg.name][sf.name] = sf
                    pkg_sf_order[pkg.name].append(sf.name)

    merged_packages: list[PackageCoverage] = []
    for pkg_name in pkg_order:
        classes = tuple(pkg_classes[pkg_name][k] for k in pkg_class_order[pkg_name])
        sfs = tuple(pkg_sfs[pkg_name][k] for k in pkg_sf_order[pkg_name])
        if classes:
            pkg_counters = sum_counters([c.counters for c in classes])
            # Prefer sourcefile-derived LINE counter when sourcefiles have exact line info
            if sfs:
                sf_line_sum = sum_counters([sf.counters for sf in sfs])
                if sf_line_sum["LINE"].total > 0 and pkg_counters["LINE"].total == 0:
                    pkg_counters["LINE"] = sf_line_sum["LINE"]
        else:
            pkg_counters = sum_counters([sf.counters for sf in sfs])
        merged_packages.append(
            PackageCoverage(
                name=pkg_name,
                classes=classes,
                sourcefiles=sfs,
                counters=pkg_counters,
            )
        )

    bundle_counters = sum_counters([p.counters for p in merged_packages])
    return CoverageReport(
        name=name,
        mode="runtime",
        source_format="merged",
        sessions=tuple(sessions),
        packages=tuple(merged_packages),
        counters=bundle_counters,
        artifacts=tuple(artifacts),
        warnings=tuple(warnings),
    )
