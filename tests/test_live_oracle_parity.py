"""Live differential parity tests against real upstream JaCoCo (Maven + jacococli.jar)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

import py_jacoco

SEMVER4J_CORPUS = Path(
    "/Users/adamjackson/Projects/work/enaible-analyzers/.repo-test-suite/public-corpus/java/semver4j"
)
JACOCOCLI_CANDIDATES = (
    Path.home() / ".m2/repository/org/jacoco/org.jacoco.cli/0.8.16/org.jacoco.cli-0.8.16-nodeps.jar",
)

_EXECINFO_LINE_RE = re.compile(
    r"^(?P<cid>[0-9a-f]{16})\s+(?P<hits>\d+)\s+of\s+(?P<probes>\d+)\s+(?P<name>\S+)$"
)
_SESSION_LINE_RE = re.compile(r'^Session "(?P<sid>[^"]+)":')


def _find_tool(name: str) -> str | None:
    # Prefer mise shims over macOS /usr/bin/java stub
    mise_shim = Path.home() / ".local/share/mise/shims" / name
    if mise_shim.is_file():
        return str(mise_shim)
    java_home = os.environ.get("JAVA_HOME")
    if name == "java" and java_home:
        candidate = Path(java_home) / "bin" / "java"
        if candidate.is_file():
            return str(candidate)
    found = shutil.which(name)
    if found:
        return found
    return None


def _find_jacococli() -> Path | None:
    for cand in JACOCOCLI_CANDIDATES:
        if cand.is_file():
            return cand
    m2_cli = Path.home() / ".m2/repository/org/jacoco/org.jacoco.cli"
    if m2_cli.is_dir():
        jars = sorted(m2_cli.rglob("org.jacoco.cli-*-nodeps.jar"))
        if jars:
            return jars[-1]
    return None


def _toolchain_env() -> dict[str, str]:
    env = dict(os.environ)
    shims = str(Path.home() / ".local/share/mise/shims")
    if shims not in env.get("PATH", ""):
        env["PATH"] = f"{shims}:{env.get('PATH', '')}"
    return env


def _parse_jacococli_execinfo(output: str) -> tuple[list[str], dict[str, tuple[str, int, int]]]:
    sessions: list[str] = []
    records: dict[str, tuple[str, int, int]] = {}
    for line in output.splitlines():
        s_match = _SESSION_LINE_RE.match(line.strip())
        if s_match:
            sessions.append(s_match.group("sid"))
            continue
        m = _EXECINFO_LINE_RE.match(line.strip())
        if m:
            records[m.group("cid")] = (
                m.group("name"),
                int(m.group("hits")),
                int(m.group("probes")),
            )
    return sessions, records


@pytest.mark.live_oracle
def test_live_jacoco_oracle_on_semver4j(tmp_path: Path) -> None:
    """Run real Maven + JaCoCo on a clean copy of semver4j and assert 0.00 pp + exact .exec parity."""
    mvn = _find_tool("mvn")
    java = _find_tool("java")
    cli_jar = _find_jacococli()
    if not mvn or not java:
        pytest.skip("JDK / Maven not installed locally")
    if not SEMVER4J_CORPUS.is_dir():
        pytest.skip(f"Corpus repo not present: {SEMVER4J_CORPUS}")

    work_repo = tmp_path / "semver4j"
    shutil.copytree(SEMVER4J_CORPUS, work_repo, ignore=shutil.ignore_patterns(".git", ".enaible", "target"))

    env = _toolchain_env()
    proc = subprocess.run(
        [mvn, "-q", "test", "jacoco:report"],
        cwd=work_repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Maven build failed:\n{proc.stdout}\n{proc.stderr}"

    xml_path = work_repo / "target/site/jacoco/jacoco.xml"
    csv_path = work_repo / "target/site/jacoco/jacoco.csv"
    exec_path = work_repo / "target/jacoco.exec"
    assert xml_path.is_file() and csv_path.is_file() and exec_path.is_file()

    # 1. XML vs CSV vs analyze_repository 0.00 pp parity across all 6 counters
    xml_rep = py_jacoco.parse_jacoco_xml(xml_path)
    csv_rep = py_jacoco.parse_jacoco_csv(csv_path)
    repo_rep = py_jacoco.analyze_repository(work_repo)

    assert repo_rep.mode in {"runtime", "hybrid"}
    for ct in py_jacoco.COUNTER_TYPES:
        xc = xml_rep.counter(ct)
        cc = csv_rep.counter(ct)
        rc = repo_rep.counter(ct)
        assert xc == cc, f"XML vs CSV mismatch for {ct}: {xc} vs {cc}"
        assert xc == rc, f"XML vs analyze_repository mismatch for {ct}: {xc} vs {rc}"

    # 2. CSV serialization matches upstream JaCoCo CSV line-for-line
    assert py_jacoco.to_jacoco_csv(xml_rep).splitlines() == csv_path.read_text(encoding="utf-8").splitlines()

    # 3. Binary .exec reader matches upstream jacococli.jar execinfo on EVERY class
    exec_data = py_jacoco.parse_jacoco_exec(exec_path)
    if cli_jar is not None:
        info_proc = subprocess.run(
            [java, "-jar", str(cli_jar), "execinfo", str(exec_path)],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        oracle_sessions, oracle_classes = _parse_jacococli_execinfo(info_proc.stdout)
        assert [s.id for s in exec_data.sessions] == oracle_sessions
        ours_classes = {
            c.class_id_hex: (c.class_name, c.hit_count, c.probe_count)
            for c in exec_data.classes
        }
        assert ours_classes == oracle_classes


@pytest.mark.live_oracle
def test_live_synthetic_maven_multi_session_exec_merge_and_report_parity(tmp_path: Path) -> None:
    """Compile a synthetic Java project, run 2 separate JaCoCo sessions, and prove live parity
    between py-jacoco's binary .exec merger/writer and upstream jacococli.jar merge/execinfo/report."""
    mvn = _find_tool("mvn")
    java = _find_tool("java")
    cli_jar = _find_jacococli()
    if not mvn or not java or cli_jar is None:
        pytest.skip("JDK, Maven, or jacococli.jar not installed locally")

    proj = tmp_path / "synth"
    (proj / "src/main/java/com/synth").mkdir(parents=True)
    (proj / "src/test/java/com/synth").mkdir(parents=True)

    (proj / "pom.xml").write_text(
        """<project xmlns="http://maven.apache.org/POM/4.0.0">
          <modelVersion>4.0.0</modelVersion>
          <groupId>com.synth</groupId>
          <artifactId>synth-demo</artifactId>
          <version>1.0.0</version>
          <properties>
            <maven.compiler.release>17</maven.compiler.release>
            <project.build.sourceEncoding>UTF-8</project.build.sourceEncoding>
          </properties>
          <dependencies>
            <dependency>
              <groupId>org.junit.jupiter</groupId>
              <artifactId>junit-jupiter</artifactId>
              <version>6.1.3</version>
              <scope>test</scope>
            </dependency>
          </dependencies>
          <build>
            <plugins>
              <plugin>
                <artifactId>maven-surefire-plugin</artifactId>
                <version>3.7.0</version>
              </plugin>
              <plugin>
                <groupId>org.jacoco</groupId>
                <artifactId>jacoco-maven-plugin</artifactId>
                <version>0.8.16</version>
                <executions>
                  <execution>
                    <goals><goal>prepare-agent</goal></goals>
                  </execution>
                </executions>
              </plugin>
            </plugins>
          </build>
        </project>
        """,
        encoding="utf-8",
    )

    (proj / "src/main/java/com/synth/MathOps.java").write_text(
        """package com.synth;
        public class MathOps {
            public static class Helper {
                public static int doubleIt(int x) {
                    return x > 0 ? x * 2 : 0;
                }
            }
            public int classify(int n) {
                if (n < 0) {
                    return -1;
                } else if (n == 0) {
                    return 0;
                } else if (n > 100) {
                    return 2;
                }
                return 1;
            }
            public int uncalled(int x) {
                return x + 42;
            }
        }
        """,
        encoding="utf-8",
    )
    (proj / "src/test/java/com/synth/FirstTest.java").write_text(
        """package com.synth;
        import org.junit.jupiter.api.Test;
        import static org.junit.jupiter.api.Assertions.assertEquals;
        class FirstTest {
            @Test void coversNegativeAndZero() {
                MathOps ops = new MathOps();
                assertEquals(-1, ops.classify(-5));
                assertEquals(0, ops.classify(0));
            }
        }
        """,
        encoding="utf-8",
    )
    (proj / "src/test/java/com/synth/SecondTest.java").write_text(
        """package com.synth;
        import org.junit.jupiter.api.Test;
        import static org.junit.jupiter.api.Assertions.assertEquals;
        class SecondTest {
            @Test void coversPositiveAndHelper() {
                MathOps ops = new MathOps();
                assertEquals(1, ops.classify(5));
                assertEquals(6, MathOps.Helper.doubleIt(3));
            }
        }
        """,
        encoding="utf-8",
    )

    env = _toolchain_env()
    exec1 = proj / "target/run1.exec"
    exec2 = proj / "target/run2.exec"

    subprocess.run(
        [mvn, "-q", "test", "-Dtest=FirstTest", f"-Djacoco.destFile={exec1}"],
        cwd=proj,
        env=env,
        check=True,
    )
    subprocess.run(
        [mvn, "-q", "test", "-Dtest=SecondTest", f"-Djacoco.destFile={exec2}"],
        cwd=proj,
        env=env,
        check=True,
    )
    assert exec1.is_file() and exec2.is_file()

    # Merge via upstream jacococli.jar AND via py-jacoco
    oracle_merged_exec = tmp_path / "oracle_merged.exec"
    py_merged_exec = tmp_path / "py_merged.exec"

    subprocess.run(
        [java, "-jar", str(cli_jar), "merge", str(exec1), str(exec2), "--destfile", str(oracle_merged_exec)],
        env=env,
        check=True,
    )
    merged_data = py_jacoco.merge_exec_files([exec1, exec2])
    py_jacoco.write_jacoco_exec(merged_data, py_merged_exec)

    # Run jacococli execinfo on BOTH merged .exec files -> must match 100% identically!
    oracle_info = subprocess.run(
        [java, "-jar", str(cli_jar), "execinfo", str(oracle_merged_exec)],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    py_info = subprocess.run(
        [java, "-jar", str(cli_jar), "execinfo", str(py_merged_exec)],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    o_sess, o_classes = _parse_jacococli_execinfo(oracle_info.stdout)
    p_sess, p_classes = _parse_jacococli_execinfo(py_info.stdout)
    assert sorted(p_sess) == sorted(o_sess)
    assert p_classes == o_classes

    # Generate XML + CSV reports from our py-jacoco-written merged .exec using upstream jacococli.jar report!
    out_xml = tmp_path / "merged.xml"
    out_csv = tmp_path / "merged.csv"
    subprocess.run(
        [
            java,
            "-jar",
            str(cli_jar),
            "report",
            str(py_merged_exec),
            "--classfiles",
            str(proj / "target/classes"),
            "--sourcefiles",
            str(proj / "src/main/java"),
            "--xml",
            str(out_xml),
            "--csv",
            str(out_csv),
            "--name",
            "synth-merged",
        ],
        env=env,
        check=True,
    )

    xml_rep = py_jacoco.parse_jacoco_xml(out_xml)
    csv_rep = py_jacoco.parse_jacoco_csv(out_csv)
    for ct in py_jacoco.COUNTER_TYPES:
        assert xml_rep.counter(ct) == csv_rep.counter(ct), f"Mismatch on {ct}"
    assert py_jacoco.to_jacoco_csv(xml_rep).splitlines() == out_csv.read_text(encoding="utf-8").splitlines()

    # Check analyze_repository using the merged XML report
    repo_rep = py_jacoco.analyze_repository(proj, artifacts=[out_xml])
    assert repo_rep.mode == "runtime"
    assert repo_rep.line_counter == xml_rep.line_counter
    assert repo_rep.branch_counter == xml_rep.branch_counter
