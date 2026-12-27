# Development and Publishing

## Local Bootstrap

```bash
uv sync --group dev
```

## Verification Tiers (`checks/run.sh`)

- **Edit tier** (fast, hermetic, no JDK required):
  ```bash
  ./checks/run.sh --tier edit
  ```
  Runs `ruff check`, `mypy --strict`, and hermetic unit + golden-fixture parity tests.
- **Commit tier** (full tests + packaging + isolated `--no-deps` wheel/sdist smoke tests):
  ```bash
  ./checks/run.sh --tier commit
  ```
- **CI tier** (full tests including live JaCoCo oracle parity when JDK/Maven are installed, corpus parity when corpus repos exist, `uv build`, `twine check --strict`, archive verification, and isolated `--no-deps` wheel/sdist smoke tests):
  ```bash
  ./checks/run.sh --tier ci
  ```

## Live Differential Parity Against Upstream JaCoCo

When a JDK (`java` + `mvn`) is installed locally (for example via `mise use java@temurin-21 maven@3.9`), the live oracle test suite (`pytest -m live_oracle`) compiles and executes real Java projects with `jacoco-maven-plugin` and `org.jacoco.cli` (`jacococli.jar`) and verifies:

- **0.00 pp** counter parity across all 6 JaCoCo metrics (`INSTRUCTION`, `BRANCH`, `LINE`, `COMPLEXITY`, `METHOD`, `CLASS`) between `jacoco.xml`, `jacoco.csv`, and `py-jacoco`.
- Exact binary `.exec` session, class ID, class name, hit count, and probe count parity against `jacococli.jar execinfo` and `jacococli.jar merge`.

## Publishing to PyPI

Releases use GitHub Actions Trusted Publishing (`.github/workflows/release.yml`). Trigger a manual `workflow_dispatch` to `testpypi` to verify packaging, or publish a GitHub Release tagged `v<version>` matching `py_jacoco.__version__` to publish to PyPI with attestations.
