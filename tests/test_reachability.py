"""Conceptual and property tests for JVM comment/string stripping and static reachability."""

from __future__ import annotations

from pathlib import Path

import pytest

import py_jacoco
from py_jacoco import (
    compute_jvm_reachability,
    parse_jvm_imports,
    strip_jvm_comments_and_strings,
)


@pytest.mark.parametrize(
    ("language", "source"),
    [
        (
            "java",
            'package com.acme;\n'
            '// import com.acme.FakeLine;\n'
            '/* import com.acme.FakeBlock;\n'
            '   FakeBlock x = new FakeBlock(); */\n'
            'import com.acme.Real;\n'
            'class T {\n'
            '  String s = "import com.acme.FakeStr; FakeStr";\n'
            '  String tb = """\n'
            '    import com.acme.FakeTextBlock;\n'
            '    FakeTextBlock\n'
            '  """;\n'
            '  char c = \'x\';\n'
            '  Real r = new Real();\n'
            '}\n',
        ),
        (
            "kotlin",
            'package com.acme\n'
            '/* outer /* nested */ import com.acme.FakeNested\n'
            '   FakeNested() */\n'
            'import com.acme.Real\n'
            'class T {\n'
            '  fun `handles // and /* in backtick name`() {\n'
            '    val raw = """\n'
            '      import com.acme.FakeRaw\n'
            '      FakeRaw\n'
            '    """\n'
            '    val interp = "FakeStr ${Real.create()}"\n'
            '  }\n'
            '}\n',
        ),
        (
            "scala",
            'package com.acme\n'
            '/* outer /* nested */ import com.acme.FakeNested */\n'
            'import com.acme.{\n'
            '  Real,\n'
            '  Helper => H\n'
            '}\n'
            'class T {\n'
            '  val sym = \'mySymbol\n'
            '  val plain = "FakeStr"\n'
            '  val raw = """import com.acme.FakeRaw\nFakeRaw"""\n'
            '  val msg = s"ok ${Real.run()}"\n'
            '}\n',
        ),
        (
            "groovy",
            "package com.acme\n"
            "// import com.acme.FakeLine\n"
            "/* import com.acme.FakeBlock */\n"
            "import com.acme.Real as R\n"
            "class T {\n"
            "  def a = 'import com.acme.FakeSingle; FakeSingle'\n"
            "  def b = '''\n"
            "    import com.acme.FakeTripleSingle\n"
            "    FakeTripleSingle\n"
            "  '''\n"
            '  def c = "FakeDouble ${R.call()}"\n'
            "}\n",
        ),
    ],
)
def test_strip_preserves_newlines_and_removes_comment_and_string_fakes(
    language: str,
    source: str,
) -> None:
    stripped = strip_jvm_comments_and_strings(source, language=language)
    # Property invariant: exact newline count preserved
    assert stripped.count("\n") == source.count("\n")

    parsed = parse_jvm_imports(source, language=language)
    assert "com.acme.Real" in parsed.explicit_targets
    for target in parsed.explicit_targets:
        assert "Fake" not in target
    assert "Fake" not in stripped
    assert "Real" in stripped or "R.call" in stripped


def test_symbol_matched_same_package_excludes_unrelated_and_commented_siblings() -> None:
    prod_files = {
        "src/main/java/com/acme/Alpha.java": "package com.acme; public class Alpha {}\n",
        "src/main/java/com/acme/Beta.java": "package com.acme; public class Beta {}\n",
        "src/main/java/com/acme/UntestedSibling.java": "package com.acme; public class UntestedSibling {}\n",
    }
    test_files = {
        "src/test/java/com/acme/AlphaTest.java": (
            "package com.acme;\n"
            "// UntestedSibling should NOT be linked via comment\n"
            "/* Beta should NOT be linked via block comment */\n"
            "class AlphaTest {\n"
            '  String doc = "UntestedSibling and Beta in string";\n'
            "  void run() { Alpha a = new Alpha(); }\n"
            "}\n"
        ),
    }

    res = compute_jvm_reachability(prod_files=prod_files, test_files=test_files)
    assert res.level_by_file["src/main/java/com/acme/Alpha.java"] == "same_package"
    assert res.linked_tests_by_file["src/main/java/com/acme/Alpha.java"] == (
        "src/test/java/com/acme/AlphaTest.java",
    )
    # Neither Beta nor UntestedSibling may be falsely linked!
    assert res.level_by_file["src/main/java/com/acme/Beta.java"] == "unreached"
    assert res.linked_tests_by_file["src/main/java/com/acme/Beta.java"] == ()
    assert res.level_by_file["src/main/java/com/acme/UntestedSibling.java"] == "unreached"
    assert res.linked_tests_by_file["src/main/java/com/acme/UntestedSibling.java"] == ()
    assert len(res.edges) == 1
    assert res.edges[0] == py_jacoco.ReachabilityEdge(
        prod_path="src/main/java/com/acme/Alpha.java",
        test_path="src/test/java/com/acme/AlphaTest.java",
        reason="same_package",
    )


