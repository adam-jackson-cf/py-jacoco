"""Core data models for py-jacoco."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

CounterType = Literal["INSTRUCTION", "BRANCH", "LINE", "COMPLEXITY", "METHOD", "CLASS"]
COUNTER_TYPES: tuple[CounterType, ...] = (
    "INSTRUCTION",
    "BRANCH",
    "LINE",
    "COMPLEXITY",
    "METHOD",
    "CLASS",
)

ElementLevel = Literal["BUNDLE", "PACKAGE", "CLASS", "SOURCEFILE", "METHOD"]
ValueType = Literal["TOTALCOUNT", "COVEREDCOUNT", "MISSEDCOUNT", "COVEREDRATIO", "MISSEDRATIO"]

FileRole = Literal[
    "production",
    "test",
    "test_helper",
    "test_fixture",
    "test_framework",
    "benchmark",
    "docs",
    "generated",
    "non_executable",
]
CoverageStatus = Literal["measured", "unmeasured", "non_executable"]
ReportMode = Literal["runtime", "static_reachability", "hybrid"]
ReachabilityLevel = Literal[
    "direct_import",
    "wildcard_import",
    "same_package",
    "transitive_import",
    "spi_harness",
    "integration_harness",
    "unreached",
]


@dataclass(frozen=True, slots=True)
class Counter:
    """Single JaCoCo counter (missed + covered counts)."""

    type: CounterType
    missed: int = 0
    covered: int = 0

    @property
    def total(self) -> int:
        return self.missed + self.covered

    @property
    def covered_ratio(self) -> float | None:
        total = self.total
        if total == 0:
            return None
        return self.covered / total

    @property
    def missed_ratio(self) -> float | None:
        total = self.total
        if total == 0:
            return None
        return self.missed / total

    @property
    def covered_pct(self) -> float | None:
        ratio = self.covered_ratio
        if ratio is None:
            return None
        return ratio * 100.0

    def add(self, other: Counter) -> Counter:
        if self.type != other.type:
            raise ValueError(f"Cannot add counters of different types: {self.type} vs {other.type}")
        return Counter(
            type=self.type,
            missed=self.missed + other.missed,
            covered=self.covered + other.covered,
        )


def empty_counters() -> dict[CounterType, Counter]:
    """Return zero-initialized counters for all 6 JaCoCo counter types."""
    return {ct: Counter(type=ct, missed=0, covered=0) for ct in COUNTER_TYPES}


def sum_counters(counter_maps: list[dict[CounterType, Counter]]) -> dict[CounterType, Counter]:
    """Sum multiple counter maps by counter type."""
    totals_missed: dict[CounterType, int] = {ct: 0 for ct in COUNTER_TYPES}
    totals_covered: dict[CounterType, int] = {ct: 0 for ct in COUNTER_TYPES}
    for cmap in counter_maps:
        for ct in COUNTER_TYPES:
            c = cmap.get(ct)
            if c is not None:
                totals_missed[ct] += c.missed
                totals_covered[ct] += c.covered
    return {
        ct: Counter(type=ct, missed=totals_missed[ct], covered=totals_covered[ct])
        for ct in COUNTER_TYPES
    }


@dataclass(frozen=True, slots=True)
class LineCoverage:
    """Per-line JaCoCo instruction and branch coverage."""

    nr: int
    mi: int = 0
    ci: int = 0
    mb: int = 0
    cb: int = 0

    @property
    def status(self) -> Literal["covered", "partial", "missed", "empty"]:
        if self.mi == 0 and self.ci == 0 and self.mb == 0 and self.cb == 0:
            return "empty"
        if self.ci == 0 and self.cb == 0:
            return "missed"
        if self.mi > 0 or self.mb > 0:
            return "partial"
        return "covered"

    @property
    def is_covered(self) -> bool:
        return self.ci > 0


@dataclass(frozen=True, slots=True)
class MethodCoverage:
    """Method-level JaCoCo coverage."""

    name: str
    desc: str
    line: int | None
    counters: dict[CounterType, Counter] = field(default_factory=empty_counters)


@dataclass(frozen=True, slots=True)
class ClassCoverage:
    """Class-level JaCoCo coverage."""

    name: str
    sourcefilename: str | None
    methods: tuple[MethodCoverage, ...] = ()
    counters: dict[CounterType, Counter] = field(default_factory=empty_counters)

    @property
    def package_name(self) -> str:
        if "/" in self.name:
            return self.name.rsplit("/", 1)[0]
        return ""

    @property
    def simple_name(self) -> str:
        if "/" in self.name:
            return self.name.rsplit("/", 1)[1]
        return self.name


@dataclass(frozen=True, slots=True)
class SourceFileCoverage:
    """Source-file-level JaCoCo coverage."""

    name: str
    package_name: str
    resolved_path: str | None = None
    lines: tuple[LineCoverage, ...] = ()
    counters: dict[CounterType, Counter] = field(default_factory=empty_counters)

    @property
    def qualified_name(self) -> str:
        if self.package_name:
            return f"{self.package_name}/{self.name}"
        return self.name


@dataclass(frozen=True, slots=True)
class PackageCoverage:
    """Package-level JaCoCo coverage."""

    name: str
    classes: tuple[ClassCoverage, ...] = ()
    sourcefiles: tuple[SourceFileCoverage, ...] = ()
    counters: dict[CounterType, Counter] = field(default_factory=empty_counters)


@dataclass(frozen=True, slots=True)
class SessionInfo:
    """JaCoCo execution session metadata."""

    id: str
    start_time: int
    dump_time: int


@dataclass(frozen=True, slots=True)
class ExecClassData:
    """Execution probe data for a single instrumented class in a .exec file."""

    class_id: int
    class_name: str
    probes: tuple[bool, ...]

    @property
    def class_id_hex(self) -> str:
        return f"{self.class_id & 0xFFFFFFFFFFFFFFFF:016x}"

    @property
    def probe_count(self) -> int:
        return len(self.probes)

    @property
    def hit_count(self) -> int:
        return sum(1 for p in self.probes if p)


@dataclass(frozen=True, slots=True)
class ExecData:
    """Parsed JaCoCo binary .exec execution data."""

    format_version: int
    sessions: tuple[SessionInfo, ...]
    classes: tuple[ExecClassData, ...]

    @property
    def total_classes(self) -> int:
        return len(self.classes)

    @property
    def total_probes(self) -> int:
        return sum(c.probe_count for c in self.classes)

    @property
    def hit_probes(self) -> int:
        return sum(c.hit_count for c in self.classes)

    def get_by_id(self, class_id: int) -> ExecClassData | None:
        for item in self.classes:
            if item.class_id == class_id:
                return item
        return None

    def get_by_name(self, class_name: str) -> list[ExecClassData]:
        return [item for item in self.classes if item.class_name == class_name]


@dataclass(frozen=True, slots=True)
class CheckRule:
    """JaCoCo coverage limit/ratio check rule."""

    element: ElementLevel = "BUNDLE"
    counter: CounterType = "INSTRUCTION"
    value: ValueType = "COVEREDRATIO"
    minimum: float | None = None
    maximum: float | None = None
    includes: tuple[str, ...] = ()
    excludes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CheckViolation:
    """Single violation reported by check_rules()."""

    rule: CheckRule
    element_name: str
    actual: float
    message: str


@dataclass(frozen=True, slots=True)
class CheckResult:
    """Aggregate result of evaluating JaCoCo check rules."""

    passed: bool
    violations: tuple[CheckViolation, ...]
    checked_elements: int


@dataclass(frozen=True, slots=True)
class TestHarnessSignals:
    """Detected JVM black-box, SPI, and integration harness signals."""

    spi_registrations: tuple[str, ...] = ()
    spi_files_count: int = 0
    spring_boot_tests: int = 0
    quarkus_tests: int = 0
    integration_tag_tests: int = 0
    failsafe_it_tests: int = 0
    arquillian_tests: int = 0
    testcontainers_tests: int = 0
    ducktape_tests: int = 0
    playwright_tests: int = 0
    oss_fuzz_targets: int = 0


@dataclass(frozen=True, slots=True)
class FileAnalysisRecord:
    """Per-file record combining runtime coverage (if measured) and static JVM reachability."""

    rel_path: str
    language: str
    module: str
    package_name: str
    role: FileRole
    status: CoverageStatus
    counters: dict[CounterType, Counter] = field(default_factory=empty_counters)
    lines_total: int | None = None
    lines_covered: int | None = None
    coverage_pct: float | None = None
    reachability: ReachabilityLevel | None = None
    linked_tests: tuple[str, ...] = ()
    link_reasons: tuple[str, ...] = ()
    classification_reason: str = ""


@dataclass(frozen=True, slots=True)
class CoverageReport:
    """Normalized JaCoCo / Scoverage / JVM repository coverage report."""

    name: str
    mode: ReportMode = "runtime"
    source_format: str = "jacoco_xml"
    sessions: tuple[SessionInfo, ...] = ()
    packages: tuple[PackageCoverage, ...] = ()
    counters: dict[CounterType, Counter] = field(default_factory=empty_counters)
    artifacts: tuple[str, ...] = ()
    files: tuple[FileAnalysisRecord, ...] = ()
    test_files: tuple[str, ...] = ()
    test_helper_files: tuple[str, ...] = ()
    excluded_non_prod_files: tuple[str, ...] = ()
    harness_signals: TestHarnessSignals | None = None
    warnings: tuple[str, ...] = ()

    def counter(self, counter_type: CounterType) -> Counter:
        return self.counters.get(counter_type, Counter(type=counter_type))

    @property
    def instruction_counter(self) -> Counter:
        return self.counter("INSTRUCTION")

    @property
    def branch_counter(self) -> Counter:
        return self.counter("BRANCH")

    @property
    def line_counter(self) -> Counter:
        return self.counter("LINE")

    @property
    def complexity_counter(self) -> Counter:
        return self.counter("COMPLEXITY")

    @property
    def method_counter(self) -> Counter:
        return self.counter("METHOD")

    @property
    def class_counter(self) -> Counter:
        return self.counter("CLASS")

    @property
    def line_coverage_pct(self) -> float | None:
        if self.mode == "static_reachability":
            return None
        return self.line_counter.covered_pct

    @property
    def instruction_coverage_pct(self) -> float | None:
        if self.mode == "static_reachability":
            return None
        return self.instruction_counter.covered_pct

    @property
    def branch_coverage_pct(self) -> float | None:
        if self.mode == "static_reachability":
            return None
        return self.branch_counter.covered_pct
