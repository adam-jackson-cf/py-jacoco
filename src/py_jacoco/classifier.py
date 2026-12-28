"""Empirical JVM path-role, test-helper, and test-harness classification."""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath

from py_jacoco.jvm_strip import strip_jvm_comments_and_strings
from py_jacoco.models import FileRole, TestHarnessSignals

JVM_SOURCE_EXTENSIONS: frozenset[str] = frozenset({".java", ".kt", ".kts", ".scala", ".sc", ".groovy"})

# Anchor on ANY src/<scope>/{java,kotlin,scala,groovy,java\d+}/ segment across multi-module repos
_SRC_MAIN_RE = re.compile(
    r"^(?:(?P<module>.+?)/)?src/main/(?P<langdir>java\d*|kotlin|scala|groovy)/(?P<subpath>.+)$"
)
_SRC_TEST_RE = re.compile(
    r"^(?:(?P<module>.+?)/)?src/(?P<scope>test|it|integrationTest|functionalTest|androidTest)/(?P<langdir>java\d*|kotlin|scala|groovy)/(?P<subpath>.+)$"
)
_SRC_TEST_FIXTURES_RE = re.compile(
    r"^(?:(?P<module>.+?)/)?src/testFixtures/(?:(?P<langdir>java\d*|kotlin|scala|groovy)/)?(?P<subpath>.+)$"
)
_SRC_JMH_RE = re.compile(
    r"^(?:(?P<module>.+?)/)?src/(?:jmh|benchmark|benchmarks|perf)/(?P<langdir>java\d*|kotlin|scala|groovy)/(?P<subpath>.+)$"
)

# Module-level (BEFORE src/main/) test-framework / benchmark / docs directory names.
# IMPORTANT: These are NEVER checked on package segments INSIDE src/main/{java,kotlin,scala}/!
_MODULE_TEST_FRAMEWORK_SEGMENTS: frozenset[str] = frozenset({
    "test-framework",
    "testsuite",
    "test-suite",
    "test-support",
    "test-utils",
    "test-util",
    "test-common",
    "test-harness",
    "test-kit",
    "testkit",
    "integration-tests",
    "integration-test",
    "e2e-tests",
    "e2e",
    "functional-tests",
    "system-tests",
    "acceptance-tests",
    "test-graal-native-image",
})
_MODULE_BENCHMARK_SEGMENTS: frozenset[str] = frozenset({
    "jmh-benchmarks",
    "benchmarks",
    "benchmark",
    "microbenchmarks",
    "perf",
    "metrics",
})
_MODULE_DOCS_SEGMENTS: frozenset[str] = frozenset({
    "docs",
    "doc",
    "examples",
    "example",
    "sample",
    "samples",
    "demo",
    "demos",
    "tutorials",
})
_GENERATED_SEGMENTS: frozenset[str] = frozenset({
    "generated",
    "generated-sources",
    "generated-test-sources",
})

# Executable test markers inside src/test/ files (separates real tests from POJO/mapper test helpers)
_STRONG_TEST_MARKER_RE = re.compile(
    r"""
      @(?:org\.junit\.(?:jupiter\.api\.)?)?(?:Test|ParameterizedTest|RepeatedTest|TestFactory|TestTemplate|Theory|Property)\b
    | @(?:org\.testng\.annotations\.)?Test\b
    | @(?:SpringBootTest|WebMvcTest|DataJpaTest|JdbcTest|JsonTest|RestClientTest|QuarkusTest|QuarkusIntegrationTest|MicronautTest)\b
    | @(?:RunWith|ExtendWith|Suite|SelectClasses|SelectPackages|ArquillianResource|Deployment)\b
    | \bextends\s+(?:[A-Za-z0-9_$.]*TestCase|Specification|AnyFunSuite|FunSuite|AnyFlatSpec|FlatSpec|AnyWordSpec|WordSpec|AnyFreeSpec|FreeSpec|AnyFeatureSpec|AnyPropSpec|AnyFunSpec|FunSpec|StringSpec|BehaviorSpec|DescribeSpec|ShouldSpec|Abstract[A-Za-z0-9_]*Test|Base[A-Za-z0-9_]*Test)\b
    | :\s*(?:FunSpec|StringSpec|BehaviorSpec|DescribeSpec|ShouldSpec|WordSpec|FreeSpec|FeatureSpec|ExpectSpec|AnnotationSpec)\s*\(
    | \bfuzzerTestOneInput\s*\(
    """,
    re.VERBOSE,
)

