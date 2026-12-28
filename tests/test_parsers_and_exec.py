"""Hermetic unit and golden-fixture parity tests for JaCoCo XML/CSV/.exec, Scoverage, merge, and check."""

from __future__ import annotations

from pathlib import Path

import pytest

import py_jacoco
from py_jacoco.exec_reader import _decode_modified_utf8, _encode_modified_utf8

FIXTURES = Path(__file__).parent / "fixtures"
SEMVER4J_XML = FIXTURES / "semver4j" / "jacoco.xml"
SEMVER4J_CSV = FIXTURES / "semver4j" / "jacoco.csv"
SEMVER4J_EXEC = FIXTURES / "semver4j" / "jacoco.exec"
SCOVERAGE_XML = FIXTURES / "scoverage" / "scoverage.xml"


def test_semver4j_xml_vs_csv_exact_counter_parity() -> None:
    xml_report = py_jacoco.parse_jacoco_xml(SEMVER4J_XML)
    csv_report = py_jacoco.parse_jacoco_csv(SEMVER4J_CSV)

    assert xml_report.name == "semver4j"
    assert xml_report.mode == "runtime"
    assert len(xml_report.sessions) == 1
    assert len(xml_report.packages) == 4

    # 0.00 pp parity across all 6 JaCoCo counters
    for ct in py_jacoco.COUNTER_TYPES:
        xc = xml_report.counter(ct)
        cc = csv_report.counter(ct)
        assert xc.missed == cc.missed, f"{ct} missed mismatch: {xc} vs {cc}"
        assert xc.covered == cc.covered, f"{ct} covered mismatch: {xc} vs {cc}"
        assert xc.covered_pct == cc.covered_pct

    assert xml_report.line_counter.covered == 674
    assert xml_report.line_counter.missed == 14
    assert xml_report.instruction_counter.covered == 3944
    assert xml_report.instruction_counter.missed == 70
    assert xml_report.branch_counter.covered == 319
    assert xml_report.branch_counter.missed == 18
    assert xml_report.class_counter.covered == 26
    assert xml_report.class_counter.missed == 0


def test_semver4j_csv_serialization_matches_authentic_jacoco_csv() -> None:
    xml_report = py_jacoco.parse_jacoco_xml(SEMVER4J_XML)
    rendered = py_jacoco.to_jacoco_csv(xml_report)
    expected = SEMVER4J_CSV.read_text(encoding="utf-8")

    # Compare normalized lines (ignoring CRLF vs LF)
    assert rendered.splitlines() == expected.splitlines()


def test_semver4j_exec_binary_reader_and_roundtrip(tmp_path: Path) -> None:
    exec_data = py_jacoco.parse_jacoco_exec(SEMVER4J_EXEC)
    assert exec_data.format_version == 0x1007
    assert len(exec_data.sessions) == 1
    assert exec_data.sessions[0].id.startswith("CDHVC2HW3L-")
    assert exec_data.total_classes > 100
    assert exec_data.total_probes > 0
    assert exec_data.hit_probes > 0

    # Verify a known class from semver4j is present with hits
    semver_classes = exec_data.get_by_name("org/semver4j/Semver")
    assert len(semver_classes) == 1
    assert semver_classes[0].hit_count > 0
    assert semver_classes[0].probe_count >= semver_classes[0].hit_count

    # Round-trip serialize -> write -> re-parse must be identical
    out_exec = tmp_path / "roundtrip.exec"
    py_jacoco.write_jacoco_exec(exec_data, out_exec)
    reparsed = py_jacoco.parse_jacoco_exec(out_exec)
    assert reparsed == exec_data


