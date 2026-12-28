"""Conceptual tests for the opt-in Maven/Gradle/sbt runtime coverage runner."""

from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

import py_jacoco
from py_jacoco import (
    analyze_repository,
    collect_coverage,
    detect_coverage_command,
)


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _make_executable_script(path: Path, body: str) -> Path:
    _write(path, body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _sample_jacoco_xml(covered: int = 8, missed: int = 2) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE report PUBLIC "-//JACOCO//DTD Report 1.1//EN" "report.dtd">\n'
        '<report name="demo">\n'
        '  <package name="com/demo">\n'
        '    <class name="com/demo/App" sourcefilename="App.java">\n'
        f'      <counter type="LINE" missed="{missed}" covered="{covered}"/>\n'
        f'      <counter type="INSTRUCTION" missed="{missed}" covered="{covered}"/>\n'
        '      <counter type="CLASS" missed="0" covered="1"/>\n'
        '    </class>\n'
        '    <sourcefile name="App.java">\n'
        f'      <counter type="LINE" missed="{missed}" covered="{covered}"/>\n'
        f'      <counter type="INSTRUCTION" missed="{missed}" covered="{covered}"/>\n'
        '    </sourcefile>\n'
        f'    <counter type="LINE" missed="{missed}" covered="{covered}"/>\n'
        f'    <counter type="INSTRUCTION" missed="{missed}" covered="{covered}"/>\n'
        '    <counter type="CLASS" missed="0" covered="1"/>\n'
        '  </package>\n'
        f'  <counter type="LINE" missed="{missed}" covered="{covered}"/>\n'
        f'  <counter type="INSTRUCTION" missed="{missed}" covered="{covered}"/>\n'
        '  <counter type="CLASS" missed="0" covered="1"/>\n'
        '</report>\n'
    )


def test_default_run_tests_is_false_and_never_executes_builds(tmp_path: Path) -> None:
    _write(tmp_path / "pom.xml", "<project><artifactId>demo</artifactId></project>")
    _write(tmp_path / "src/main/java/com/demo/App.java", "package com.demo; public class App {}\n")
    _make_executable_script(tmp_path / "mvnw", "#!/usr/bin/env sh\necho SHOULD_NOT_RUN >&2\nexit 99\n")

    with patch("py_jacoco.runner.subprocess.run") as mock_run:
        report = analyze_repository(tmp_path)
        mock_run.assert_not_called()

    assert report.mode == "static_reachability"
    assert report.line_coverage_pct is None
    assert all(f.coverage_pct is None for f in report.files)


def test_detect_coverage_command_for_maven_gradle_sbt_and_symlinks(tmp_path: Path) -> None:
    # 1. Maven with executable ./mvnw
    mvn_dir = tmp_path / "mvn"
    _write(mvn_dir / "pom.xml", "<project><artifactId>m</artifactId></project>")
    if sys.platform != "win32":
        wrapper = _make_executable_script(mvn_dir / "mvnw", "#!/usr/bin/env sh\nexit 0\n")
        bs, argv, warn = detect_coverage_command(mvn_dir)
        assert bs == "maven"
        assert argv == (str(wrapper.resolve()), "-B", "test", "jacoco:report")
        assert warn is None

    # 2. Symlinked ./mvnw is rejected (falls back to PATH or missing warning)
    outside = _make_executable_script(tmp_path / "outside_mvnw", "#!/usr/bin/env sh\nexit 0\n")
    sym_mvn = tmp_path / "sym-mvn"
    _write(sym_mvn / "pom.xml", "<project><artifactId>s</artifactId></project>")
    (sym_mvn / "mvnw").symlink_to(outside)
    with patch("py_jacoco.runner.shutil.which", return_value=None):
        bs, argv, warn = detect_coverage_command(sym_mvn)
        assert bs == "maven"
        assert argv == ()
        assert warn is not None and "mvnw" in warn

    # 3. Gradle with executable ./gradlew
    grd_dir = tmp_path / "grd"
    _write(grd_dir / "settings.gradle", "rootProject.name = 'g'\n")
    if sys.platform != "win32":
        gwrap = _make_executable_script(grd_dir / "gradlew", "#!/usr/bin/env sh\nexit 0\n")
        bs, argv, warn = detect_coverage_command(grd_dir)
        assert bs == "gradle"
        assert argv == (str(gwrap.resolve()), "test", "jacocoTestReport", "--no-daemon")
        assert warn is None

    # 4. sbt with build.sbt
    sbt_dir = tmp_path / "sbt"
    _write(sbt_dir / "build.sbt", 'name := "demo"\n')
    with patch("py_jacoco.runner.shutil.which", return_value="/usr/local/bin/sbt"):
        bs, argv, warn = detect_coverage_command(sbt_dir)
        assert bs == "sbt"
        assert argv == ("/usr/local/bin/sbt", "--batch", "coverage", "test", "coverageReport")
        assert warn is None

    # 5. Unknown project without Maven/Gradle/sbt
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    bs, argv, warn = detect_coverage_command(empty_dir)
    assert bs is None
    assert argv == ()
    assert warn is not None and "staying unmeasured" in warn


