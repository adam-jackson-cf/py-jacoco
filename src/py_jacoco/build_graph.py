"""Multi-module Maven (pom.xml) and Gradle (settings.gradle[.kts]) build graph discovery."""

from __future__ import annotations

import contextlib
import re
from dataclasses import dataclass
from pathlib import Path

from py_jacoco.xml_safety import local_tag, parse_xml_safe

_GRADLE_INCLUDE_RE = re.compile(
    r"""\binclude\s*\(?([^\n;)]+)\)?""",
    re.MULTILINE,
)
_GRADLE_QUOTED_RE = re.compile(r"""['"]([^'"]+)['"]""")
_GRADLE_PROJECT_DIR_RE = re.compile(
    r"""project\(\s*['"]([^'"]+)['"]\s*\)\.projectDir\s*=\s*(?:new\s+File|file)\s*\(\s*(?:rootDir\s*,\s*)?['"]([^'"]+)['"]\s*\)""",
)


@dataclass(frozen=True, slots=True)
class ModuleInfo:
    """Single Maven or Gradle module in a JVM repository."""

    name: str
    rel_dir: str
    build_system: str
    main_source_roots: tuple[str, ...] = ()
    test_source_roots: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class BuildGraph:
    """Discovered Maven/Gradle module layout for a JVM repository."""

    build_systems: tuple[str, ...]
    modules: tuple[ModuleInfo, ...]


def _parse_pom_modules(
    pom_path: Path,
    repo_root: Path,
    visited: set[Path],
    modules: list[ModuleInfo],
) -> None:
    try:
        resolved = pom_path.resolve()
    except OSError:
        return
    if resolved in visited or not resolved.is_file():
        return
    visited.add(resolved)

    try:
        text = resolved.read_text(encoding="utf-8", errors="replace")
        root = parse_xml_safe(text, allow_jacoco_dtd=False)
    except (OSError, ValueError):
        return

    mod_dir = resolved.parent
    try:
        rel_dir = mod_dir.relative_to(repo_root).as_posix()
    except ValueError:
        rel_dir = "."
    if rel_dir == "":
        rel_dir = "."

    artifact_id = ""
    child_modules: list[str] = []
    main_roots: list[str] = []
    test_roots: list[str] = []

    for child in root:
        tag = local_tag(child.tag)
        if tag == "artifactId" and child.text:
            artifact_id = child.text.strip()
        elif tag == "modules":
            for m_el in child:
                if local_tag(m_el.tag) == "module" and m_el.text:
                    m_text = m_el.text.strip()
                    if m_text:
                        child_modules.append(m_text)
        elif tag == "profiles":
            for prof in child:
                if local_tag(prof.tag) != "profile":
                    continue
                for p_child in prof:
                    if local_tag(p_child.tag) == "modules":
                        for m_el in p_child:
                            if local_tag(m_el.tag) == "module" and m_el.text:
                                m_text = m_el.text.strip()
                                if m_text and m_text not in child_modules:
                                    child_modules.append(m_text)
        elif tag == "build":
            for b_child in child:
                b_tag = local_tag(b_child.tag)
                if b_tag == "sourceDirectory" and b_child.text:
                    raw_src = b_child.text.strip().replace("${project.basedir}/", "").replace("${basedir}/", "")
                    if raw_src and not raw_src.startswith("${"):
                        src_path = (mod_dir / raw_src).resolve()
                        if src_path.is_dir():
                            with contextlib.suppress(ValueError):
                                main_roots.append(src_path.relative_to(repo_root).as_posix())
                elif b_tag == "testSourceDirectory" and b_child.text:
                    raw_test = b_child.text.strip().replace("${project.basedir}/", "").replace("${basedir}/", "")
                    if raw_test and not raw_test.startswith("${"):
                        test_path = (mod_dir / raw_test).resolve()
                        if test_path.is_dir():
                            with contextlib.suppress(ValueError):
                                test_roots.append(test_path.relative_to(repo_root).as_posix())

    for sub in ("src/main/java", "src/main/kotlin", "src/main/scala"):
        cand = mod_dir / sub
        if cand.is_dir():
            rel = cand.relative_to(repo_root).as_posix()
            if rel not in main_roots:
                main_roots.append(rel)
    # Multi-Release JAR source directories (e.g. src/main/java11, src/main/java17)
    src_main_dir = mod_dir / "src" / "main"
    if src_main_dir.is_dir():
        for entry in sorted(src_main_dir.iterdir()):
            if entry.is_dir() and re.fullmatch(r"java\d+", entry.name):
                rel = entry.relative_to(repo_root).as_posix()
                if rel not in main_roots:
                    main_roots.append(rel)

    for sub in ("src/test/java", "src/test/kotlin", "src/test/scala"):
        cand = mod_dir / sub
        if cand.is_dir():
            rel = cand.relative_to(repo_root).as_posix()
            if rel not in test_roots:
                test_roots.append(rel)
    src_test_dir = mod_dir / "src" / "test"
    if src_test_dir.is_dir():
        for entry in sorted(src_test_dir.iterdir()):
            if entry.is_dir() and re.fullmatch(r"java\d+", entry.name):
                rel = entry.relative_to(repo_root).as_posix()
                if rel not in test_roots:
                    test_roots.append(rel)

    modules.append(
        ModuleInfo(
            name=artifact_id or (mod_dir.name if rel_dir != "." else repo_root.name),
            rel_dir=rel_dir,
            build_system="maven",
            main_source_roots=tuple(main_roots),
            test_source_roots=tuple(test_roots),
        )
    )

    for child_rel in child_modules:
        child_pom = (mod_dir / child_rel / "pom.xml") if not child_rel.endswith(".xml") else (mod_dir / child_rel)
        if child_pom.is_file():
            _parse_pom_modules(child_pom, repo_root, visited, modules)