def test_exec_merge_bitwise_or_and_incompatibility_error(tmp_path: Path) -> None:
    d1 = py_jacoco.ExecData(
        format_version=0x1007,
        sessions=(py_jacoco.SessionInfo(id="sess-a", start_time=100, dump_time=200),),
        classes=(
            py_jacoco.ExecClassData(
                class_id=0x123456789ABCDEF0,
                class_name="com/example/Foo",
                probes=(True, False, False, True, False, False, False, False, True),
            ),
        ),
    )
    d2 = py_jacoco.ExecData(
        format_version=0x1007,
        sessions=(py_jacoco.SessionInfo(id="sess-b", start_time=300, dump_time=400),),
        classes=(
            py_jacoco.ExecClassData(
                class_id=0x123456789ABCDEF0,
                class_name="com/example/Foo",
                probes=(False, True, False, False, True, False, False, False, False),
            ),
            py_jacoco.ExecClassData(
                class_id=-42,
                class_name="com/example/Bar",
                probes=(True, True),
            ),
        ),
    )
    p1 = py_jacoco.write_jacoco_exec(d1, tmp_path / "a.exec")
    p2 = py_jacoco.write_jacoco_exec(d2, tmp_path / "b.exec")
    merged = py_jacoco.merge_exec_files([p1, p2])

    assert len(merged.sessions) == 2
    assert merged.total_classes == 2
    foo = merged.get_by_id(0x123456789ABCDEF0)
    assert foo is not None
    assert foo.probes == (True, True, False, True, True, False, False, False, True)
    assert foo.hit_count == 5

    # Concatenated raw .exec streams (JaCoCo append mode) also merge cleanly
    concat_bytes = p1.read_bytes() + p2.read_bytes()
    from_concat = py_jacoco.parse_jacoco_exec(concat_bytes)
    assert from_concat.total_classes == 2
    foo_concat = from_concat.get_by_id(0x123456789ABCDEF0)
    assert foo_concat is not None
    assert foo_concat.probes == foo.probes

    # Incompatible class name for same class ID raises ValueError
    bad = py_jacoco.ExecData(
        format_version=0x1007,
        sessions=(),
        classes=(
            py_jacoco.ExecClassData(
                class_id=0x123456789ABCDEF0,
                class_name="com/example/DifferentName",
                probes=(True, False, False, True, False, False, False, False, True),
            ),
        ),
    )
    with pytest.raises(ValueError, match="Incompatible class ID"):
        py_jacoco.merge_exec_data([d1, bad])


def test_modified_utf8_roundtrip() -> None:
    for sample in ("com/example/App", "pkg/Ümlaut$1", "null\x00byte", "emoji_\U0001F600"):
        encoded = _encode_modified_utf8(sample)
        assert _decode_modified_utf8(encoded) == sample