def test_fresh_artifact_skips_running_build_tool(tmp_path: Path) -> None:
    _write(tmp_path / "pom.xml", "<project><artifactId>demo</artifactId></project>")
    src = _write(tmp_path / "src/main/java/com/demo/App.java", "package com.demo; public class App {}\n")
    xml = _write(tmp_path / "target/site/jacoco/jacoco.xml", _sample_jacoco_xml(8, 2))
    # Ensure artifact mtime >= source mtime
    src_mtime = src.stat().st_mtime
    os.utime(xml, (src_mtime + 10, src_mtime + 10))

    with patch("py_jacoco.runner.subprocess.run") as mock_run:
        res = collect_coverage(tmp_path, source_rel_paths=("src/main/java/com/demo/App.java",))
        mock_run.assert_not_called()

    assert res.executed is False
    assert res.succeeded is True
    assert res.artifacts == (xml.resolve(),)
    assert res.warnings == ()


def test_opt_in_run_tests_collects_runtime_coverage_when_stale_or_missing(tmp_path: Path) -> None:
    if sys.platform == "win32":
        pytest.skip("POSIX shell wrapper fixture")

    _write(tmp_path / "pom.xml", "<project><artifactId>demo</artifactId></project>")
    _write(tmp_path / "src/main/java/com/demo/App.java", "package com.demo; public class App {}\n")
    xml_body = _sample_jacoco_xml(8, 2)
    _make_executable_script(
        tmp_path / "mvnw",
        f"#!/usr/bin/env sh\nmkdir -p target/site/jacoco\ncat <<'EOF' > target/site/jacoco/jacoco.xml\n{xml_body}EOF\n",
    )

    report = analyze_repository(tmp_path, run_tests=True, timeout_seconds=30)
    assert report.mode == "runtime"
    assert report.line_coverage_pct == pytest.approx(80.0)
    assert report.warnings == ()
    assert len(report.files) == 1
    assert report.files[0].status == "measured"
    assert report.files[0].coverage_pct == pytest.approx(80.0)


def test_fail_closed_on_missing_tool_timeout_and_nonzero_exit(tmp_path: Path) -> None:
    _write(tmp_path / "pom.xml", "<project><artifactId>demo</artifactId></project>")
    _write(tmp_path / "src/main/java/com/demo/App.java", "package com.demo; public class App {}\n")

    # 1. Missing build tool
    with patch("py_jacoco.runner.shutil.which", return_value=None):
        rep_missing = analyze_repository(tmp_path, run_tests=True)
    assert rep_missing.mode == "static_reachability"
    assert rep_missing.line_coverage_pct is None
    assert all(f.coverage_pct is None for f in rep_missing.files)
    assert any("available on PATH" in w for w in rep_missing.warnings)

    # 2. Timeout fails closed without fabricating percentages
    with (
        patch("py_jacoco.runner.shutil.which", return_value="/usr/bin/mvn"),
        patch(
            "py_jacoco.runner.subprocess.run",
            side_effect=subprocess.TimeoutExpired(cmd=["mvn"], timeout=5),
        ),
    ):
        rep_timeout = analyze_repository(tmp_path, run_tests=True, timeout_seconds=5)
    assert rep_timeout.mode == "static_reachability"
    assert rep_timeout.line_coverage_pct is None
    assert any("timed out after 5s" in w for w in rep_timeout.warnings)

    # 3. Non-zero exit fails closed with structured warning
    failed_proc = subprocess.CompletedProcess(
        args=["mvn"], returncode=1, stdout="", stderr="BUILD FAILURE: compilation error\n"
    )
    with (
        patch("py_jacoco.runner.shutil.which", return_value="/usr/bin/mvn"),
        patch("py_jacoco.runner.subprocess.run", return_value=failed_proc),
    ):
        rep_fail = analyze_repository(tmp_path, run_tests=True)
    assert rep_fail.mode == "static_reachability"
    assert rep_fail.line_coverage_pct is None
    assert any("exit code 1" in w and "BUILD FAILURE" in w for w in rep_fail.warnings)

    # 4. Exit 0 but no report produced warns and stays unmeasured
    ok_empty = subprocess.CompletedProcess(args=["mvn"], returncode=0, stdout="OK\n", stderr="")
    with (
        patch("py_jacoco.runner.shutil.which", return_value="/usr/bin/mvn"),
        patch("py_jacoco.runner.subprocess.run", return_value=ok_empty),
    ):
        rep_empty = analyze_repository(tmp_path, run_tests=True)
    assert rep_empty.mode == "static_reachability"
    assert rep_empty.line_coverage_pct is None
    assert any("no JaCoCo or Scoverage report was produced" in w for w in rep_empty.warnings)

    # 5. Non-positive timeout raises ValueError
    with pytest.raises(ValueError, match="timeout_seconds"):
        py_jacoco.collect_coverage(tmp_path, timeout_seconds=0)
