<div align="center">

<h1>py-jacoco</h1>

**Zero-dependency pure-Python 3.12+ port of JaCoCo (`.exec`, XML, CSV) and Scoverage with multi-module JVM reachability and differential parity against upstream JaCoCo.**

![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue)
![Zero Dependencies](https://img.shields.io/badge/dependencies-0-brightgreen)
![CLI: py-jacoco](https://img.shields.io/badge/cli-py--jacoco-informational)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

</div>

## Quick Install

Prerequisites:

- `Python >= 3.12`
- `pip` (or `uv`)

Install the package and CLI:

```bash
pip install py-jacoco
```

## Quick Start

Analyze a Java, Kotlin, or Scala repository (automatically discovering and merging any JaCoCo XML/CSV or Scoverage XML artifacts, or falling back cleanly to static JVM reachability without fabricating percentages):

```bash
py-jacoco analyze .
```

Inspect a binary JaCoCo `.exec` file without a JVM installed:

```bash
py-jacoco exec-info target/jacoco.exec
```

Evaluate JaCoCo check rules against a report:

```bash
py-jacoco check target/site/jacoco/jacoco.xml --rule BUNDLE:LINE:COVEREDRATIO:min=0.80
```

Programmatic usage:

```python
from pathlib import Path
import py_jacoco

report = py_jacoco.parse_jacoco_xml(Path("target/site/jacoco/jacoco.xml"))
print(report.line_coverage_pct, report.branch_coverage_pct)

exec_data = py_jacoco.parse_jacoco_exec(Path("target/jacoco.exec"))
print(len(exec_data.sessions), exec_data.total_classes, exec_data.hit_probes)

repo_report = py_jacoco.analyze_repository(Path("."))
payload = py_jacoco.to_enaible_json(repo_report)
```

## What py-jacoco Does

`py-jacoco` brings JaCoCo's report/execution-data analysis engine and Scoverage parsing into a zero-dependency pure-Python 3.12+ library and CLI, paired with multi-module JVM build-graph and import reachability analysis:

- **JaCoCo XML, CSV, binary `.exec`, and Scoverage XML (`parsers.py`, `exec_reader.py`):** Entity-safe stdlib XML parsing, full 6-counter math (`INSTRUCTION`, `BRANCH`, `LINE`, `COMPLEXITY`, `METHOD`, `CLASS`), pure-Python `.exec` wire-format (`0xC0C0` v`0x1007`) reader/writer/merger, and Scala `scoverage.xml` ingestion.
- **Multi-module merging and check rules (`merger.py`, `check.py`):** Recursively discovers and merges Maven/Gradle artifacts (`jacoco.xml`, `jacoco-aggregate/jacoco.xml`, `jacocoTestReport.xml`, `scoverage.xml`) and evaluates JaCoCo `check` limits across `BUNDLE`, `PACKAGE`, `CLASS`, `SOURCEFILE`, and `METHOD` levels.
- **Multi-module JVM build graph and reachability (`build_graph.py`, `classifier.py`, `reachability.py`):** Parses `pom.xml` and `settings.gradle(.kts)`, anchors on any `submod/src/main/{java,kotlin,scala,java\d+}/` root (including Multi-Release JARs like `src/main/java11/`), resolves static/inner/wildcard/same-package/transitive imports without arbitrary caps, protects `src/main/` packages from false `samples`/`integration`/`evaluation` exclusions, and separates `src/testFixtures/`, `test-framework/`, `testsuite/`, and non-executable `src/test/` helper POJOs.
- **Strict epistemic separation (`analyzer.py`, `serializers.py`):** Reports exact runtime coverage percentages only when real coverage artifacts exist (`mode="runtime"` or `"hybrid"`), marks uncovered-by-artifact files as `status="unmeasured"`, and exports both standard JaCoCo CSV (`to_jacoco_csv()`) and unified JSON (`to_enaible_json()`).

## Go Deeper

- [docs/references/formats-and-api.md](docs/references/formats-and-api.md): Supported JaCoCo/Scoverage formats, binary `.exec` protocol details, check-rule syntax, and public Python API.
- [docs/references/development-and-publishing.md](docs/references/development-and-publishing.md): Local contributor bootstrap, `checks/run.sh --tier edit|commit|ci`, live JaCoCo differential parity, and PyPI release workflow.
- [CHANGELOG.md](CHANGELOG.md), [SECURITY.md](SECURITY.md), [LICENSE](LICENSE), and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md): Release notes, security policy, and licensing.
