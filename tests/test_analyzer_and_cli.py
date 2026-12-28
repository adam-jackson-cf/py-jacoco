"""Hermetic tests for multi-module JVM analyzer, empirical path roles, reachability, and CLI."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import py_jacoco
from py_jacoco.cli import main as cli_main

FIXTURES = Path(__file__).parent / "fixtures"


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_empirical_path_roles_and_multi_module_reachability(tmp_path: Path) -> None:
    # Root multi-module Maven pom.xml
    _write(
        tmp_path / "pom.xml",
        """<project><artifactId>demo-parent</artifactId>
        <modules><module>core</module><module>scala-mod</module><module>test-framework</module></modules>
        </project>""",
    )
    _write(tmp_path / "core/pom.xml", "<project><artifactId>core</artifactId></project>")
    _write(tmp_path / "scala-mod/pom.xml", "<project><artifactId>scala-mod</artifactId></project>")
    _write(tmp_path / "test-framework/pom.xml", "<project><artifactId>test-framework</artifactId></project>")

    # 1. Production file in `samples/` and `evaluation/` and `integration/` INSIDE src/main/java MUST stay prod!
    _write(
        tmp_path / "core/src/main/java/org/example/samples/integration/evaluation/Engine.java",
        """package org.example.samples.integration.evaluation;
        import org.example.helper.InternalHelper;
        public class Engine {
            public static class Config {}
            public static int RUN = 1;
            InternalHelper h;
        }
        """,
    )
    # 2. Transitive internal helper imported by Engine.java (not imported directly by tests)
    _write(
        tmp_path / "core/src/main/java/org/example/helper/InternalHelper.java",
        "package org.example.helper; public class InternalHelper {}\n",
    )
    # 3. MR-JAR Java 11 source file (`src/main/java11/`)
    _write(
        tmp_path / "core/src/main/java11/org/example/mr/FastPath.java",
        "package org.example.mr; public class FastPath {}\n",
    )
    # 4. SPI-registered provider (no direct unit test import)
    _write(
        tmp_path / "core/src/main/java/org/example/spi/CustomProvider.java",
        "package org.example.spi; public class CustomProvider {}\n",
    )
    _write(
        tmp_path / "core/src/main/resources/META-INF/services/org.example.spi.Provider",
        "# SPI registration\norg.example.spi.CustomProvider\n",
    )
    # 5. Scala production file in multi-module repo
    _write(
        tmp_path / "scala-mod/src/main/scala/org/example/scala/Broker.scala",
        "package org.example.scala\nclass Broker\n",
    )
    # 6. Excluded non-prod files: testFixtures, test-framework, benchmark
    _write(
        tmp_path / "core/src/testFixtures/java/org/example/fixtures/FakeClock.java",
        "package org.example.fixtures; public class FakeClock {}\n",
    )
    _write(
        tmp_path / "test-framework/src/main/java/org/example/tf/Harness.java",
        "package org.example.tf; public class Harness {}\n",
    )
    # 7. Non-executable descriptor
    _write(
        tmp_path / "core/src/main/java/org/example/package-info.java",
        "package org.example;\n",
    )

    # 8. Executable tests covering static import, inner class import, wildcard import, and Scala grouped import
    _write(
        tmp_path / "core/src/test/java/org/example/EngineTest.java",
        """package org.example;
        import static org.example.samples.integration.evaluation.Engine.RUN;
        import org.example.samples.integration.evaluation.Engine.Config;
        import org.example.mr.*;
        import org.junit.jupiter.api.Test;
        class EngineTest { @Test void runs() { FastPath fp = new FastPath(); } }
        """,
    )
    _write(
        tmp_path / "scala-mod/src/test/scala/org/example/scala/BrokerSpec.scala",
        """package org.example.scala
        import org.example.scala.{Broker => B}
        class BrokerSpec extends AnyFunSuite { test("works") {} }
        """,
    )
    # 9. Non-executable POJO helper in src/test/java -> MUST be classified as test_helper!
    _write(
        tmp_path / "core/src/test/java/org/example/SamplePojo.java",
        "package org.example; public class SamplePojo { public String name; }\n",
    )

    graph = py_jacoco.discover_build_graph(tmp_path)
    assert "maven" in graph.build_systems
    assert len(graph.modules) == 4

    report = py_jacoco.analyze_repository(tmp_path)
    # Strict epistemic separation: no runtime artifacts => static_reachability, coverage_pct=None
    assert report.mode == "static_reachability"
    assert report.line_coverage_pct is None

    by_path = {f.rel_path: f for f in report.files}
    prod = [f for f in report.files if f.role == "production"]
    assert len(prod) == 5

    # samples/integration/evaluation inside src/main/java stayed production & direct_import
    eng = by_path["core/src/main/java/org/example/samples/integration/evaluation/Engine.java"]
    assert eng.role == "production"
    assert eng.status == "unmeasured"
    assert eng.coverage_pct is None
    assert eng.reachability == "direct_import"
    assert "core/src/test/java/org/example/EngineTest.java" in eng.linked_tests

    # Transitive reachability reached InternalHelper
    helper = by_path["core/src/main/java/org/example/helper/InternalHelper.java"]
    assert helper.reachability == "transitive_import"

    # MR-JAR java11 file reached via wildcard import
    mr = by_path["core/src/main/java11/org/example/mr/FastPath.java"]
    assert mr.reachability == "wildcard_import"

    # SPI provider reached via META-INF/services
    spi = by_path["core/src/main/java/org/example/spi/CustomProvider.java"]
    assert spi.reachability == "spi_harness"

    # Scala file reached via Scala grouped import
    scala_f = by_path["scala-mod/src/main/scala/org/example/scala/Broker.scala"]
    assert scala_f.language == "scala"
    assert scala_f.reachability == "direct_import"

    # Test helper POJO separated from executable tests
    assert "core/src/test/java/org/example/SamplePojo.java" in report.test_helper_files
    assert "core/src/test/java/org/example/SamplePojo.java" not in report.test_files
    assert len(report.test_files) == 2

    # testFixtures & test-framework excluded from production
    assert "core/src/testFixtures/java/org/example/fixtures/FakeClock.java" in report.excluded_non_prod_files
    assert "test-framework/src/main/java/org/example/tf/Harness.java" in report.excluded_non_prod_files


def test_partial_runtime_artifact_produces_hybrid_mode_without_fabricating_zero(tmp_path: Path) -> None:
    _write(
        tmp_path / "src/main/java/com/demo/Measured.java",
        "package com.demo; public class Measured {}\n",
    )
    _write(
        tmp_path / "src/main/java/com/demo/Unmeasured.java",
        "package com.demo; public class Unmeasured {}\n",
    )
    _write(
        tmp_path / "target/site/jacoco/jacoco.xml",
        """<?xml version="1.0" encoding="UTF-8"?>
        <!DOCTYPE report PUBLIC "-//JACOCO//DTD Report 1.1//EN" "report.dtd">
        <report name="partial">
          <package name="com/demo">
            <class name="com/demo/Measured" sourcefilename="Measured.java">
              <counter type="LINE" missed="1" covered="9"/>
              <counter type="INSTRUCTION" missed="2" covered="18"/>
              <counter type="CLASS" missed="0" covered="1"/>
            </class>
            <sourcefile name="Measured.java">
              <counter type="LINE" missed="1" covered="9"/>
              <counter type="INSTRUCTION" missed="2" covered="18"/>
            </sourcefile>
            <counter type="LINE" missed="1" covered="9"/>
            <counter type="INSTRUCTION" missed="2" covered="18"/>
            <counter type="CLASS" missed="0" covered="1"/>
          </package>
          <counter type="LINE" missed="1" covered="9"/>
          <counter type="INSTRUCTION" missed="2" covered="18"/>
          <counter type="CLASS" missed="0" covered="1"/>
        </report>
        """,
    )
    report = py_jacoco.analyze_repository(tmp_path)
    assert report.mode == "hybrid"
    by_path = {f.rel_path: f for f in report.files}
    assert by_path["src/main/java/com/demo/Measured.java"].status == "measured"
    assert by_path["src/main/java/com/demo/Measured.java"].coverage_pct == pytest.approx(90.0)
    # Unmeasured file MUST NOT be fabricated as 0.0%
    assert by_path["src/main/java/com/demo/Unmeasured.java"].status == "unmeasured"
    assert by_path["src/main/java/com/demo/Unmeasured.java"].coverage_pct is None

    payload = py_jacoco.to_enaible_json(report)
    assert payload["mode"] == "hybrid"
    assert payload["summary"]["measured_files"] == 1
    assert payload["summary"]["unmeasured_files"] == 1


def test_cli_subcommands(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    xml_path = FIXTURES / "semver4j" / "jacoco.xml"
    exec_path = FIXTURES / "semver4j" / "jacoco.exec"

    # report --enaible-json
    assert cli_main(["report", str(xml_path), "--enaible-json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["tool"] == "py-jacoco"
    assert out["summary"]["counters"]["line"]["covered"] == 674

    # report --format csv
    assert cli_main(["report", str(xml_path), "--format", "csv"]) == 0
    csv_out = capsys.readouterr().out
    assert csv_out.startswith("GROUP,PACKAGE,CLASS,")

    # exec-info --json
    assert cli_main(["exec-info", str(exec_path), "--json"]) == 0
    exec_out = json.loads(capsys.readouterr().out)
    assert exec_out["format_version"] == "0x1007"
    assert exec_out["total_classes"] > 100

    # check pass & fail
    assert cli_main(["check", str(xml_path), "--rule", "BUNDLE:LINE:COVEREDRATIO:min=0.95"]) == 0
    capsys.readouterr()
    assert cli_main(["check", str(xml_path), "--rule", "BUNDLE:LINE:COVEREDRATIO:min=0.999", "--json"]) == 1
    check_out = json.loads(capsys.readouterr().out)
    assert check_out["passed"] is False
    assert len(check_out["violations"]) == 1

    # merge reports -> json & merge .exec -> .exec
    merged_json = tmp_path / "merged.json"
    assert cli_main(["merge", str(xml_path), str(FIXTURES / "scoverage" / "scoverage.xml"), "-o", str(merged_json)]) == 0
    capsys.readouterr()
    merged_payload = json.loads(merged_json.read_text(encoding="utf-8"))
    assert merged_payload["summary"]["counters"]["line"]["covered"] == 680

    merged_exec = tmp_path / "merged.exec"
    assert cli_main(["merge", str(exec_path), str(exec_path), "--format", "exec", "-o", str(merged_exec)]) == 0
    capsys.readouterr()
    assert merged_exec.is_file()

    # analyze on temp project
    _write(tmp_path / "proj/src/main/java/com/a/App.java", "package com.a; public class App {}\n")
    assert cli_main(["analyze", str(tmp_path / "proj"), "--enaible-json"]) == 0
    an_out = json.loads(capsys.readouterr().out)
    assert an_out["mode"] == "static_reachability"
    assert an_out["summary"]["production_files"] == 1


def test_discover_coverage_artifacts_skips_symlinks(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    outside = tmp_path / "outside"
    real_xml = _write(
        repo / "target/site/jacoco/jacoco.xml",
        '<report name="real"><counter type="LINE" missed="0" covered="1"/></report>',
    )
    outside_xml = _write(
        outside / "secret/jacoco.xml",
        '<report name="outside"><counter type="LINE" missed="0" covered="99"/></report>',
    )
    sym_file = repo / "mod-a/target/site/jacoco/jacoco.xml"
    sym_file.parent.mkdir(parents=True, exist_ok=True)
    sym_file.symlink_to(outside_xml)

    sym_dir = repo / "mod-b"
    sym_dir.symlink_to(outside)

    discovered = py_jacoco.discover_coverage_artifacts(repo)
    assert discovered == [real_xml.resolve()]


def test_discover_build_graph_enforces_containment_and_rejects_symlinks(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    _write(outside / "pom.xml", "<project><artifactId>escaped-maven</artifactId></project>")
    _write(outside / "src/main/java/Escape.java", "public class Escape {}\n")
    _write(outside / "settings.gradle", "include ':evil'\n")

    # 1. Symlinked root pom.xml & symlinked settings.gradle are ignored completely
    sym_repo = tmp_path / "sym-repo"
    sym_repo.mkdir()
    (sym_repo / "pom.xml").symlink_to(outside / "pom.xml")
    (sym_repo / "settings.gradle").symlink_to(outside / "settings.gradle")
    sym_graph = py_jacoco.discover_build_graph(sym_repo)
    assert sym_graph.build_systems == ()
    assert sym_graph.modules == ()

    # 2. Maven <module> traversal (../outside and /abs/path) + symlinked source dir rejected
    mvn_repo = tmp_path / "mvn-repo"
    _write(
        mvn_repo / "pom.xml",
        f"""<project>
          <artifactId>root-mod</artifactId>
          <modules>
            <module>../outside</module>
            <module>{outside.as_posix()}</module>
            <module>good-mod</module>
            <module>sym-mod</module>
          </modules>
          <build>
            <sourceDirectory>../outside/src/main/java</sourceDirectory>
            <testSourceDirectory>{(outside / "src/main/java").as_posix()}</testSourceDirectory>
          </build>
        </project>""",
    )
    _write(mvn_repo / "good-mod/pom.xml", "<project><artifactId>good-mod</artifactId></project>")
    (mvn_repo / "good-mod/src/main/java").mkdir(parents=True)
    (mvn_repo / "good-mod/src/main/kotlin").symlink_to(outside / "src/main/java")
    (mvn_repo / "sym-mod").symlink_to(outside)

    mvn_graph = py_jacoco.discover_build_graph(mvn_repo)
    assert mvn_graph.build_systems == ("maven",)
    mod_names = [m.name for m in mvn_graph.modules]
    assert mod_names == ["root-mod", "good-mod"]
    good_mod = next(m for m in mvn_graph.modules if m.name == "good-mod")
    assert good_mod.main_source_roots == ("good-mod/src/main/java",)
    root_mod = next(m for m in mvn_graph.modules if m.name == "root-mod")
    assert root_mod.main_source_roots == ()
    assert root_mod.test_source_roots == ()

    # 3. Gradle projectDir traversal (../outside, /abs/path, and symlinked subdir) rejected
    grd_repo = tmp_path / "grd-repo"
    _write(
        grd_repo / "settings.gradle",
        f"""
        include ':good', ':rel_escape', ':abs_escape', ':sym_escape'
        project(':rel_escape').projectDir = new File(rootDir, '../outside')
        project(':abs_escape').projectDir = new File('{outside.as_posix()}')
        project(':sym_escape').projectDir = new File(rootDir, 'sym-sub')
        """,
    )
    (grd_repo / "good/src/main/java").mkdir(parents=True)
    (grd_repo / "sym-sub").symlink_to(outside)

    grd_graph = py_jacoco.discover_build_graph(grd_repo)
    assert grd_graph.build_systems == ("gradle",)
    assert [m.name for m in grd_graph.modules] == ["grd-repo", "good"]
    assert grd_graph.modules[1].main_source_roots == ("good/src/main/java",)


def test_large_source_file_not_silently_truncated_and_cap_emits_warnings(tmp_path: Path) -> None:
    padding = "// " + ("x" * 100 + "\n") * 1500  # >150 KiB (well past old 128 KiB cap)
    _write(
        tmp_path / "src/main/java/com/acme/HugeProd.java",
        f"package com.acme;\n{padding}public class HugeProd {{ public static class LateNested {{}} }}\n",
    )
    _write(
        tmp_path / "src/test/java/com/acme/HugeTest.java",
        f"package com.acme;\n{padding}import org.junit.jupiter.api.Test;\n"
        "class HugeTest { @Test void checksLate() { HugeProd.LateNested n = new HugeProd.LateNested(); } }\n",
    )

    # Default (max_source_read_bytes=None): reads full file cleanly with zero truncation warnings
    full_rep = py_jacoco.analyze_repository(tmp_path)
    assert not any("truncated" in w.lower() for w in full_rep.warnings)
    assert full_rep.test_files == ("src/test/java/com/acme/HugeTest.java",)
    prod = [f for f in full_rep.files if f.role == "production"]
    assert len(prod) == 1
    assert prod[0].reachability == "same_package"

    # Explicit read cap: surfaces explicit truncation warnings rather than silently degrading
    capped_rep = py_jacoco.analyze_repository(tmp_path, max_source_read_bytes=4096)
    trunc_warnings = [w for w in capped_rep.warnings if "truncated at 4096 bytes" in w]
    assert len(trunc_warnings) == 2
    assert any("HugeProd.java" in w for w in trunc_warnings)
    assert any("HugeTest.java" in w for w in trunc_warnings)

    with pytest.raises(ValueError, match="max_source_read_bytes"):
        py_jacoco.analyze_repository(tmp_path, max_source_read_bytes=0)


def test_content_identified_tests_outside_src_test(tmp_path: Path) -> None:
    _write(
        tmp_path / "src/main/java/com/acme/Calc.java",
        "package com.acme; public class Calc { public int add(int a, int b) { return a + b; } }\n",
    )
    _write(
        tmp_path / "qa/checks/VerifyCalc.java",
        "package qa.checks;\nimport com.acme.Calc;\nimport org.junit.jupiter.api.Test;\n"
        "public class VerifyCalc { @Test void ok() { new Calc().add(1, 2); } }\n",
    )
    _write(
        tmp_path / "qa/checks/VerifyKotlin.kt",
        "package qa.checks\nimport com.acme.Calc\n"
        "class VerifyKotlin : FunSpec({ test(\"ok\") { Calc() } })\n",
    )
    _write(
        tmp_path / "qa/checks/VerifyScala.scala",
        "package qa.checks\nimport com.acme.Calc\n"
        "class VerifyScala extends AnyFunSuite { val c = new Calc() }\n",
    )
    _write(
        tmp_path / "qa/checks/VerifyTestNG.java",
        "package qa.checks;\nimport com.acme.Calc;\n"
        "public class VerifyTestNG { @org.testng.annotations.Test void run() { new Calc(); } }\n",
    )
    # Commented/string-only @Test outside src/test must NOT be promoted to test
    _write(
        tmp_path / "qa/checks/CalcHelper.java",
        'package qa.checks;\n// @Test\npublic class CalcHelper { String s = "@Test"; }\n',
    )

    rep = py_jacoco.analyze_repository(tmp_path)
    assert set(rep.test_files) == {
        "qa/checks/VerifyCalc.java",
        "qa/checks/VerifyKotlin.kt",
        "qa/checks/VerifyScala.scala",
        "qa/checks/VerifyTestNG.java",
    }
    prod_paths = {f.rel_path for f in rep.files if f.role == "production"}
    assert "src/main/java/com/acme/Calc.java" in prod_paths
    assert "qa/checks/CalcHelper.java" in prod_paths
    assert "qa/checks/VerifyCalc.java" not in prod_paths
    calc = next(f for f in rep.files if f.rel_path == "src/main/java/com/acme/Calc.java")
    assert calc.reachability == "direct_import"
    assert len(calc.linked_tests) == 4
