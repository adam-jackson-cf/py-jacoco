"""Full Java, Kotlin, Scala, and Groovy import, package, and transitive reachability resolver.

Zero arbitrary ``[:12]`` caps; handles:
- Comment and string-literal stripping across Java, Kotlin, Scala, and Groovy before matching
- Multi-module ``submod/src/main/{java,kotlin,scala,groovy,java\\d+}/`` source roots
- ``import pkg.Class;``, ``import static pkg.Class.member;``, ``import static pkg.Class.*;``
- Nested/inner class imports (``import pkg.Outer.Inner;`` -> ``Outer.java``)
- Wildcard imports (``import pkg.*;`` / Scala ``import pkg._`` / Scala ``import pkg.{A, B => C, _}``)
- Symbol-matched same-package and wildcard references (preventing unrelated same-package FPs)
- Depth-2 transitive production-to-production reachability
- ``META-INF/services/*`` SPI harness registration reachability
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath

from py_jacoco.classifier import extract_module_and_source_subpath, package_from_subpath
from py_jacoco.jvm_strip import language_hint_from_path, strip_jvm_comments_and_strings
from py_jacoco.models import ReachabilityLevel

_PACKAGE_RE = re.compile(r"^\s*package\s+([A-Za-z_][A-Za-z0-9_.]*)\s*;?", re.MULTILINE)
# Matches single-line imports, semicolon-separated inline imports, AND multiline Scala grouped imports
_IMPORT_STMT_RE = re.compile(
    r"(?:^|;)\s*import\s+(static\s+)?([^\r\n;{]+(?:\{[^}]*\})?[^\r\n;]*?)\s*(?:;|$)",
    re.MULTILINE,
)
_TYPE_DECL_RE = re.compile(
    r"^\s*(?:public|protected|private|internal|sealed|abstract|final|static|open|data|value|case|implicit|non-sealed|annotation|inner|\s)*"
    r"(?:class|interface|enum|record|object|trait|@interface)\s+([A-Za-z_][A-Za-z0-9_]*)\b",
    re.MULTILINE,
)
_IDENT_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*\b")
_TEST_STEM_SUFFIXES: tuple[str, ...] = (
    "integrationtests",
    "integrationtest",
    "functionaltests",
    "functionaltest",
    "tests",
    "test",
    "specs",
    "spec",
    "suite",
    "itcase",
    "it",
)


@dataclass(frozen=True, slots=True)
class ParsedJvmImports:
    """Extracted package, explicit imports, wildcard packages, and declared types from a JVM source file."""

    package_dotted: str
    explicit_targets: tuple[str, ...]
    wildcard_packages: tuple[str, ...]
    declared_types: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ReachabilityEdge:
    """Single directed test-to-production reachability link."""

    prod_path: str
    test_path: str
    reason: ReachabilityLevel


def _normalize_test_stem(rel_path: str) -> str:
    stem = PurePosixPath(rel_path).stem.lower()
    for suffix in _TEST_STEM_SUFFIXES:
        if stem.endswith(suffix) and len(stem) > len(suffix):
            return stem[: -len(suffix)].rstrip("_-")
    if stem.startswith("test") and len(stem) > 4:
        return stem[4:].lstrip("_-")
    return stem


def _fallback_package_for_path(rel_path: str, explicit_packages: Mapping[str, str] | None) -> str:
    if explicit_packages is not None and rel_path in explicit_packages:
        return explicit_packages[rel_path]
    _mod, _scope, subpath = extract_module_and_source_subpath(rel_path.replace("\\", "/"))
    return package_from_subpath(subpath)


def parse_jvm_imports(
    text: str,
    *,
    fallback_package: str = "",
    stem: str = "",
    language: str = "java",
    rel_path: str | None = None,
    strip_comments: bool = True,
) -> ParsedJvmImports:
    """Parse package declaration, explicit/static/inner/wildcard imports, and declared types.

    Strips Java/Kotlin/Scala/Groovy comments and string literals before scanning when
    ``strip_comments=True`` (the default).
    """
    lang = language_hint_from_path(rel_path) if rel_path is not None else language.lower()
    source = (
        strip_jvm_comments_and_strings(text, language=lang)
        if strip_comments
        else text.lstrip("\ufeff")
    )

    pkg_match = _PACKAGE_RE.search(source)
    pkg_dotted = pkg_match.group(1) if pkg_match else fallback_package.replace("/", ".")

    explicit: list[str] = []
    seen_explicit: set[str] = set()
    wildcards: list[str] = []
    seen_wildcards: set[str] = set()

    for match in _IMPORT_STMT_RE.finditer(source):
        is_static = bool(match.group(1))
        raw = match.group(2).strip()
        if not raw:
            continue

        # Kotlin / Groovy alias: `import foo.Bar as Baz`
        if " as " in raw and "{" not in raw:
            raw = raw.split(" as ", 1)[0].strip()

        # Scala grouped imports (single-line or multiline): `import foo.bar.{Baz, Qux => Q, _}`
        if "{" in raw and "}" in raw:
            prefix, rest = raw.split("{", 1)
            prefix = re.sub(r"\s+", "", prefix).rstrip(".")
            inner = rest.split("}", 1)[0]
            for item in inner.split(","):
                tok = item.strip()
                if not tok:
                    continue
                if "=>" in tok:
                    tok = tok.split("=>", 1)[0].strip()
                elif " as " in tok:
                    tok = tok.split(" as ", 1)[0].strip()
                if tok in {"_", "*"}:
                    if prefix and prefix not in seen_wildcards:
                        seen_wildcards.add(prefix)
                        wildcards.append(prefix)
                elif prefix:
                    fqn = f"{prefix}.{tok}"
                    if fqn not in seen_explicit:
                        seen_explicit.add(fqn)
                        explicit.append(fqn)
            continue

        # Collapse any internal whitespace around dots (e.g. `foo . Bar`)
        raw = re.sub(r"\s+", "", raw)

        # Wildcard import (`import pkg.*;`, `import pkg._`, `import static pkg.Cls.*;`)
        if raw.endswith((".*", "._")):
            target = raw[:-2].strip()
            if not target:
                continue
            if is_static:
                if target not in seen_explicit:
                    seen_explicit.add(target)
                    explicit.append(target)
            else:
                if target not in seen_wildcards:
                    seen_wildcards.add(target)
                    wildcards.append(target)
            continue

        if is_static:
            # `import static pkg.Class.MEMBER;` -> enclosing class `pkg.Class`
            if "." in raw:
                cls_target = raw.rsplit(".", 1)[0]
                if cls_target and cls_target not in seen_explicit:
                    seen_explicit.add(cls_target)
                    explicit.append(cls_target)
            continue

        if raw not in seen_explicit:
            seen_explicit.add(raw)
            explicit.append(raw)

    declared: list[str] = []
    seen_decl: set[str] = set()
    if stem:
        seen_decl.add(stem)
        declared.append(stem)
        if lang == "kotlin" and not stem.endswith("Kt"):
            kt_facade = f"{stem}Kt"
            seen_decl.add(kt_facade)
            declared.append(kt_facade)
    for m in _TYPE_DECL_RE.finditer(source):
        tname = m.group(1)
        if tname not in seen_decl:
            seen_decl.add(tname)
            declared.append(tname)

    return ParsedJvmImports(
        package_dotted=pkg_dotted,
        explicit_targets=tuple(explicit),
        wildcard_packages=tuple(wildcards),
        declared_types=tuple(declared),
    )


@dataclass(frozen=True, slots=True)
class ReachabilityResult:
    """Computed JVM reachability per production file."""

    level_by_file: dict[str, ReachabilityLevel]
    linked_tests_by_file: dict[str, tuple[str, ...]]
    reasons_by_file: dict[str, tuple[str, ...]]
    total_direct_import_edges: int
    total_wildcard_import_edges: int
    total_same_package_edges: int
    edges: tuple[ReachabilityEdge, ...] = ()
    transitive_depth_limit: int | None = None
    transitive_depth_truncated: bool = False
    transitive_truncated_files: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


def _resolve_fqn_to_prod_files(
    fqn: str,
    fqn_to_files: Mapping[str, list[str]],
    default_pkg_to_files: Mapping[str, list[str]],
) -> list[str]:
    """Resolve an imported FQN (including nested types like ``pkg.Outer.Inner``) to prod files."""
    fqn_l = fqn.lower()
    hits = fqn_to_files.get(fqn_l)
    if hits:
        return hits
    # Walk up enclosing outer classes: `pkg.Outer.Inner.Nested` -> `pkg.Outer.Inner` -> `pkg.Outer`
    parts = fqn_l.split(".")
    for cut in range(len(parts) - 1, 1, -1):
        prefix = ".".join(parts[:cut])
        hits = fqn_to_files.get(prefix)
        if hits:
            return hits
    if parts:
        default_hits = default_pkg_to_files.get(parts[0])
        if default_hits:
            return default_hits
    return []


def _matches_prod_symbols(
    prod_symbols: tuple[str, ...],
    test_idents: set[str],
    norm_test_stem: str,
) -> bool:
    for sym in prod_symbols:
        if not sym:
            continue
        if sym in test_idents:
            return True
        if norm_test_stem and sym.lower() == norm_test_stem:
            return True
    return False


def compute_jvm_reachability(
    *,
    prod_files: Mapping[str, str],
    prod_packages: Mapping[str, str] | None = None,
    test_files: Mapping[str, str],
    test_packages: Mapping[str, str] | None = None,
    spi_registrations: Sequence[str] = (),
    has_blackbox_harness: bool = False,
    require_symbol_match: bool = True,
    max_transitive_depth: int | None = 2,
) -> ReachabilityResult:
    """Compute exact JVM test-to-production reachability with zero arbitrary caps.

    Strips Java/Kotlin/Scala/Groovy comments and string literals before matching imports,
    declared types, and symbol references. When ``require_symbol_match=True`` (the default),
    wildcard-imported and same-package production files are linked to a test only when the
    stripped test source references one of the production file's declared types (or matches
    its normalized test stem), avoiding false-positive links across unrelated sibling files.

    ``max_transitive_depth`` controls prod-to-prod transitive traversal (default ``2``; pass
    ``None`` for unbounded full transitive closure). When traversal stops at a finite depth
    with deeper reachable files remaining, ``transitive_depth_truncated=True``,
    ``transitive_truncated_files``, and ``warnings`` report the cutoff explicitly.
    """
    if max_transitive_depth is not None and max_transitive_depth < 0:
        raise ValueError(f"max_transitive_depth must be non-negative or None, got {max_transitive_depth}")
    # 1. Strip & index production files by case-folded FQN and package
    fqn_to_files: dict[str, list[str]] = defaultdict(list)
    default_pkg_to_files: dict[str, list[str]] = defaultdict(list)
    pkg_to_files: dict[str, list[str]] = defaultdict(list)
    prod_parsed: dict[str, ParsedJvmImports] = {}
    prod_stripped: dict[str, str] = {}

    for rel_path, content in prod_files.items():
        stem = PurePosixPath(rel_path).stem
        fallback_pkg = _fallback_package_for_path(rel_path, prod_packages)
        stripped = strip_jvm_comments_and_strings(content, rel_path=rel_path)
        prod_stripped[rel_path] = stripped
        parsed = parse_jvm_imports(
            stripped,
            fallback_package=fallback_pkg,
            stem=stem,
            rel_path=rel_path,
            strip_comments=False,
        )
        prod_parsed[rel_path] = parsed
        pkg_l = parsed.package_dotted.lower()
        if pkg_l:
            pkg_to_files[pkg_l].append(rel_path)
            for tname in parsed.declared_types:
                fqn_l = f"{pkg_l}.{tname}".lower()
                if rel_path not in fqn_to_files[fqn_l]:
                    fqn_to_files[fqn_l].append(rel_path)
        else:
            for tname in parsed.declared_types:
                t_l = tname.lower()
                if rel_path not in default_pkg_to_files[t_l]:
                    default_pkg_to_files[t_l].append(rel_path)

    # 2. Link every executable test file to production files (NO [:12] cap!)
    direct_tests: dict[str, set[str]] = defaultdict(set)
    wildcard_tests: dict[str, set[str]] = defaultdict(set)
    same_pkg_tests: dict[str, set[str]] = defaultdict(set)
    edges: list[ReachabilityEdge] = []

    direct_edges = 0
    wildcard_edges = 0
    same_pkg_edges = 0

    for test_path, content in test_files.items():
        stem = PurePosixPath(test_path).stem
        fallback_pkg = _fallback_package_for_path(test_path, test_packages)
        stripped = strip_jvm_comments_and_strings(content, rel_path=test_path)
        parsed = parse_jvm_imports(
            stripped,
            fallback_package=fallback_pkg,
            stem=stem,
            rel_path=test_path,
            strip_comments=False,
        )

        # Direct, static, and nested-type imports (`import pkg.Outer.Inner;`)
        linked_direct_for_test: set[str] = set()
        for target in parsed.explicit_targets:
            for prod_rel in _resolve_fqn_to_prod_files(target, fqn_to_files, default_pkg_to_files):
                if prod_rel not in linked_direct_for_test:
                    linked_direct_for_test.add(prod_rel)
                    direct_tests[prod_rel].add(test_path)
                    edges.append(ReachabilityEdge(prod_rel, test_path, "direct_import"))
                    direct_edges += 1

        # Compute identifier set once if wildcard or same-package candidates exist
        test_idents: set[str] | None = None
        norm_stem = _normalize_test_stem(test_path)

        def _get_test_idents(src: str = stripped) -> set[str]:
            nonlocal test_idents
            if test_idents is None:
                test_idents = set(_IDENT_RE.findall(src))
            return test_idents

        # Wildcard imports (`import pkg.*;` / `import pkg._`)
        for wpkg in parsed.wildcard_packages:
            for prod_rel in pkg_to_files.get(wpkg.lower(), ()):
                if prod_rel in linked_direct_for_test or test_path in wildcard_tests.get(prod_rel, ()):
                    continue
                if require_symbol_match and not _matches_prod_symbols(
                    prod_parsed[prod_rel].declared_types,
                    _get_test_idents(),
                    norm_stem,
                ):
                    continue
                wildcard_tests[prod_rel].add(test_path)
                edges.append(ReachabilityEdge(prod_rel, test_path, "wildcard_import"))
                wildcard_edges += 1

        # Same-package visibility (test in `pkg` referencing production types in `pkg`)
        pkg_l = parsed.package_dotted.lower()
        if pkg_l:
            for prod_rel in pkg_to_files.get(pkg_l, ()):
                if (
                    prod_rel in linked_direct_for_test
                    or test_path in wildcard_tests.get(prod_rel, ())
                    or test_path in same_pkg_tests.get(prod_rel, ())
                ):
                    continue
                if require_symbol_match and not _matches_prod_symbols(
                    prod_parsed[prod_rel].declared_types,
                    _get_test_idents(),
                    norm_stem,
                ):
                    continue
                same_pkg_tests[prod_rel].add(test_path)
                edges.append(ReachabilityEdge(prod_rel, test_path, "same_package"))
                same_pkg_edges += 1

    # 3. Build prod -> prod import/same-package adjacency for depth-2 transitive reachability
    prod_adj: dict[str, set[str]] = defaultdict(set)
    for src_rel, parsed in prod_parsed.items():
        for target in parsed.explicit_targets:
            for dst_rel in _resolve_fqn_to_prod_files(target, fqn_to_files, default_pkg_to_files):
                if dst_rel != src_rel:
                    prod_adj[src_rel].add(dst_rel)

        src_idents: set[str] | None = None

        def _get_src_idents(src_path: str = src_rel) -> set[str]:
            nonlocal src_idents
            if src_idents is None:
                src_idents = set(_IDENT_RE.findall(prod_stripped[src_path]))
            return src_idents

        candidate_pkgs = {wpkg.lower() for wpkg in parsed.wildcard_packages if wpkg}
        if parsed.package_dotted:
            candidate_pkgs.add(parsed.package_dotted.lower())
        for cpkg in candidate_pkgs:
            for dst_rel in pkg_to_files.get(cpkg, ()):
                if dst_rel == src_rel or dst_rel in prod_adj.get(src_rel, ()):
                    continue
                if require_symbol_match and not _matches_prod_symbols(
                    prod_parsed[dst_rel].declared_types,
                    _get_src_idents(),
                    "",
                ):
                    continue
                prod_adj[src_rel].add(dst_rel)

    directly_reached: set[str] = (
        {p for p, ts in direct_tests.items() if ts}
        | {p for p, ts in wildcard_tests.items() if ts}
        | {p for p, ts in same_pkg_tests.items() if ts}
    )
    transitive_reached: set[str] = set()
    frontier = set(directly_reached)
    depth_steps = 0
    while frontier and (max_transitive_depth is None or depth_steps < max_transitive_depth):
        next_frontier: set[str] = set()
        for node in frontier:
            for nbr in prod_adj.get(node, ()):
                if nbr not in directly_reached and nbr not in transitive_reached:
                    transitive_reached.add(nbr)
                    next_frontier.add(nbr)
        frontier = next_frontier
        depth_steps += 1

    truncated_files: list[str] = []
    reach_warnings: list[str] = []
    if max_transitive_depth is not None and frontier:
        cutoff_set: set[str] = set()
        for node in frontier:
            for nbr in prod_adj.get(node, ()):
                if nbr not in directly_reached and nbr not in transitive_reached:
                    cutoff_set.add(nbr)
        if cutoff_set:
            truncated_files = sorted(cutoff_set)
            sample = ", ".join(truncated_files[:5])
            suffix = f" (+{len(truncated_files) - 5} more)" if len(truncated_files) > 5 else ""
            reach_warnings.append(
                f"Transitive JVM reachability stopped at depth {max_transitive_depth}; "
                f"{len(truncated_files)} deeper reachable production file(s) were not traversed "
                f"({sample}{suffix}). Pass max_transitive_depth=None for unbounded traversal."
            )

    # 4. SPI registrations (`META-INF/services/*`)
    spi_reached: set[str] = set()
    for spi_fqn in spi_registrations:
        for prod_rel in _resolve_fqn_to_prod_files(spi_fqn, fqn_to_files, default_pkg_to_files):
            spi_reached.add(prod_rel)

    # 5. Assign final reachability level and reasons per production file
    level_by_file: dict[str, ReachabilityLevel] = {}
    linked_tests_by_file: dict[str, tuple[str, ...]] = {}
    reasons_by_file: dict[str, tuple[str, ...]] = {}

    for prod_rel in prod_files:
        d_tests = direct_tests.get(prod_rel, set())
        w_tests = wildcard_tests.get(prod_rel, set())
        s_tests = same_pkg_tests.get(prod_rel, set())
        all_tests = sorted(d_tests | w_tests | s_tests)
        linked_tests_by_file[prod_rel] = tuple(all_tests)

        reasons: list[str] = []
        if d_tests:
            reasons.append("direct_import")
        if w_tests:
            reasons.append("wildcard_import")
        if s_tests:
            reasons.append("same_package")
        if prod_rel in transitive_reached:
            reasons.append("transitive_import")
        if prod_rel in spi_reached:
            reasons.append("spi_registration")

        if d_tests:
            level: ReachabilityLevel = "direct_import"
        elif w_tests:
            level = "wildcard_import"
        elif s_tests:
            level = "same_package"
        elif prod_rel in transitive_reached:
            level = "transitive_import"
        elif prod_rel in spi_reached:
            level = "spi_harness"
        elif has_blackbox_harness:
            level = "integration_harness"
            reasons.append("repo_blackbox_harness")
        else:
            level = "unreached"

        level_by_file[prod_rel] = level
        reasons_by_file[prod_rel] = tuple(reasons)

    return ReachabilityResult(
        level_by_file=level_by_file,
        linked_tests_by_file=linked_tests_by_file,
        reasons_by_file=reasons_by_file,
        total_direct_import_edges=direct_edges,
        total_wildcard_import_edges=wildcard_edges,
        total_same_package_edges=same_pkg_edges,
        edges=tuple(edges),
        transitive_depth_limit=max_transitive_depth,
        transitive_depth_truncated=bool(truncated_files),
        transitive_truncated_files=tuple(truncated_files),
        warnings=tuple(reach_warnings),
    )