def test_xml_entity_and_xxe_safety() -> None:
    malicious_payloads = [
        # 1. Billion laughs / <!ENTITY declaration
        (
            '<?xml version="1.0"?>'
            '<!DOCTYPE report [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;">]>'
            '<report name="&lol2;"/>'
        ),
        # 2. Internal DTD subset with element declaration on benign PUBLIC header
        (
            '<?xml version="1.0"?>'
            '<!DOCTYPE report PUBLIC "-//JACOCO//DTD Report 1.1//EN" "report.dtd" [<!ELEMENT report ANY>]>'
            '<report name="bad"/>'
        ),
        # 3. Empty internal DTD subset ([]) on benign PUBLIC header
        (
            '<?xml version="1.0"?>'
            '<!DOCTYPE report PUBLIC "-//JACOCO//DTD Report 1.1//EN" "report.dtd" []>'
            '<report name="bad"/>'
        ),
        # 4. External SYSTEM DTD
        (
            '<?xml version="1.0"?>'
            '<!DOCTYPE report SYSTEM "file:///etc/passwd">'
            '<report name="bad"/>'
        ),
        # 5. Mismatched quotes in PUBLIC ID or DTD URI
        (
            '<?xml version="1.0"?>'
            """<!DOCTYPE report PUBLIC '-//JACOCO//DTD Report 1.1//EN" "report.dtd">"""
            '<report name="bad"/>'
        ),
        (
            '<?xml version="1.0"?>'
            """<!DOCTYPE report PUBLIC "-//JACOCO//DTD Report 1.1//EN" 'report.dtd">"""
            '<report name="bad"/>'
        ),
        # 6. Unrecognized PUBLIC ID
        (
            '<?xml version="1.0"?>'
            '<!DOCTYPE report PUBLIC "-//EVIL//DTD Report 1.1//EN" "report.dtd">'
            '<report name="bad"/>'
        ),
        # 7. External / non-report.dtd URI
        (
            '<?xml version="1.0"?>'
            '<!DOCTYPE report PUBLIC "-//JACOCO//DTD Report 1.1//EN" "file:///etc/passwd">'
            '<report name="bad"/>'
        ),
        (
            '<?xml version="1.0"?>'
            '<!DOCTYPE report PUBLIC "-//JACOCO//DTD Report 1.1//EN" "https://evil.example/report.dtd">'
            '<report name="bad"/>'
        ),
        # 8. Multiple <!DOCTYPE declarations (even two benign JaCoCo headers)
        (
            '<?xml version="1.0"?>'
            '<!DOCTYPE report PUBLIC "-//JACOCO//DTD Report 1.1//EN" "report.dtd">'
            '<!DOCTYPE report PUBLIC "-//JACOCO//DTD Report 1.1//EN" "report.dtd">'
            '<report name="bad"/>'
        ),
    ]
    for payload in malicious_payloads:
        with pytest.raises(ValueError, match="forbidden"):
            py_jacoco.parse_jacoco_xml(payload)

    # Valid JaCoCo PUBLIC DTDs: double/single/mixed quotes, single-space and multiline
    valid_doctypes = [
        '<!DOCTYPE report PUBLIC "-//JACOCO//DTD Report 1.1//EN" "report.dtd">',
        "<!DOCTYPE report PUBLIC '-//JACOCO//DTD Report 1.1//EN' 'report.dtd'>",
        '<!DOCTYPE report\n  PUBLIC\n  "-//JACOCO//DTD Report 1.1//EN"\n  "report.dtd">',
        "<!DOCTYPE report\n  PUBLIC\n  '-//JACOCO//DTD Report 1.1//EN'\n  'report.dtd'>",
        """<!DOCTYPE report\n\tPUBLIC\n\t'-//JACOCO//DTD Report 1.0//EN'\n\t"report.dtd"\n>""",
    ]
    for doctype in valid_doctypes:
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            f"{doctype}\n"
            '<report name="ok"><counter type="LINE" missed="1" covered="3"/></report>'
        )
        rep = py_jacoco.parse_jacoco_xml(xml)
        assert rep.line_counter.covered == 3
        assert rep.line_counter.missed == 1


def test_xml_utf16_and_utf32_safety_and_benign_parsing(tmp_path: Path) -> None:
    malicious_xml = (
        '<?xml version="1.0" encoding="UTF-16"?>'
        '<!DOCTYPE report [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        '<report name="&xxe;"/>'
    )
    malicious_system = (
        '<?xml version="1.0" encoding="UTF-16"?>'
        '<!DOCTYPE report SYSTEM "file:///etc/passwd">'
        '<report name="bad"/>'
    )
    encodings = ("utf-16", "utf-16-le", "utf-16-be", "utf-32", "utf-32-le", "utf-32-be")
    for payload_str in (malicious_xml, malicious_system):
        for enc in encodings:
            raw = payload_str.encode(enc)
            with pytest.raises(ValueError, match="forbidden"):
                py_jacoco.parse_jacoco_xml(raw)
            f = tmp_path / f"bad_{enc}.xml"
            f.write_bytes(raw)
            with pytest.raises(ValueError, match="forbidden"):
                py_jacoco.parse_jacoco_xml(f)

    # Benign UTF-16LE/BE with BOM and valid JaCoCo DOCTYPE parses cleanly via bytes and Path
    benign_xml = (
        '<?xml version="1.0" encoding="UTF-16"?>\n'
        "<!DOCTYPE report PUBLIC '-//JACOCO//DTD Report 1.1//EN' 'report.dtd'>\n"
        '<report name="utf16-ok"><counter type="LINE" missed="1" covered="4"/></report>'
    )
    for enc in ("utf-16", "utf-16-le", "utf-16-be"):
        raw = benign_xml.encode(enc)
        rep_bytes = py_jacoco.parse_jacoco_xml(raw)
        assert rep_bytes.name == "utf16-ok"
        assert rep_bytes.line_counter.covered == 4
        assert rep_bytes.line_counter.missed == 1

        xml_file = tmp_path / f"ok_{enc}.xml"
        xml_file.write_bytes(raw)
        rep_path = py_jacoco.parse_jacoco_xml(xml_file)
        assert rep_path.line_counter.covered == 4