def test_wildcard_import_matches_only_referenced_symbols() -> None:
    prod_files = {
        "src/main/java/com/acme/model/Order.java": "package com.acme.model; public class Order {}\n",
        "src/main/java/com/acme/model/UnusedModel.java": "package com.acme.model; public class UnusedModel {}\n",
    }
    test_files = {
        "src/test/java/com/acme/service/OrderFlowTest.java": (
            "package com.acme.service;\n"
            "import com.acme.model.*;\n"
            "// UnusedModel mentioned only in comment\n"
            'class OrderFlowTest { String s = "UnusedModel"; Order o = new Order(); }\n'
        ),
    }

    res = compute_jvm_reachability(prod_files=prod_files, test_files=test_files)
    assert res.level_by_file["src/main/java/com/acme/model/Order.java"] == "wildcard_import"
    assert res.level_by_file["src/main/java/com/acme/model/UnusedModel.java"] == "unreached"
    assert res.total_wildcard_import_edges == 1


def test_nested_type_and_static_imports_resolve_to_outer_file() -> None:
    prod_files = {
        "src/main/java/com/acme/Outer.java": (
            "package com.acme;\n"
            "public class Outer {\n"
            "  public static class Inner {\n"
            "    public static class Deep { public static final int X = 1; }\n"
            "  }\n"
            "}\n"
        ),
    }
    test_files = {
        "src/test/java/com/other/NestedTest.java": (
            "package com.other;\n"
            "import com.acme.Outer.Inner;\n"
            "class NestedTest { Inner i; }\n"
        ),
        "src/test/java/com/other/StaticNestedTest.java": (
            "package com.other;\n"
            "import static com.acme.Outer.Inner.Deep.X;\n"
            "class StaticNestedTest { int y = X; }\n"
        ),
    }

    res = compute_jvm_reachability(prod_files=prod_files, test_files=test_files)
    assert res.level_by_file["src/main/java/com/acme/Outer.java"] == "direct_import"
    assert set(res.linked_tests_by_file["src/main/java/com/acme/Outer.java"]) == {
        "src/test/java/com/other/NestedTest.java",
        "src/test/java/com/other/StaticNestedTest.java",
    }


def test_kotlin_scala_groovy_cross_language_reachability() -> None:
    prod_files = {
        "src/main/java/com/acme/OrderService.java": "package com.acme; public class OrderService {}\n",
        "src/main/kotlin/com/acme/StringUtils.kt": "package com.acme\nfun clean(s: String) = s\n",
        "src/main/scala/com/acme/Broker.scala": "package com.acme\nclass Broker\n",
        "src/main/groovy/com/acme/Pricing.groovy": "package com.acme\nclass Pricing {}\n",
        "src/main/java/com/acme/DeadCode.java": "package com.acme; public class DeadCode {}\n",
    }
    test_files = {
        # Java test importing Kotlin top-level facade *Kt
        "src/test/java/com/other/KtInteropTest.java": (
            "package com.other;\n"
            "import static com.acme.StringUtilsKt.clean;\n"
            "class KtInteropTest { void t() { clean(\"x\"); } }\n"
        ),
        # Kotlin test with backtick method name and nested comment
        "src/test/kotlin/com/acme/OrderServiceTest.kt": (
            "package com.acme\n"
            "/* outer /* inner */ DeadCode() */\n"
            "class OrderServiceTest {\n"
            "  fun `creates order // not comment`() { OrderService() }\n"
            "}\n"
        ),
        # Scala test with multiline grouped import
        "src/test/scala/com/other/BrokerSpec.scala": (
            "package com.other\n"
            "import com.acme.{\n"
            "  Broker => B\n"
            "}\n"
            "class BrokerSpec { val b = new B() }\n"
        ),
        # Groovy Spock test with alias and single-quoted fake mention
        "src/test/groovy/com/other/PricingSpec.groovy": (
            "package com.other\n"
            "import com.acme.Pricing as P\n"
            "class PricingSpec extends Specification {\n"
            "  def 'does not link DeadCode'() {\n"
            "    expect: new P() != null\n"
            "  }\n"
            "}\n"
        ),
    }

    res = compute_jvm_reachability(prod_files=prod_files, test_files=test_files)
    assert res.level_by_file["src/main/kotlin/com/acme/StringUtils.kt"] == "direct_import"
    assert res.level_by_file["src/main/java/com/acme/OrderService.java"] == "same_package"
    assert res.level_by_file["src/main/scala/com/acme/Broker.scala"] == "direct_import"
    assert res.level_by_file["src/main/groovy/com/acme/Pricing.groovy"] == "direct_import"
    assert res.level_by_file["src/main/java/com/acme/DeadCode.java"] == "unreached"