_EXECUTABLE_TEST_RE = re.compile(
    r"""
      @(?:org\.junit\.(?:jupiter\.api\.)?)?(?:Test|ParameterizedTest|RepeatedTest|TestFactory|TestTemplate|Theory|Property)\b
    | @(?:org\.testng\.annotations\.)?Test\b
    | @(?:SpringBootTest|WebMvcTest|DataJpaTest|JdbcTest|JsonTest|RestClientTest|QuarkusTest|QuarkusIntegrationTest|MicronautTest)\b
    | @(?:RunWith|ExtendWith|Suite|SelectClasses|SelectPackages|ArquillianResource|Deployment)\b
    | \bextends\s+(?:[A-Za-z0-9_$.]*TestCase|Specification|AnyFunSuite|FunSuite|AnyFlatSpec|FlatSpec|AnyWordSpec|WordSpec|AnyFreeSpec|FreeSpec|AnyFeatureSpec|AnyPropSpec|AnyFunSpec|FunSpec|StringSpec|BehaviorSpec|DescribeSpec|ShouldSpec|Abstract[A-Za-z0-9_]*Test|Base[A-Za-z0-9_]*Test)\b
    | :\s*(?:FunSpec|StringSpec|BehaviorSpec|DescribeSpec|ShouldSpec|WordSpec|FreeSpec|FeatureSpec|ExpectSpec|AnnotationSpec)\s*\(
    | \bvoid\s+test[A-Z0-9_][A-Za-z0-9_]*\s*\(
    | \b(?:test|it|should|scenario|feature)\s*\(\s*"
    | \bdef\s+["'][^"']+["']\s*\(
    | \bfun\s+(?:`[^`]+`|test[A-Z0-9_][A-Za-z0-9_]*)\s*\(
    | \bfuzzerTestOneInput\s*\(
    """,
    re.VERBOSE,
)

# Harness detection patterns
_SPRING_BOOT_TEST_RE = re.compile(r"@(?:SpringBootTest|WebMvcTest|DataJpaTest|JdbcTest)\b")
_QUARKUS_TEST_RE = re.compile(r"@(?:QuarkusTest|QuarkusIntegrationTest)\b")
_INTEGRATION_TAG_RE = re.compile(r'@Tag\s*\(\s*"(?:integration|it|e2e|slow)"\s*\)', re.IGNORECASE)
_ARQUILLIAN_RE = re.compile(r"(?:org\.jboss\.arquillian|@Deployment\b|@RunWith\s*\(\s*Arquillian\.class\s*\))")
_TESTCONTAINERS_RE = re.compile(r"(?:org\.testcontainers|@Testcontainers\b|@Container\b)")
_OSS_FUZZ_RE = re.compile(r"\bfuzzerTestOneInput\s*\(|com\.code_intelligence\.jazzer")

_GENERATED_HEADER_RE = re.compile(
    r"@(?:javax\.annotation\.processing\.|javax\.annotation\.|jakarta\.annotation\.)?Generated\b"
    r"|//\s*(?:Generated by|AUTO-GENERATED|DO NOT EDIT|Code generated\b)",
    re.IGNORECASE,
)


def language_for_path(rel_path: str) -> str:
    suffix = PurePosixPath(rel_path).suffix.lower()
    if suffix == ".java":
        return "java"
    if suffix in {".kt", ".kts"}:
        return "kotlin"
    if suffix in {".scala", ".sc"}:
        return "scala"
    if suffix == ".groovy":
        return "groovy"
    return "jvm"


def extract_module_and_source_subpath(rel_path: str) -> tuple[str, str, str | None]:
    """Return ``(module, scope, package_subpath)`` for a POSIX repo-relative JVM file path.

    ``scope`` is one of ``"main"``, ``"test"``, ``"testFixtures"``, ``"jmh"``, or ``"other"``.
    """
    m = _SRC_MAIN_RE.match(rel_path)
    if m:
        return (m.group("module") or ".", "main", m.group("subpath"))

    m = _SRC_TEST_RE.match(rel_path)
    if m:
        return (m.group("module") or ".", "test", m.group("subpath"))

    m = _SRC_TEST_FIXTURES_RE.match(rel_path)
    if m:
        return (m.group("module") or ".", "testFixtures", m.group("subpath"))

    m = _SRC_JMH_RE.match(rel_path)
    if m:
        return (m.group("module") or ".", "jmh", m.group("subpath"))

    return (".", "other", None)


def package_from_subpath(subpath: str | None) -> str:
    """Derive internal slash-separated package name from a source root subpath."""
    if not subpath or "/" not in subpath:
        return ""
    return subpath.rsplit("/", 1)[0]


