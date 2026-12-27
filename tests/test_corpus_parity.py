"""7-repo real JVM corpus structural parity tests verifying all empirical HANDOFF invariants."""

from __future__ import annotations

from pathlib import Path

import pytest

import py_jacoco

CORPUS_ROOT = Path("/Users/adamjackson/Projects/work/enaible-analyzers/.repo-test-suite")
PUBLIC_JAVA = CORPUS_ROOT / "public-corpus" / "java"
LARGE_JAVA = CORPUS_ROOT / "large-corpus" / "java"


def _require_repo(path: Path) -> Path:
    if not path.is_dir():
        pytest.skip(f"Local corpus repo not available: {path}")
    return path


@pytest.mark.corpus
def test_corpus_semver4j() -> None:
    repo = _require_repo(PUBLIC_JAVA / "semver4j")
    rep = py_jacoco.analyze_repository(repo)
    prod = [f for f in rep.files if f.role == "production"]
    assert len(prod) >= 20
    assert len(rep.test_files) >= 17
    assert all(f.reachability != "unreached" for f in prod)
    assert rep.mode == "static_reachability"
    assert rep.line_coverage_pct is None


@pytest.mark.corpus
def test_corpus_spring_petclinic_never_wipes_samples_package() -> None:
    repo = _require_repo(PUBLIC_JAVA / "spring-petclinic")
    rep = py_jacoco.analyze_repository(repo)
    prod = [f for f in rep.files if f.role == "production"]
    non_exec = [f for f in rep.files if f.role == "non_executable"]
    # All 30 src/main/java files preserved (25 executable prod + 5 package-info.java), never 0!
    assert len(prod) == 25
    assert len(prod) + len(non_exec) == 30
    assert len(rep.test_files) >= 15
    assert rep.harness_signals is not None
    assert rep.harness_signals.spring_boot_tests > 0


@pytest.mark.corpus
def test_corpus_gson_multi_module_imports() -> None:
    repo = _require_repo(PUBLIC_JAVA / "gson")
    rep = py_jacoco.analyze_repository(repo)
    prod = [f for f in rep.files if f.role == "production"]
    total_edges = sum(len(f.linked_tests) for f in prod)
    # Multi-module gson/src/main/java resolves hundreds/thousands of edges (old code got 0!)
    assert len(prod) >= 100
    assert total_edges >= 600


@pytest.mark.corpus
def test_corpus_jsoup_mr_jar_and_wildcards() -> None:
    repo = _require_repo(PUBLIC_JAVA / "jsoup")
    rep = py_jacoco.analyze_repository(repo)
    prod = [f for f in rep.files if f.role == "production"]
    mr_jar_files = [f for f in prod if "/java11/" in f.rel_path]
    wildcard_linked = [f for f in prod if "wildcard_import" in f.link_reasons]
    assert len(mr_jar_files) >= 1
    assert len(wildcard_linked) >= 20
    assert len(rep.test_helper_files) >= 20


@pytest.mark.corpus
def test_corpus_mybatis_separates_test_pojo_helpers() -> None:
    repo = _require_repo(PUBLIC_JAVA / "mybatis-3")
    rep = py_jacoco.analyze_repository(repo)
    prod = [f for f in rep.files if f.role == "production"]
    # MyBatis has ~648 POJO/mapper helper files in src/test/java without @Test methods
    assert len(prod) >= 300
    assert len(rep.test_helper_files) >= 550
    assert len(rep.test_files) >= 300


@pytest.mark.corpus
def test_corpus_kafka_scala_and_test_fixtures_excluded() -> None:
    repo = _require_repo(LARGE_JAVA / "kafka")
    rep = py_jacoco.analyze_repository(repo)
    prod = [f for f in rep.files if f.role == "production"]
    scala_prod = [f for f in prod if f.language == "scala"]
    test_fixtures_excl = [p for p in rep.excluded_non_prod_files if "/src/testFixtures/" in p]
    total_edges = sum(len(f.linked_tests) for f in prod)

    assert len(scala_prod) >= 50
    assert len(test_fixtures_excl) >= 170
    assert not any("/src/testFixtures/" in f.rel_path for f in prod)
    assert total_edges >= 20_000
    assert rep.harness_signals is not None
    assert rep.harness_signals.ducktape_tests >= 50


@pytest.mark.corpus
def test_corpus_keycloak_keeps_integration_eval_prod_and_excludes_test_framework() -> None:
    repo = _require_repo(LARGE_JAVA / "keycloak")
    rep = py_jacoco.analyze_repository(repo)
    prod = [f for f in rep.files if f.role == "production"]
    total_edges = sum(len(f.linked_tests) for f in prod)

    eval_or_integ_prod = [
        f
        for f in prod
        if "/src/main/java/" in f.rel_path
        and (
            "/evaluation/" in f.rel_path
            or "/integration/" in f.rel_path
            or f.rel_path.startswith("integration/")
        )
    ]
    tf_or_ts_excl = [
        p
        for p in rep.excluded_non_prod_files
        if p.startswith(("test-framework/", "testsuite/"))
    ]

    assert len(eval_or_integ_prod) >= 240
    assert len(tf_or_ts_excl) >= 500
    assert not any(f.rel_path.startswith(("test-framework/", "testsuite/")) for f in prod)
    assert total_edges >= 20_000
    assert rep.harness_signals is not None
    assert len(rep.harness_signals.spi_registrations) >= 500
    assert rep.harness_signals.playwright_tests >= 50
