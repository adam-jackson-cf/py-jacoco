# Formats and Python API Reference

## Supported Coverage Formats

| Format | Parser Function | Discovery Patterns | Notes |
| --- | --- | --- | --- |
| JaCoCo XML (`report.dtd` 1.1) | `parse_jacoco_xml()` | `**/target/site/jacoco/jacoco.xml`, `**/target/site/jacoco-aggregate/jacoco.xml`, `**/build/reports/jacoco/**/jacocoTestReport.xml`, `**/jacoco.xml` | Entity-safe XML parsing (blocks `<!ENTITY` and internal DTD subsets while allowing standard JaCoCo `PUBLIC` DTD). Supports both `<report><package>` and `<report><group><package>`. |
| JaCoCo CSV | `parse_jacoco_csv()` | `**/target/site/jacoco/jacoco.csv`, `**/build/reports/jacoco/**/jacocoTestReport.csv`, `**/jacoco.csv` | Parses all 5 CSV counter pairs (`INSTRUCTION`, `BRANCH`, `LINE`, `COMPLEXITY`, `METHOD`) and derives `CLASS` coverage. |
| JaCoCo Binary `.exec` | `parse_jacoco_exec()`, `merge_exec_files()` | `**/target/jacoco.exec`, `**/build/jacoco/*.exec` | Pure-Python implementation of JaCoCo binary wire protocol (`0x01` header `0xC0C0` version `0x1007`, `0x10` session info, `0x11` execution data with Java Modified UTF-8 and compact varint probe bitsets). |
| Scoverage XML | `parse_scoverage_xml()` | `**/target/scoverage.xml`, `**/target/scoverage-report/scoverage.xml`, `**/build/reports/scoverage/scoverage.xml`, `**/scoverage.xml` | Maps Scala statement, branch, line, method, and class counters into `CoverageReport` for seamless merging with JaCoCo Java reports. |

## Core Public API

```python
from pathlib import Path
import py_jacoco

# 1. Parse JaCoCo XML / CSV / Scoverage XML
xml_report = py_jacoco.parse_jacoco_xml(Path("target/site/jacoco/jacoco.xml"))
csv_report = py_jacoco.parse_jacoco_csv(Path("target/site/jacoco/jacoco.csv"))
scala_report = py_jacoco.parse_scoverage_xml(Path("target/scoverage.xml"))

# 2. Merge multi-module / polyglot JVM reports
merged = py_jacoco.merge_reports([xml_report, scala_report])

# 3. Inspect and merge binary .exec files
exec_data = py_jacoco.parse_jacoco_exec(Path("target/jacoco.exec"))
merged_exec = py_jacoco.merge_exec_files([Path("mod-a/jacoco.exec"), Path("mod-b/jacoco.exec")])

# 4. Evaluate JaCoCo check rules
rules = [
    py_jacoco.CheckRule(element="BUNDLE", counter="LINE", value="COVEREDRATIO", minimum=0.80),
    py_jacoco.CheckRule(element="PACKAGE", counter="BRANCH", value="COVEREDRATIO", minimum=0.60),
]
check_result = py_jacoco.check_rules(merged, rules)

# 5. Full repository analysis (runtime + multi-module static reachability)
repo_report = py_jacoco.analyze_repository(Path("."))
csv_text = py_jacoco.to_jacoco_csv(repo_report)
enaible_payload = py_jacoco.to_enaible_json(repo_report)
```

## Epistemic Modes

- `mode="runtime"`: Coverage artifacts cover all discovered production files; every measured file carries exact `coverage_pct` and JaCoCo counters.
- `mode="hybrid"`: Coverage artifacts cover a subset of production files; measured files report exact counters while unmeasured files retain `status="unmeasured"`, `coverage_pct=None`, and categorical JVM reachability.
- `mode="static_reachability"`: No runtime coverage artifacts were found; `coverage_pct` is always `None` (never fabricated from static link counts), and each production file carries its JVM reachability classification (`direct_import`, `wildcard_import`, `same_package`, `transitive_import`, `spi_harness`, `integration_harness`, `unreached`).