def classify_jvm_file(
    rel_path: str,
    *,
    content_prefix: str = "",
) -> tuple[FileRole, str, str, str]:
    """Classify a JVM source file into ``(role, module, package_name, reason)``.

    Empirical rules folded in from 7 real JVM corpus repos:
    1. NEVER match ``samples``, ``integration``, ``evaluation``, or ``spec`` inside
       ``src/main/{java,kotlin,scala,java\\d+}/`` package paths.
    2. Exclude module-level ``test-framework/**``, ``testsuite/**``, and
       ``src/testFixtures/**`` from the production denominator.
    3. Separate non-executable ``src/test/**`` POJOs/mappers/helpers (no ``@Test``/JUnit/
       TestNG/ScalaTest/Kotest markers) as ``test_helper`` rather than executable ``test``.
    """
    posix = rel_path.replace("\\", "/")
    parts = PurePosixPath(posix).parts
    filename = parts[-1] if parts else ""
    parts_lower = tuple(p.lower() for p in parts)

    module, scope, subpath = extract_module_and_source_subpath(posix)
    pkg = package_from_subpath(subpath)

    # Generated output directories
    if any(seg in _GENERATED_SEGMENTS for seg in parts_lower[:-1]):
        return ("generated", module, pkg, "generated_source_dir")

    # Module-level prefix segments (strictly BEFORE src/<scope>/)
    module_segments = tuple(p.lower() for p in PurePosixPath(module).parts if p not in {"", "."})

    # 1. Explicit testFixtures (e.g. kafka: 181 files in src/testFixtures/java/)
    if scope == "testFixtures":
        return ("test_fixture", module, pkg, "src_test_fixtures")

    # 2. Explicit JMH / benchmark source sets
    if scope == "jmh":
        return ("benchmark", module, pkg, "src_jmh")

    # 3. Module-level test-framework / testsuite (e.g. keycloak: 549+ files under test-framework/ and testsuite/)
    if any(seg in _MODULE_TEST_FRAMEWORK_SEGMENTS for seg in module_segments):
        if scope == "test" and _is_executable_test(filename, content_prefix):
            return ("test", module, pkg, "test_framework_executable_test")
        return ("test_framework", module, pkg, "module_test_framework")

    # 4. Module-level benchmarks (e.g. jmh-benchmarks/, metrics/ in gson)
    if any(seg in _MODULE_BENCHMARK_SEGMENTS for seg in module_segments):
        return ("benchmark", module, pkg, "module_benchmark")

    # 5. Module-level docs / examples / samples (strictly outside src/main/!)
    if any(seg in _MODULE_DOCS_SEGMENTS for seg in module_segments):
        return ("docs", module, pkg, "module_docs_or_examples")

    # 6. Standard src/main/{java,kotlin,scala,java\d+}/ -> PRODUCTION!
    #    Package names containing samples / integration / evaluation / spec stay production!
    if scope == "main":
        if filename in {"package-info.java", "module-info.java"}:
            return ("non_executable", module, pkg, "jvm_descriptor_file")
        if content_prefix and _GENERATED_HEADER_RE.search(content_prefix[:2048]):
            return ("generated", module, pkg, "generated_annotation_or_header")
        return ("production", module, pkg, "src_main_source")

    # 7. Standard src/test/{java,kotlin,scala,java\d+}/ -> test vs test_helper
    if scope == "test":
        if filename in {"package-info.java", "module-info.java"}:
            return ("non_executable", module, pkg, "jvm_descriptor_file")
        if _is_executable_test(filename, content_prefix):
            return ("test", module, pkg, "src_test_executable")
        return ("test_helper", module, pkg, "src_test_helper_no_test_methods")

    # 8. Files outside standard Maven/Gradle src/{main,test} trees
    if any(seg in _MODULE_TEST_FRAMEWORK_SEGMENTS for seg in parts_lower[:-1]):
        return ("test_framework", module, pkg, "path_test_framework")
    if any(seg in _MODULE_BENCHMARK_SEGMENTS for seg in parts_lower[:-1]):
        return ("benchmark", module, pkg, "path_benchmark")
    if any(seg in _MODULE_DOCS_SEGMENTS for seg in parts_lower[:-1]):
        return ("docs", module, pkg, "path_docs_or_examples")
    if any(seg in {"test", "tests", "it", "integrationtest"} for seg in parts_lower[:-1]):
        if _is_executable_test(filename, content_prefix):
            return ("test", module, pkg, "nonstandard_test_executable")
        return ("test_helper", module, pkg, "nonstandard_test_helper")

    if filename in {"package-info.java", "module-info.java"}:
        return ("non_executable", module, pkg, "jvm_descriptor_file")
    if filename.endswith(
        (
            "Test.java",
            "Tests.java",
            "IT.java",
            "Test.kt",
            "Tests.kt",
            "Spec.scala",
            "Suite.scala",
            "Spec.groovy",
            "Test.groovy",
            "Tests.groovy",
            "IT.groovy",
        )
    ):
        if _is_executable_test(filename, content_prefix, rel_path=posix):
            return ("test", module, pkg, "filename_test_executable")
        return ("test_helper", module, pkg, "filename_test_helper")

    # Promote content-identified test files outside src/main/** and src/test/** (e.g. qa/checks/VerifyCalc.java)
    if content_prefix and _has_strong_test_markers(content_prefix, rel_path=posix):
        return ("test", module, pkg, "content_test_annotations")

    return ("production", module, pkg, "top_level_jvm_source")