def test_scoverage_windows_backslash_filenames() -> None:
    scov_win = """<?xml version="1.0" encoding="UTF-8"?>
    <scoverage statement-count="2" statements-invoked="1" version="1.0">
      <packages>
        <package name="com.ex">
          <classes>
            <class name="com.ex.Foo" filename="src\\main\\scala\\com\\ex\\Foo.scala">
              <methods>
                <method name="com.ex/Foo/bar">
                  <statements>
                    <statement line="10" branch="false" invocation-count="1" ignored="false"/>
                    <statement line="11" branch="false" invocation-count="0" ignored="false"/>
                  </statements>
                </method>
              </methods>
            </class>
          </classes>
        </package>
      </packages>
    </scoverage>
    """
    rep = py_jacoco.parse_scoverage_xml(scov_win)
    assert len(rep.packages) == 1
    assert rep.packages[0].classes[0].sourcefilename == "Foo.scala"
    assert rep.packages[0].sourcefiles[0].name == "Foo.scala"
    assert rep.line_counter.covered == 1
    assert rep.line_counter.missed == 1


def test_jacoco_xml_strict_positive_lines_and_non_negative_counters() -> None:
    xml = """<?xml version="1.0" encoding="UTF-8"?>
    <report name="bounds">
      <package name="com/example">
        <class name="com/example/Bounds" sourcefilename="Bounds.java">
          <method name="m" desc="()V" line="-5">
            <counter type="LINE" missed="-3" covered="2"/>
          </method>
          <counter type="LINE" missed="-2" covered="2"/>
        </class>
        <sourcefile name="Bounds.java">
          <line/>
          <line nr="0" mi="0" ci="4" mb="0" cb="0"/>
          <line nr="-10" mi="1" ci="2" mb="0" cb="0"/>
          <line nr="12" mi="-3" ci="-5" mb="-1" cb="-2"/>
          <line nr="15" mi="0" ci="7" mb="1" cb="3"/>
          <counter type="LINE" missed="-1" covered="2"/>
        </sourcefile>
      </package>
      <counter type="LINE" missed="-1" covered="2"/>
    </report>
    """
    rep = py_jacoco.parse_jacoco_xml(xml)
    sf = rep.packages[0].sourcefiles[0]
    assert [lr.nr for lr in sf.lines] == [12, 15]
    assert sf.lines[0] == py_jacoco.LineCoverage(nr=12, mi=0, ci=0, mb=0, cb=0)
    assert sf.lines[1] == py_jacoco.LineCoverage(nr=15, mi=0, ci=7, mb=1, cb=3)
    assert rep.packages[0].classes[0].methods[0].line is None
    assert rep.line_counter.missed == 0
    assert rep.line_counter.covered == 2