def test_property_comment_and_string_injection_invariance() -> None:
    """Injecting arbitrary commented imports or string literals never adds reachability edges."""
    prod_files = {
        "src/main/java/com/acme/Used.java": "package com.acme; public class Used {}\n",
        "src/main/java/com/acme/Unused.java": "package com.acme; public class Unused {}\n",
    }
    base_test = "package com.acme;\nclass UsedTest { Used u = new Used(); }\n"
    noisy_test = (
        "package com.acme;\n"
        "// import com.acme.Unused;\n"
        "/* import com.acme.Unused; Unused u2 = new Unused(); */\n"
        'class UsedTest {\n'
        '  String s1 = "import com.acme.Unused; Unused";\n'
        '  String s2 = """\nimport com.acme.Unused;\nUnused\n""";\n'
        "  Used u = new Used();\n"
        "}\n"
    )
    res_base = compute_jvm_reachability(
        prod_files=prod_files,
        test_files={"src/test/java/com/acme/UsedTest.java": base_test},
    )
    res_noisy = compute_jvm_reachability(
        prod_files=prod_files,
        test_files={"src/test/java/com/acme/UsedTest.java": noisy_test},
    )
    assert res_noisy == res_base


def test_groovy_spock_classified_as_executable_test(tmp_path: Path) -> None:
    proj = tmp_path / "groovy-proj"
    (proj / "src/main/groovy/com/acme").mkdir(parents=True)
    (proj / "src/test/groovy/com/acme").mkdir(parents=True)
    (proj / "src/main/groovy/com/acme/Calc.groovy").write_text(
        "package com.acme\nclass Calc { int add(int a, int b) { a + b } }\n",
        encoding="utf-8",
    )
    (proj / "src/test/groovy/com/acme/CalcSpec.groovy").write_text(
        "package com.acme\n"
        "class CalcSpec extends Specification {\n"
        "  def 'adds numbers'() {\n"
        "    expect: new Calc().add(1, 2) == 3\n"
        "  }\n"
        "}\n",
        encoding="utf-8",
    )
    rep = py_jacoco.analyze_repository(proj)
    assert len(rep.test_files) == 1
    assert rep.test_files[0] == "src/test/groovy/com/acme/CalcSpec.groovy"
    prod = [f for f in rep.files if f.role == "production"]
    assert len(prod) == 1
    assert prod[0].language == "groovy"
    assert prod[0].reachability == "same_package"


def test_transitive_reachability_depth_diagnostics_and_unbounded_mode(tmp_path: Path) -> None:
    # 4-hop chain: Test -> A (direct) -> B (hop 1) -> C (hop 2) -> D (hop 3)
    prod_files = {
        "src/main/java/com/a/A.java": "package com.a;\nimport com.b.B;\npublic class A { B b; }\n",
        "src/main/java/com/b/B.java": "package com.b;\nimport com.c.C;\npublic class B { C c; }\n",
        "src/main/java/com/c/C.java": "package com.c;\nimport com.d.D;\npublic class C { D d; }\n",
        "src/main/java/com/d/D.java": "package com.d;\npublic class D {}\n",
    }
    test_files = {
        "src/test/java/com/t/ATest.java": "package com.t;\nimport com.a.A;\nclass ATest { A a; }\n",
    }

    # Default depth=2 reaches A, B, C and explicitly warns about D being cut off
    bounded = compute_jvm_reachability(prod_files=prod_files, test_files=test_files)
    assert bounded.level_by_file["src/main/java/com/a/A.java"] == "direct_import"
    assert bounded.level_by_file["src/main/java/com/b/B.java"] == "transitive_import"
    assert bounded.level_by_file["src/main/java/com/c/C.java"] == "transitive_import"
    assert bounded.level_by_file["src/main/java/com/d/D.java"] == "unreached"
    assert bounded.transitive_depth_limit == 2
    assert bounded.transitive_depth_truncated is True
    assert bounded.transitive_truncated_files == ("src/main/java/com/d/D.java",)
    assert len(bounded.warnings) == 1
    assert "stopped at depth 2" in bounded.warnings[0]
    assert "D.java" in bounded.warnings[0]

    # Unbounded mode (max_transitive_depth=None) reaches D with zero warnings
    unbounded = compute_jvm_reachability(
        prod_files=prod_files,
        test_files=test_files,
        max_transitive_depth=None,
    )
    assert unbounded.level_by_file["src/main/java/com/d/D.java"] == "transitive_import"
    assert unbounded.transitive_depth_limit is None
    assert unbounded.transitive_depth_truncated is False
    assert unbounded.transitive_truncated_files == ()
    assert unbounded.warnings == ()

    # End-to-end analyze_repository surfaces the transitive depth warning too
    for rel, text in {**prod_files, **test_files}.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(
            text.replace("class ATest", "@org.junit.jupiter.api.Test class ATest"),
            encoding="utf-8",
        )
    rep = py_jacoco.analyze_repository(tmp_path)
    assert any("stopped at depth 2" in w for w in rep.warnings)

    rep_unbounded = py_jacoco.analyze_repository(tmp_path, max_transitive_depth=None)
    assert not any("stopped at depth" in w for w in rep_unbounded.warnings)
    d_rec = next(f for f in rep_unbounded.files if f.rel_path == "src/main/java/com/d/D.java")
    assert d_rec.reachability == "transitive_import"

    with pytest.raises(ValueError, match="max_transitive_depth"):
        compute_jvm_reachability(prod_files=prod_files, test_files=test_files, max_transitive_depth=-1)
