"""Full Java, Kotlin, and Scala import, package, and transitive reachability resolver.

Zero arbitrary ``[:12]`` caps; handles:
- Multi-module ``submod/src/main/{java,kotlin,scala,java\\d+}/`` source roots
- ``import pkg.Class;``, ``import static pkg.Class.member;``, ``import static pkg.Class.*;``
- Inner class imports (``import pkg.Outer.Inner;`` -> ``Outer.java``)
- Wildcard imports (``import pkg.*;`` / Scala ``import pkg._`` / Scala ``import pkg.{A, B => C, _}``)
- Same-package implicit visibility (``src/test/.../pkg/`` -> ``src/main/.../pkg/`` incl. MR-JAR ``java11/``)
- Depth-2 transitive production-to-production reachability
- ``META-INF/services/*`` SPI harness registration reachability
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import PurePosixPath

from py_jacoco.models import ReachabilityLevel

_PACKAGE_RE = re.compile(r"^\s*package\s+([A-Za-z_][A-Za-z0-9_.]*)\s*;?", re.MULTILINE)
_IMPORT_LINE_RE = re.compile(
    r"^\s*import\s+(static\s+)?([^\r\n;]+?)\s*;?\s*$",
    re.MULTILINE,
)
_TOP_LEVEL_DECL_RE = re.compile(
    r"^\s*(?:public|protected|private|internal|sealed|abstract|final|static|open|data|value|case|implicit|\s)*"
    r"(?:class|interface|enum|record|object|trait|@interface)\s+([A-Za-z_][A-Za-z0-9_]*)\b",
    re.MULTILINE,
)


@dataclass(frozen=True, slots=True)
class ParsedJvmImports:
    """Extracted package, explicit imports, and wildcard packages from a JVM source file."""

    package_dotted: str
    explicit_targets: tuple[str, ...]
    wildcard_packages: tuple[str, ...]
    declared_types: tuple[str, ...]


def parse_jvm_imports(text: str, *, fallback_package: str = "", stem: str = "") -> ParsedJvmImports:
    """Parse package declaration, explicit/static/inner/wildcard imports, and top-level types."""
    pkg_match = _PACKAGE_RE.search(text)
    pkg_dotted = pkg_match.group(1) if pkg_match else fallback_package.replace("/", ".")

    explicit: list[str] = []
    seen_explicit: set[str] = set()
    wildcards: list[str] = []
    seen_wildcards: set[str] = set()

    for match in _IMPORT_LINE_RE.finditer(text):
        is_static = bool(match.group(1))
        raw = match.group(2).split("//", 1)[0].strip()
        if not raw:
            continue

        # Kotlin alias: `import foo.Bar as Baz`
        if " as " in raw and "{" not in raw:
            raw = raw.split(" as ", 1)[0].strip()

        # Scala grouped imports: `import foo.bar.{Baz, Qux => Q, _}`
        if "{" in raw and "}" in raw:
            prefix, rest = raw.split("{", 1)
            prefix = prefix.rstrip(". ").strip()
            inner = rest.split("}", 1)[0]
            for item in inner.split(","):
                tok = item.strip()
                if not tok:
                    continue
                if "=>" in tok:
                    tok = tok.split("=>", 1)[0].strip()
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

        # Wildcard import (`import pkg.*;`, `import pkg._`, `import static pkg.Cls.*;`)
        if raw.endswith((".*", "._")):
            target = raw[:-2].strip()
            if not target:
                continue
            if is_static:
                # `import static pkg.Outer.Inner.*;` -> class target `pkg.Outer.Inner`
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
    for m in _TOP_LEVEL_DECL_RE.finditer(text):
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


def _resolve_fqn_to_prod_files(
    fqn: str,
    fqn_to_files: dict[str, list[str]],
) -> list[str]:
    """Resolve an imported FQN (including inner classes like ``pkg.Outer.Inner``) to prod files."""
    hits = fqn_to_files.get(fqn)
    if hits:
        return hits
    # Walk up enclosing outer classes: `pkg.Outer.Inner.Nested` -> `pkg.Outer.Inner` -> `pkg.Outer`
    parts = fqn.split(".")
    for cut in range(len(parts) - 1, 1, -1):
        prefix = ".".join(parts[:cut])
        hits = fqn_to_files.get(prefix)
        if hits:
            return hits
    return []


def compute_jvm_reachability(
    *,
    prod_files: dict[str, str],
    prod_packages: dict[str, str],
    test_files: dict[str, str],
    test_packages: dict[str, str],
    spi_registrations: tuple[str, ...] = (),
    has_blackbox_harness: bool = False,
) -> ReachabilityResult:
    """Compute exact JVM test-to-production reachability with zero arbitrary caps."""
    # 1. Index production files by FQN and by dotted package
    fqn_to_files: dict[str, list[str]] = defaultdict(list)
    pkg_to_files: dict[str, list[str]] = defaultdict(list)
    prod_parsed: dict[str, ParsedJvmImports] = {}

    for rel_path, content in prod_files.items():
        stem = PurePosixPath(rel_path).stem
        fallback_pkg = prod_packages.get(rel_path, "")
        parsed = parse_jvm_imports(content, fallback_package=fallback_pkg, stem=stem)
        prod_parsed[rel_path] = parsed
        pkg = parsed.package_dotted
        if pkg:
            pkg_to_files[pkg].append(rel_path)
            for tname in parsed.declared_types:
                fqn = f"{pkg}.{tname}"
                if rel_path not in fqn_to_files[fqn]:
                    fqn_to_files[fqn].append(rel_path)
        else:
            for tname in parsed.declared_types:
                if rel_path not in fqn_to_files[tname]:
                    fqn_to_files[tname].append(rel_path)

    # 2. Link every executable test file to production files (NO [:12] cap!)
    direct_tests: dict[str, set[str]] = defaultdict(set)
    wildcard_tests: dict[str, set[str]] = defaultdict(set)
    same_pkg_tests: dict[str, set[str]] = defaultdict(set)

    direct_edges = 0
    wildcard_edges = 0
    same_pkg_edges = 0

    for test_path, content in test_files.items():
        stem = PurePosixPath(test_path).stem
        fallback_pkg = test_packages.get(test_path, "")
        parsed = parse_jvm_imports(content, fallback_package=fallback_pkg, stem=stem)

        # Direct & static & inner-class imports
        linked_direct_for_test: set[str] = set()
        for target in parsed.explicit_targets:
            for prod_rel in _resolve_fqn_to_prod_files(target, fqn_to_files):
                if prod_rel not in linked_direct_for_test:
                    linked_direct_for_test.add(prod_rel)
                    direct_tests[prod_rel].add(test_path)
                    direct_edges += 1

        # Wildcard imports (`import pkg.*;` / `import pkg._`)
        for wpkg in parsed.wildcard_packages:
            for prod_rel in pkg_to_files.get(wpkg, ()):
                if prod_rel not in linked_direct_for_test and test_path not in wildcard_tests[prod_rel]:
                    wildcard_tests[prod_rel].add(test_path)
                    wildcard_edges += 1

        # Same-package implicit visibility (test in `pkg` can access all classes in `pkg`)
        if parsed.package_dotted:
            for prod_rel in pkg_to_files.get(parsed.package_dotted, ()):
                if (
                    prod_rel not in linked_direct_for_test
                    and test_path not in wildcard_tests[prod_rel]
                    and test_path not in same_pkg_tests[prod_rel]
                ):
                    same_pkg_tests[prod_rel].add(test_path)
                    same_pkg_edges += 1

    # 3. Build prod -> prod import adjacency for depth-2 transitive reachability
    prod_adj: dict[str, set[str]] = defaultdict(set)
    for src_rel, parsed in prod_parsed.items():
        for target in parsed.explicit_targets:
            for dst_rel in _resolve_fqn_to_prod_files(target, fqn_to_files):
                if dst_rel != src_rel:
                    prod_adj[src_rel].add(dst_rel)
        for wpkg in parsed.wildcard_packages:
            for dst_rel in pkg_to_files.get(wpkg, ()):
                if dst_rel != src_rel:
                    prod_adj[src_rel].add(dst_rel)

    directly_reached: set[str] = set(direct_tests) | set(wildcard_tests) | set(same_pkg_tests)
    transitive_reached: set[str] = set()
    frontier = set(directly_reached)
    for _depth in range(2):
        next_frontier: set[str] = set()
        for node in frontier:
            for nbr in prod_adj.get(node, ()):
                if nbr not in directly_reached and nbr not in transitive_reached:
                    transitive_reached.add(nbr)
                    next_frontier.add(nbr)
        if not next_frontier:
            break
        frontier = next_frontier

    # 4. SPI registrations (`META-INF/services/*`)
    spi_reached: set[str] = set()
    for spi_fqn in spi_registrations:
        for prod_rel in _resolve_fqn_to_prod_files(spi_fqn, fqn_to_files):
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
    )