def _has_strong_test_markers(content: str, *, rel_path: str) -> bool:
    """Return True if comment/string-stripped JVM code contains explicit test framework markers."""
    if not content:
        return False
    stripped = strip_jvm_comments_and_strings(content, rel_path=rel_path)
    return bool(_STRONG_TEST_MARKER_RE.search(stripped))


def _is_executable_test(filename: str, content: str, *, rel_path: str | None = None) -> bool:
    """Return True if a test-tree JVM source file contains executable test markers."""
    if content:
        stripped = strip_jvm_comments_and_strings(content, rel_path=rel_path or filename)
        return bool(_EXECUTABLE_TEST_RE.search(stripped))
    # Fallback only when content was unreadable/empty
    stem = PurePosixPath(filename).stem
    return stem.endswith(("Test", "Tests", "IT", "Spec", "Suite", "Fuzzer")) or stem.startswith("Test")


def collect_harness_signals(
    repo_root: Path,
    *,
    test_file_contents: dict[str, str],
    all_rel_paths: list[str],
) -> TestHarnessSignals:
    """Detect JVM SPI registrations, Spring/Quarkus/Arquillian/Testcontainers/Failsafe/Ducktape/Playwright/OSS-Fuzz signals."""
    spi_implementations: list[str] = []
    seen_spi: set[str] = set()
    spi_files_count = 0
    ducktape_tests = 0
    playwright_tests = 0
    oss_fuzz_targets = 0
    failsafe_it_tests = 0

    for rel in all_rel_paths:
        posix = rel.replace("\\", "/")
        parts = PurePosixPath(posix).parts
        lower = posix.lower()

        # META-INF/services/<service.Interface>
        if "META-INF/services/" in posix and not posix.endswith("/"):
            spi_files_count += 1
            try:
                raw = (repo_root / posix).read_text(encoding="utf-8", errors="replace")
            except OSError:
                raw = ""
            for line in raw.splitlines():
                stripped = line.split("#", 1)[0].strip()
                if stripped and stripped not in seen_spi:
                    seen_spi.add(stripped)
                    spi_implementations.append(stripped)

        # Ducktape system tests (e.g. kafka tests/kafkatest/tests/**/*.py)
        if "kafkatest" in lower and posix.endswith(".py") and Path(posix).name.endswith("_test.py"):
            ducktape_tests += 1

        # Playwright E2E specs (e.g. keycloak js/apps/**/playwright/**/*.spec.ts)
        if posix.endswith((".spec.ts", ".spec.tsx", ".spec.js")) and (
            "playwright" in lower or "e2e" in lower or "cypress" in lower or "js/apps/" in lower
        ):
            playwright_tests += 1

        # OSS-Fuzz targets (e.g. *Fuzzer.java or oss-fuzz/)
        if (
            parts
            and (parts[-1].endswith(("Fuzzer.java", "FuzzTest.java")) or "oss-fuzz" in lower)
            and posix.endswith((".java", ".kt", ".scala"))
        ):
            oss_fuzz_targets += 1

    spring_boot_tests = 0
    quarkus_tests = 0
    integration_tag_tests = 0
    arquillian_tests = 0
    testcontainers_tests = 0

    for rel, text in test_file_contents.items():
        fname = PurePosixPath(rel).name
        if fname.endswith(("IT.java", "IT.kt", "IT.scala", "ITCase.java")):
            failsafe_it_tests += 1
        if _SPRING_BOOT_TEST_RE.search(text):
            spring_boot_tests += 1
        if _QUARKUS_TEST_RE.search(text):
            quarkus_tests += 1
        if _INTEGRATION_TAG_RE.search(text):
            integration_tag_tests += 1
        if _ARQUILLIAN_RE.search(text):
            arquillian_tests += 1
        if _TESTCONTAINERS_RE.search(text):
            testcontainers_tests += 1
        if _OSS_FUZZ_RE.search(text) and not fname.endswith(("Fuzzer.java", "FuzzTest.java")):
            oss_fuzz_targets += 1

    return TestHarnessSignals(
        spi_registrations=tuple(spi_implementations),
        spi_files_count=spi_files_count,
        spring_boot_tests=spring_boot_tests,
        quarkus_tests=quarkus_tests,
        integration_tag_tests=integration_tag_tests,
        failsafe_it_tests=failsafe_it_tests,
        arquillian_tests=arquillian_tests,
        testcontainers_tests=testcontainers_tests,
        ducktape_tests=ducktape_tests,
        playwright_tests=playwright_tests,
        oss_fuzz_targets=oss_fuzz_targets,
    )