def _parse_gradle_settings(settings_path: Path, repo_root: Path) -> list[ModuleInfo]:
    try:
        text = settings_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []

    # Strip line and block comments
    cleaned = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
    cleaned = re.sub(r"//[^\n]*", "", cleaned)

    dir_overrides: dict[str, str] = {}
    for m in _GRADLE_PROJECT_DIR_RE.finditer(cleaned):
        proj_id = m.group(1).lstrip(":")
        dir_overrides[proj_id] = m.group(2).strip("/")

    project_ids: list[str] = []
    seen_ids: set[str] = set()
    for match in _GRADLE_INCLUDE_RE.finditer(cleaned):
        arg_text = match.group(1)
        for qm in _GRADLE_QUOTED_RE.finditer(arg_text):
            raw_id = qm.group(1).strip()
            norm_id = raw_id.lstrip(":")
            if norm_id and norm_id not in seen_ids:
                seen_ids.add(norm_id)
                project_ids.append(norm_id)

    modules: list[ModuleInfo] = []
    # Include root module
    root_main = _discover_standard_roots(repo_root, repo_root, "main")
    root_test = _discover_standard_roots(repo_root, repo_root, "test")
    modules.append(
        ModuleInfo(
            name=repo_root.name,
            rel_dir=".",
            build_system="gradle",
            main_source_roots=tuple(root_main),
            test_source_roots=tuple(root_test),
        )
    )

    for pid in project_ids:
        rel_dir = dir_overrides.get(pid, pid.replace(":", "/"))
        mod_dir = repo_root / rel_dir
        if not mod_dir.is_dir():
            continue
        modules.append(
            ModuleInfo(
                name=pid,
                rel_dir=rel_dir,
                build_system="gradle",
                main_source_roots=tuple(_discover_standard_roots(mod_dir, repo_root, "main")),
                test_source_roots=tuple(_discover_standard_roots(mod_dir, repo_root, "test")),
            )
        )
    return modules


def _discover_standard_roots(mod_dir: Path, repo_root: Path, scope: str) -> list[str]:
    roots: list[str] = []
    base = mod_dir / "src" / scope
    if not base.is_dir():
        return roots
    for entry in sorted(base.iterdir()):
        if entry.is_dir() and (
            entry.name in {"java", "kotlin", "scala"} or re.fullmatch(r"java\d+", entry.name)
        ):
            with contextlib.suppress(ValueError):
                roots.append(entry.relative_to(repo_root).as_posix())
    return roots


def discover_build_graph(repo_root: Path) -> BuildGraph:
    """Discover Maven and/or Gradle module layout from ``repo_root``."""
    resolved_root = repo_root.resolve()
    build_systems: list[str] = []
    modules: list[ModuleInfo] = []

    root_pom = resolved_root / "pom.xml"
    if root_pom.is_file():
        build_systems.append("maven")
        _parse_pom_modules(root_pom, resolved_root, set(), modules)

    for gradle_settings in ("settings.gradle", "settings.gradle.kts"):
        sf = resolved_root / gradle_settings
        if sf.is_file():
            if "gradle" not in build_systems:
                build_systems.append("gradle")
            modules.extend(_parse_gradle_settings(sf, resolved_root))
            break
    else:
        if (resolved_root / "build.gradle").is_file() or (resolved_root / "build.gradle.kts").is_file():
            if "gradle" not in build_systems:
                build_systems.append("gradle")
            modules.append(
                ModuleInfo(
                    name=resolved_root.name,
                    rel_dir=".",
                    build_system="gradle",
                    main_source_roots=tuple(_discover_standard_roots(resolved_root, resolved_root, "main")),
                    test_source_roots=tuple(_discover_standard_roots(resolved_root, resolved_root, "test")),
                )
            )

    return BuildGraph(
        build_systems=tuple(build_systems),
        modules=tuple(modules),
    )
