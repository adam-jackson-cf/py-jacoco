"""JaCoCo coverage check rule parser and limit evaluator."""

from __future__ import annotations

from collections.abc import Sequence
from fnmatch import fnmatchcase

from py_jacoco.models import (
    COUNTER_TYPES,
    CheckResult,
    CheckRule,
    CheckViolation,
    Counter,
    CounterType,
    CoverageReport,
    ElementLevel,
    ValueType,
)

_VALID_ELEMENTS: frozenset[str] = frozenset({"BUNDLE", "PACKAGE", "CLASS", "SOURCEFILE", "METHOD"})
_VALID_COUNTERS: frozenset[str] = frozenset(COUNTER_TYPES)
_VALID_VALUES: frozenset[str] = frozenset(
    {"TOTALCOUNT", "COVEREDCOUNT", "MISSEDCOUNT", "COVEREDRATIO", "MISSEDRATIO"}
)


def _matches_patterns(name: str, includes: tuple[str, ...], excludes: tuple[str, ...]) -> bool:
    candidates = (name, name.replace("/", "."), name.replace(".", "/"))
    if includes and not any(
        fnmatchcase(cand, pat) for cand in candidates for pat in includes
    ):
        return False
    return not (
        excludes
        and any(fnmatchcase(cand, pat) for cand in candidates for pat in excludes)
    )


def _extract_value(counter: Counter, value_type: ValueType) -> float | None:
    if value_type == "TOTALCOUNT":
        return float(counter.total)
    if value_type == "COVEREDCOUNT":
        return float(counter.covered)
    if value_type == "MISSEDCOUNT":
        return float(counter.missed)
    if value_type == "COVEREDRATIO":
        return counter.covered_ratio
    if value_type == "MISSEDRATIO":
        return counter.missed_ratio
    raise ValueError(f"Unsupported check value type: {value_type}")


def _iter_elements(
    report: CoverageReport,
    level: ElementLevel,
) -> list[tuple[str, dict[CounterType, Counter]]]:
    if level == "BUNDLE":
        return [(report.name or "bundle", report.counters)]
    if level == "PACKAGE":
        return [(pkg.name or "(default)", pkg.counters) for pkg in report.packages]
    if level == "CLASS":
        return [
            (cls.name, cls.counters)
            for pkg in report.packages
            for cls in pkg.classes
        ]
    if level == "SOURCEFILE":
        return [
            (sf.qualified_name, sf.counters)
            for pkg in report.packages
            for sf in pkg.sourcefiles
        ]
    if level == "METHOD":
        return [
            (f"{cls.name}.{m.name}{m.desc}", m.counters)
            for pkg in report.packages
            for cls in pkg.classes
            for m in cls.methods
        ]
    raise ValueError(f"Unsupported check element level: {level}")


def check_rules(report: CoverageReport, rules: Sequence[CheckRule]) -> CheckResult:
    """Evaluate JaCoCo check rules against a ``CoverageReport``.

    Matches JaCoCo's ``Rule`` / ``Limit`` semantics:
    - Ratio limits (``COVEREDRATIO``, ``MISSEDRATIO``) are skipped when the counter total is 0.
    - ``minimum`` fails when ``actual < minimum``.
    - ``maximum`` fails when ``actual > maximum``.
    """
    violations: list[CheckViolation] = []
    checked = 0

    for rule in rules:
        elements = _iter_elements(report, rule.element)
        for element_name, counters in elements:
            if not _matches_patterns(element_name, rule.includes, rule.excludes):
                continue
            checked += 1
            counter = counters.get(rule.counter, Counter(rule.counter))
            actual = _extract_value(counter, rule.value)
            if actual is None:
                continue

            if rule.minimum is not None and actual < rule.minimum:
                violations.append(
                    CheckViolation(
                        rule=rule,
                        element_name=element_name,
                        actual=actual,
                        message=(
                            f"Rule violated for {rule.element.lower()} {element_name}: "
                            f"{rule.counter.lower()} {rule.value.lower()} is {actual:.4f}, "
                            f"but expected minimum is {rule.minimum:.4f}"
                        ),
                    )
                )
            if rule.maximum is not None and actual > rule.maximum:
                violations.append(
                    CheckViolation(
                        rule=rule,
                        element_name=element_name,
                        actual=actual,
                        message=(
                            f"Rule violated for {rule.element.lower()} {element_name}: "
                            f"{rule.counter.lower()} {rule.value.lower()} is {actual:.4f}, "
                            f"but expected maximum is {rule.maximum:.4f}"
                        ),
                    )
                )

    return CheckResult(
        passed=len(violations) == 0,
        violations=tuple(violations),
        checked_elements=checked,
    )


def parse_check_rule(spec: str) -> CheckRule:
    """Parse a CLI check-rule specification.

    Syntax: ``ELEMENT:COUNTER:VALUE:key=val[:key=val...]``
    Example: ``BUNDLE:LINE:COVEREDRATIO:min=0.80``
    Example: ``PACKAGE:BRANCH:MISSEDCOUNT:max=20:include=org/example/*``
    """
    parts = [p.strip() for p in spec.split(":") if p.strip()]
    if len(parts) < 4:
        raise ValueError(
            f"Invalid rule spec {spec!r}; expected ELEMENT:COUNTER:VALUE:min=<v>|max=<v>"
        )

    element_raw = parts[0].upper()
    counter_raw = parts[1].upper()
    value_raw = parts[2].upper()
    if element_raw not in _VALID_ELEMENTS:
        raise ValueError(f"Invalid rule element {element_raw!r}")
    if counter_raw not in _VALID_COUNTERS:
        raise ValueError(f"Invalid rule counter {counter_raw!r}")
    if value_raw not in _VALID_VALUES:
        raise ValueError(f"Invalid rule value {value_raw!r}")

    minimum: float | None = None
    maximum: float | None = None
    includes: list[str] = []
    excludes: list[str] = []

    for token in parts[3:]:
        if "=" not in token:
            raise ValueError(f"Expected key=value in rule spec token {token!r}")
        key, val = token.split("=", 1)
        key_l = key.strip().lower()
        val_s = val.strip()
        if key_l in {"min", "minimum"}:
            minimum = float(val_s)
        elif key_l in {"max", "maximum"}:
            maximum = float(val_s)
        elif key_l in {"include", "includes"}:
            includes.extend(x.strip() for x in val_s.split(",") if x.strip())
        elif key_l in {"exclude", "excludes"}:
            excludes.extend(x.strip() for x in val_s.split(",") if x.strip())
        else:
            raise ValueError(f"Unknown rule option {key!r}")

    if minimum is None and maximum is None:
        raise ValueError(f"Rule spec {spec!r} must define at least min=... or max=...")

    element: ElementLevel = element_raw  # type: ignore[assignment]
    counter: CounterType = counter_raw  # type: ignore[assignment]
    value: ValueType = value_raw  # type: ignore[assignment]
    return CheckRule(
        element=element,
        counter=counter,
        value=value,
        minimum=minimum,
        maximum=maximum,
        includes=tuple(includes),
        excludes=tuple(excludes),
    )
