"""Multi-module Maven (pom.xml) and Gradle (settings.gradle[.kts]) build graph discovery."""

from __future__ import annotations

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


def _has_symlink_component(path: Path, stop_at: Path) -> bool:
    """Return True if ``path`` or any ancestor up to ``stop_at`` is a symlink."""
    cur = path
    seen: set[Path] = set()
    while cur not in seen:
        seen.add(cur)
        if cur == stop_at:
            return False
        if cur.is_symlink():
            return True
        parent = cur.parent
        if parent == cur:
            return False
        cur = parent
    return False


def _resolve_contained_path(
    candidate: Path,
    repo_root: Path,
    *,
    want_dir: bool,
) -> Path | None:
    """Resolve ``candidate`` strictly inside ``repo_root`` while rejecting symlinks."""
    if candidate.is_symlink() or _has_symlink_component(candidate, repo_root):
        return None
    try:
        resolved = candidate.resolve(strict=True)
    except OSError:
        return None
    if not resolved.is_relative_to(repo_root):
        return None
    if want_dir and not resolved.is_dir():
        return None
    if not want_dir and not resolved.is_file():
        return None
    if _has_symlink_component(resolved, repo_root):
        return None
    return resolved


def _parse_pom_modules(
    pom_path: Path,
    repo_root: Path,
    visited: set[Path],
    modules: list[ModuleInfo],
) -> None:
    resolved = _resolve_contained_path(pom_path, repo_root, want_dir=False)
    if resolved is None or resolved in visited:
        return
    visited.add(resolved)

    try:
        raw = resolved.read_bytes()
        root = parse_xml_safe(raw, allow_jacoco_dtd=False)
    except (OSError, ValueError):
        return

    mod_dir = resolved.parent
    try:
        rel_dir = mod_dir.relative_to(repo_root).as_posix()
    except ValueError:
        return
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
                        src_path = _resolve_contained_path(mod_dir / raw_src, repo_root, want_dir=True)
                        if src_path is not None:
                            rel = src_path.relative_to(repo_root).as_posix()
                            if rel not in main_roots:
                                main_roots.append(rel)
                elif b_tag == "testSourceDirectory" and b_child.text:
                    raw_test = b_child.text.strip().replace("${project.basedir}/", "").replace("${basedir}/", "")
                    if raw_test and not raw_test.startswith("${"):
                        test_path = _resolve_contained_path(mod_dir / raw_test, repo_root, want_dir=True)
                        if test_path is not None:
                            rel = test_path.relative_to(repo_root).as_posix()
                            if rel not in test_roots:
                                test_roots.append(rel)

    for rel in _discover_standard_roots(mod_dir, repo_root, "main"):
        if rel not in main_roots:
            main_roots.append(rel)
    for rel in _discover_standard_roots(mod_dir, repo_root, "test"):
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
        if _resolve_contained_path(child_pom, repo_root, want_dir=False) is not None:
            _parse_pom_modules(child_pom, repo_root, visited, modules)


def _parse_gradle_settings(settings_path: Path, repo_root: Path) -> list[ModuleInfo]:
    resolved_settings = _resolve_contained_path(settings_path, repo_root, want_dir=False)
    if resolved_settings is None:
        return []
    try:
        text = resolved_settings.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []

    # Strip line and block comments
    cleaned = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
    cleaned = re.sub(r"//[^\n]*", "", cleaned)

    dir_overrides: dict[str, str] = {}
    for m in _GRADLE_PROJECT_DIR_RE.finditer(cleaned):
        proj_id = m.group(1).lstrip(":")
        dir_overrides[proj_id] = m.group(2).strip()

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
        raw_rel = dir_overrides.get(pid, pid.replace(":", "/"))
        if not raw_rel:
            continue
        candidate_dir = Path(raw_rel) if Path(raw_rel).is_absolute() else (repo_root / raw_rel)
        mod_dir = _resolve_contained_path(candidate_dir, repo_root, want_dir=True)
        if mod_dir is None:
            continue
        rel_dir = mod_dir.relative_to(repo_root).as_posix() or "."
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
    base = _resolve_contained_path(mod_dir / "src" / scope, repo_root, want_dir=True)
    if base is None:
        return roots
    for entry in sorted(base.iterdir()):
        if not (
            entry.name in {"java", "kotlin", "scala", "groovy"} or re.fullmatch(r"java\d+", entry.name)
        ):
            continue
        resolved_entry = _resolve_contained_path(entry, repo_root, want_dir=True)
        if resolved_entry is not None:
            roots.append(resolved_entry.relative_to(repo_root).as_posix())
    return roots


def discover_build_graph(repo_root: Path) -> BuildGraph:
    """Discover Maven and/or Gradle module layout strictly contained inside ``repo_root``."""
    resolved_root = repo_root.resolve()
    build_systems: list[str] = []
    modules: list[ModuleInfo] = []

    root_pom = resolved_root / "pom.xml"
    if _resolve_contained_path(root_pom, resolved_root, want_dir=False) is not None:
        build_systems.append("maven")
        _parse_pom_modules(root_pom, resolved_root, set(), modules)

    for gradle_settings in ("settings.gradle", "settings.gradle.kts"):
        sf = resolved_root / gradle_settings
        if _resolve_contained_path(sf, resolved_root, want_dir=False) is not None:
            if "gradle" not in build_systems:
                build_systems.append("gradle")
            modules.extend(_parse_gradle_settings(sf, resolved_root))
            break
    else:
        has_build_gradle = any(
            _resolve_contained_path(resolved_root / fname, resolved_root, want_dir=False) is not None
            for fname in ("build.gradle", "build.gradle.kts")
        )
        if has_build_gradle:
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
