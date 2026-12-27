# Third-Party Notices

This project implements a clean-room pure-Python reader and analysis engine compatible with
the documented file formats and counter semantics of **JaCoCo** (Java Code Coverage Library)
and **Scoverage** (Scala Code Coverage Tool). No upstream Java or Scala source code or JARs
are bundled in this package.

## JaCoCo

- Project: https://www.jacoco.org/jacoco/
- License: Eclipse Public License 2.0 (EPL-2.0)
- Compatibility scope: Binary `.exec` wire format (`0xC0C0`, version `0x1007`), `jacoco.xml`
  report schema (`-//JACOCO//DTD Report 1.1//EN`), `jacoco.csv` export format, and counter/check
  limit evaluation semantics (`INSTRUCTION`, `BRANCH`, `LINE`, `COMPLEXITY`, `METHOD`, `CLASS`).

## Scoverage

- Project: https://github.com/scoverage/scalac-scoverage-plugin
- License: Apache License 2.0
- Compatibility scope: `scoverage.xml` statement and branch report format.