def test_scoverage_fallback_negative_counts_clamped() -> None:
    cls_fallback_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <scoverage statement-count="5" statements-invoked="-3" version="1.0">
      <packages>
        <package name="com.ex">
          <classes>
            <class name="com.ex.Neg" filename="Neg.scala" statement-count="5" statements-invoked="-3"/>
          </classes>
        </package>
      </packages>
    </scoverage>
    """
    rep1 = py_jacoco.parse_scoverage_xml(cls_fallback_xml)
    assert rep1.instruction_counter.covered == 0
    assert rep1.instruction_counter.missed == 5

    root_fallback_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <scoverage statement-count="4" statements-invoked="-2" version="1.0"/>
    """
    rep2 = py_jacoco.parse_scoverage_xml(root_fallback_xml)
    assert rep2.instruction_counter.covered == 0
    assert rep2.instruction_counter.missed == 4

    over_invoked_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <scoverage statement-count="4" statements-invoked="10" version="1.0"/>
    """
    rep3 = py_jacoco.parse_scoverage_xml(over_invoked_xml)
    assert rep3.instruction_counter.covered == 4
    assert rep3.instruction_counter.missed == 0


def test_grouped_aggregate_jacoco_xml() -> None:
    agg_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <!DOCTYPE report PUBLIC "-//JACOCO//DTD Report 1.1//EN" "report.dtd">
    <report name="multi-mod-agg">
      <group name="mod-a">
        <package name="com/example/a">
          <class name="com/example/a/Alpha" sourcefilename="Alpha.java">
            <counter type="INSTRUCTION" missed="1" covered="9"/>
            <counter type="LINE" missed="1" covered="4"/>
            <counter type="CLASS" missed="0" covered="1"/>
          </class>
          <counter type="INSTRUCTION" missed="1" covered="9"/>
          <counter type="LINE" missed="1" covered="4"/>
          <counter type="CLASS" missed="0" covered="1"/>
        </package>
      </group>
      <group name="mod-b">
        <package name="com/example/b">
          <class name="com/example/b/Beta" sourcefilename="Beta.java">
            <counter type="INSTRUCTION" missed="0" covered="10"/>
            <counter type="LINE" missed="0" covered="5"/>
            <counter type="CLASS" missed="0" covered="1"/>
          </class>
          <counter type="INSTRUCTION" missed="0" covered="10"/>
          <counter type="LINE" missed="0" covered="5"/>
          <counter type="CLASS" missed="0" covered="1"/>
        </package>
      </group>
      <counter type="INSTRUCTION" missed="1" covered="19"/>
      <counter type="LINE" missed="1" covered="9"/>
      <counter type="CLASS" missed="0" covered="2"/>
    </report>
    """
    rep = py_jacoco.parse_jacoco_xml(agg_xml)
    assert len(rep.packages) == 2
    assert rep.line_coverage_pct == pytest.approx(90.0)
    assert rep.instruction_coverage_pct == pytest.approx(95.0)


def test_scoverage_xml_parsing_and_merge_with_jacoco() -> None:
    scov = py_jacoco.parse_scoverage_xml(SCOVERAGE_XML)
    assert scov.source_format == "scoverage_xml"
    # 8 non-ignored statements (1 ignored skipped): 6 invoked, 2 missed
    assert scov.instruction_counter.covered == 6
    assert scov.instruction_counter.missed == 2
    assert scov.instruction_coverage_pct == pytest.approx(75.0)
    # 3 branch statements: 2 invoked, 1 missed
    assert scov.branch_counter.covered == 2
    assert scov.branch_counter.missed == 1
    assert scov.line_counter.covered == 6
    assert scov.line_counter.missed == 2
    assert scov.class_counter.covered == 2
    assert scov.class_counter.missed == 0

    # Merge Java JaCoCo + Scala Scoverage seamlessly
    java_rep = py_jacoco.parse_jacoco_xml(SEMVER4J_XML)
    merged = py_jacoco.merge_reports([java_rep, scov], name="polyglot-jvm")
    assert merged.instruction_counter.covered == java_rep.instruction_counter.covered + 6
    assert merged.instruction_counter.missed == java_rep.instruction_counter.missed + 2
    assert merged.branch_counter.covered == java_rep.branch_counter.covered + 2
    assert merged.branch_counter.missed == java_rep.branch_counter.missed + 1
    assert merged.line_counter.covered == java_rep.line_counter.covered + 6
    assert merged.line_counter.missed == java_rep.line_counter.missed + 2


