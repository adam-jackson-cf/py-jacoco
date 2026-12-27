#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

TIER="edit"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --tier)
      TIER="${2:-edit}"
      shift 2
      ;;
    *)
      echo "Unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

echo "[py-jacoco] Running ruff check (tier=${TIER})..."
uv run ruff check src tests

echo "[py-jacoco] Running mypy --strict (tier=${TIER})..."
uv run mypy --strict src/py_jacoco

if [[ "${TIER}" == "edit" ]]; then
  echo "[py-jacoco] Running hermetic unit and golden parity tests (tier=edit)..."
  uv run pytest -q -m "not live_oracle and not corpus"
elif [[ "${TIER}" == "commit" || "${TIER}" == "ci" ]]; then
  echo "[py-jacoco] Running full test suite (tier=${TIER})..."
  if [[ "${TIER}" == "commit" ]]; then
    uv run pytest -v -m "not live_oracle"
  else
    uv run pytest -v
  fi

  echo "[py-jacoco] Building pure-Python sdist and wheel..."
  TMP_DIST="$(mktemp -d)"
  TMP_VENV_WHL="$(mktemp -d)"
  TMP_VENV_SDIST="$(mktemp -d)"
  trap 'rm -rf "${TMP_DIST}" "${TMP_VENV_WHL}" "${TMP_VENV_SDIST}"' EXIT

  uv build --out-dir "${TMP_DIST}"

  echo "[py-jacoco] Validating PyPI metadata with twine check --strict..."
  uv run twine check --strict "${TMP_DIST}"/*

  echo "[py-jacoco] Verifying wheel and sdist archive contents..."
  TMP_DIST="${TMP_DIST}" uv run python - <<'PY'
import os
import tarfile
import zipfile
from pathlib import Path

dist_dir = Path(os.environ["TMP_DIST"])
whl = next(dist_dir.glob("py_jacoco-*.whl"))
with zipfile.ZipFile(whl) as zf:
    names = set(zf.namelist())
    assert "py_jacoco/py.typed" in names, "Missing py.typed in wheel"
    assert any(n.endswith("licenses/LICENSE") for n in names), "Missing LICENSE in wheel"
    assert any(n.endswith("licenses/THIRD_PARTY_NOTICES.md") for n in names), "Missing THIRD_PARTY_NOTICES.md in wheel"
    assert not any("HANDOFF.md" in n for n in names), "HANDOFF.md leaked into wheel"

sdist = next(dist_dir.glob("py_jacoco-*.tar.gz"))
with tarfile.open(sdist, "r:gz") as tf:
    names = tf.getnames()
    assert any(n.endswith("/LICENSE") for n in names), "Missing LICENSE in sdist"
    assert any(n.endswith("/THIRD_PARTY_NOTICES.md") for n in names), "Missing THIRD_PARTY_NOTICES.md in sdist"
    assert any(n.endswith("/README.md") for n in names), "Missing README.md in sdist"
    assert any(n.endswith("/CHANGELOG.md") for n in names), "Missing CHANGELOG.md in sdist"
    assert any(n.endswith("/SECURITY.md") for n in names), "Missing SECURITY.md in sdist"
    assert not any("HANDOFF.md" in n for n in names), "HANDOFF.md leaked into sdist"
print("Archive verification passed:", whl.name, sdist.name)
PY

  WHEEL_PATH="$(ls "${TMP_DIST}"/py_jacoco-*.whl | head -n 1)"
  SDIST_PATH="$(ls "${TMP_DIST}"/py_jacoco-*.tar.gz | head -n 1)"

  echo "[py-jacoco] Running isolated --no-deps wheel + CLI smoke test..."
  uv venv --no-project --python 3.12 "${TMP_VENV_WHL}" >/dev/null 2>&1
  uv pip install --python "${TMP_VENV_WHL}/bin/python" --no-deps "${WHEEL_PATH}" >/dev/null
  "${TMP_VENV_WHL}/bin/py-jacoco" --version
  "${TMP_VENV_WHL}/bin/python" - <<'PY'
import tempfile
from pathlib import Path
import py_jacoco

xml = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<!DOCTYPE report PUBLIC "-//JACOCO//DTD Report 1.1//EN" "report.dtd">'
    '<report name="smoke">'
    '<package name="com/example">'
    '<class name="com/example/App" sourcefilename="App.java">'
    '<counter type="INSTRUCTION" missed="2" covered="8"/>'
    '<counter type="BRANCH" missed="1" covered="3"/>'
    '<counter type="LINE" missed="1" covered="4"/>'
    '<counter type="COMPLEXITY" missed="1" covered="2"/>'
    '<counter type="METHOD" missed="0" covered="2"/>'
    '<counter type="CLASS" missed="0" covered="1"/>'
    '</class>'
    '<sourcefile name="App.java">'
    '<line nr="10" mi="0" ci="4" mb="0" cb="2"/>'
    '<line nr="11" mi="2" ci="0" mb="1" cb="1"/>'
    '<counter type="LINE" missed="1" covered="4"/>'
    '</sourcefile>'
    '<counter type="INSTRUCTION" missed="2" covered="8"/>'
    '<counter type="BRANCH" missed="1" covered="3"/>'
    '<counter type="LINE" missed="1" covered="4"/>'
    '<counter type="COMPLEXITY" missed="1" covered="2"/>'
    '<counter type="METHOD" missed="0" covered="2"/>'
    '<counter type="CLASS" missed="0" covered="1"/>'
    '</package>'
    '<counter type="INSTRUCTION" missed="2" covered="8"/>'
    '<counter type="BRANCH" missed="1" covered="3"/>'
    '<counter type="LINE" missed="1" covered="4"/>'
    '<counter type="COMPLEXITY" missed="1" covered="2"/>'
    '<counter type="METHOD" missed="0" covered="2"/>'
    '<counter type="CLASS" missed="0" covered="1"/>'
    '</report>'
)
with tempfile.TemporaryDirectory() as td:
    p = Path(td) / "jacoco.xml"
    p.write_text(xml, encoding="utf-8")
    report = py_jacoco.parse_jacoco_xml(p)
    assert report.line_coverage_pct == 80.0
    check = py_jacoco.check_rules(
        report,
        [py_jacoco.CheckRule(element="BUNDLE", counter="LINE", value="COVEREDRATIO", minimum=0.80)],
    )
    assert check.passed
    csv_out = py_jacoco.to_jacoco_csv(report)
    assert "com.example,App,2,8,1,3,1,4,1,2,0,2" in csv_out
    payload = py_jacoco.to_enaible_json(report)
    assert payload["tool"] == "py-jacoco"
    assert payload["mode"] == "runtime"
print(f"Zero-dep wheel smoke passed: py-jacoco v{py_jacoco.__version__}")
PY

  echo "[py-jacoco] Running isolated --no-deps sdist + CLI smoke test..."
  uv venv --no-project --python 3.12 "${TMP_VENV_SDIST}" >/dev/null 2>&1
  uv pip install --python "${TMP_VENV_SDIST}/bin/python" --no-deps "${SDIST_PATH}" >/dev/null
  "${TMP_VENV_SDIST}/bin/py-jacoco" --version
  "${TMP_VENV_SDIST}/bin/python" -c "import py_jacoco; assert py_jacoco.__version__"
fi

echo "[py-jacoco] All checks passed (tier=${TIER})."