def test_overlapping_report_merge_unions_lines() -> None:
    xml_a = """<report name="unit">
      <package name="com/example">
        <class name="com/example/Calc" sourcefilename="Calc.java">
          <method name="add" desc="(II)I" line="10">
            <counter type="INSTRUCTION" missed="5" covered="5"/>
            <counter type="LINE" missed="1" covered="1"/>
            <counter type="METHOD" missed="0" covered="1"/>
          </method>
          <counter type="INSTRUCTION" missed="5" covered="5"/>
          <counter type="LINE" missed="1" covered="1"/>
          <counter type="METHOD" missed="0" covered="1"/>
          <counter type="CLASS" missed="0" covered="1"/>
        </class>
        <sourcefile name="Calc.java">
          <line nr="10" mi="0" ci="5" mb="0" cb="0"/>
          <line nr="11" mi="5" ci="0" mb="0" cb="0"/>
          <counter type="LINE" missed="1" covered="1"/>
        </sourcefile>
      </package>
    </report>"""
    xml_b = """<report name="integration">
      <package name="com/example">
        <class name="com/example/Calc" sourcefilename="Calc.java">
          <method name="add" desc="(II)I" line="10">
            <counter type="INSTRUCTION" missed="0" covered="10"/>
            <counter type="LINE" missed="0" covered="2"/>
            <counter type="METHOD" missed="0" covered="1"/>
          </method>
          <counter type="INSTRUCTION" missed="0" covered="10"/>
          <counter type="LINE" missed="0" covered="2"/>
          <counter type="METHOD" missed="0" covered="1"/>
          <counter type="CLASS" missed="0" covered="1"/>
        </class>
        <sourcefile name="Calc.java">
          <line nr="10" mi="5" ci="0" mb="0" cb="0"/>
          <line nr="11" mi="0" ci="5" mb="0" cb="0"/>
          <counter type="LINE" missed="1" covered="1"/>
        </sourcefile>
      </package>
    </report>"""
    merged = py_jacoco.merge_reports(
        [py_jacoco.parse_jacoco_xml(xml_a), py_jacoco.parse_jacoco_xml(xml_b)]
    )
    sf = merged.packages[0].sourcefiles[0]
    assert sf.counters["LINE"].covered == 2
    assert sf.counters["LINE"].missed == 0


def test_check_rules_across_all_levels() -> None:
    report = py_jacoco.parse_jacoco_xml(SEMVER4J_XML)

    passing = py_jacoco.check_rules(
        report,
        [
            py_jacoco.CheckRule(element="BUNDLE", counter="LINE", value="COVEREDRATIO", minimum=0.95),
            py_jacoco.CheckRule(element="BUNDLE", counter="BRANCH", value="COVEREDRATIO", minimum=0.90),
            py_jacoco.CheckRule(element="BUNDLE", counter="CLASS", value="MISSEDCOUNT", maximum=0),
            py_jacoco.CheckRule(
                element="PACKAGE",
                counter="INSTRUCTION",
                value="COVEREDRATIO",
                minimum=0.90,
                includes=("org/semver4j/*",),
            ),
        ],
    )
    assert passing.passed
    assert len(passing.violations) == 0

    failing = py_jacoco.check_rules(
        report,
        [
            py_jacoco.CheckRule(element="BUNDLE", counter="LINE", value="COVEREDRATIO", minimum=0.99),
            py_jacoco.CheckRule(element="SOURCEFILE", counter="LINE", value="MISSEDCOUNT", maximum=2),
            py_jacoco.CheckRule(element="METHOD", counter="INSTRUCTION", value="COVEREDRATIO", minimum=1.0),
        ],
    )
    assert not failing.passed
    assert len(failing.violations) >= 3

    parsed_rule = py_jacoco.parse_check_rule(
        "PACKAGE:BRANCH:COVEREDRATIO:min=0.75:include=org/semver4j/*:exclude=org/semver4j/range"
    )
    assert parsed_rule.element == "PACKAGE"
    assert parsed_rule.counter == "BRANCH"
    assert parsed_rule.minimum == 0.75
    assert parsed_rule.includes == ("org/semver4j/*",)
    assert parsed_rule.excludes == ("org/semver4j/range",)
