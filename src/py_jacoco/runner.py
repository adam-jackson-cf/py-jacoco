"""Opt-in runtime coverage collection runner for Maven, Gradle, and sbt projects."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from py_jacoco.build_graph import BuildGraph, _resolve_contained_path, discover_build_graph

DEFAULT_COLLECTION_TIMEOUT_SECONDS = 300


@dataclass(frozen=True, slots=True)
class CollectionResult:
    """Outcome of an opt-in runtime coverage collection run."""

    build_system: str | None
    command: tuple[str, ...]
    executed: bool
    succeeded: bool
    artifacts: tuple[Path, ...]
    warnings: tuple[str, ...] = ()
    returncode: int | None = None


def _is_usable_wrapper(path: Path, repo_root: Path) -> Path | None:
    resolved = _resolve_contained_path(path, repo_root, want_dir=False)
    if resolved is None:
        return None
    if sys.platform != "win32" and not os.access(resolved, os.X_OK):
        return None
    return resolved


def detect_coverage_command(
    repo_root: Path,
    *,
    build_graph: BuildGraph | None = None,
) -> tuple[str | None, tuple[str, ...], str | None]:
    """Detect the Maven, Gradle, or sbt coverage command for ``repo_root``.

    Returns ``(build_system, command_argv, warning_or_none)``. Never executes anything.
    """
    resolved_root = repo_root.resolve()
    graph = build_graph if build_graph is not None else discover_build_graph(resolved_root)

    if "maven" in graph.build_systems:
        wrapper_names = ("mvnw.cmd", "mvnw") if sys.platform == "win32" else ("mvnw",)
        for wname in wrapper_names:
            wrapper = _is_usable_wrapper(resolved_root / wname, resolved_root)
            if wrapper is not None:
                return ("maven", (str(wrapper), "-B", "test", "jacoco:report"), None)
        mvn = shutil.which("mvn")
        if mvn is not None:
            return ("maven", (mvn, "-B", "test", "jacoco:report"), None)
        return (
            "maven",
            (),
            "Maven project detected, but neither ./mvnw nor 'mvn' is available on PATH; staying unmeasured.",
        )

    if "gradle" in graph.build_systems:
        wrapper_names = ("gradlew.bat", "gradlew") if sys.platform == "win32" else ("gradlew",)
        for wname in wrapper_names:
            wrapper = _is_usable_wrapper(resolved_root / wname, resolved_root)
            if wrapper is not None:
                return ("gradle", (str(wrapper), "test", "jacocoTestReport", "--no-daemon"), None)
        gradle = shutil.which("gradle")
        if gradle is not None:
            return ("gradle", (gradle, "test", "jacocoTestReport", "--no-daemon"), None)
        return (
            "gradle",
            (),
            "Gradle project detected, but neither ./gradlew nor 'gradle' is available on PATH; staying unmeasured.",
        )

    if _resolve_contained_path(resolved_root / "build.sbt", resolved_root, want_dir=False) is not None:
        sbt = shutil.which("sbt")
        if sbt is not None:
            return ("sbt", (sbt, "--batch", "coverage", "test", "coverageReport"), None)
        return (
            "sbt",
            (),
            "sbt project detected, but 'sbt' is not available on PATH; staying unmeasured.",
        )

    return (
        None,
        (),
        "No Maven, Gradle, or sbt build configuration found; staying unmeasured.",
    )


def _max_mtime(paths: Iterable[Path]) -> float | None:
    latest: float | None = None
    for path in paths:
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if latest is None or mtime > latest:
            latest = mtime
    return latest


def artifacts_are_fresh(
    repo_root: Path,
    artifacts: Sequence[Path],
    source_rel_paths: Iterable[str] | None = None,
) -> bool:
    """Return True if at least one artifact exists and is at least as new as the JVM sources."""
    if not artifacts:
        return False
    artifact_mtime = _max_mtime(artifacts)
    if artifact_mtime is None:
        return False
    if source_rel_paths is None:
        return True
    source_mtime = _max_mtime(repo_root / rel for rel in source_rel_paths)
    if source_mtime is None:
        return True
    return artifact_mtime >= source_mtime


def collect_coverage(
    repo_root: Path | str,
    *,
    timeout_seconds: int = DEFAULT_COLLECTION_TIMEOUT_SECONDS,
    force: bool = False,
    source_rel_paths: Iterable[str] | None = None,
    build_graph: BuildGraph | None = None,
) -> CollectionResult:
    """Opt-in runtime coverage collection for Maven, Gradle, or sbt repositories.

    - Skips running builds when fresh JaCoCo/Scoverage artifacts already exist (unless ``force=True``).
    - Never uses ``shell=True`` and enforces ``timeout_seconds``.
    - Fails closed with structured warnings if the build tool is absent, times out, or fails.
    """
    if timeout_seconds <= 0:
        raise ValueError(f"timeout_seconds must be positive, got {timeout_seconds}")

    resolved_root = Path(repo_root).resolve()
    if not resolved_root.is_dir():
        raise FileNotFoundError(f"Repository directory does not exist: {resolved_root}")

    from py_jacoco.analyzer import discover_coverage_artifacts

    existing = discover_coverage_artifacts(resolved_root)
    if not force and artifacts_are_fresh(resolved_root, existing, source_rel_paths):
        return CollectionResult(
            build_system=None,
            command=(),
            executed=False,
            succeeded=True,
            artifacts=tuple(existing),
            warnings=(),
            returncode=None,
        )

    build_system, argv, detect_warning = detect_coverage_command(
        resolved_root, build_graph=build_graph
    )
    if not argv:
        warnings = (detect_warning,) if detect_warning else ()
        return CollectionResult(
            build_system=build_system,
            command=(),
            executed=False,
            succeeded=False,
            artifacts=tuple(existing),
            warnings=warnings,
            returncode=None,
        )

    try:
        completed = subprocess.run(
            list(argv),
            cwd=resolved_root,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout_seconds,
        )
    except subprocess.TimeoutExpired:
        return CollectionResult(
            build_system=build_system,
            command=argv,
            executed=True,
            succeeded=False,
            artifacts=tuple(existing),
            warnings=(
                f"Coverage collection ({build_system}) timed out after {timeout_seconds}s; staying unmeasured.",
            ),
            returncode=None,
        )
    except OSError as exc:
        return CollectionResult(
            build_system=build_system,
            command=argv,
            executed=True,
            succeeded=False,
            artifacts=tuple(existing),
            warnings=(
                f"Coverage collection ({build_system}) could not execute ({exc}); staying unmeasured.",
            ),
            returncode=None,
        )

    discovered = discover_coverage_artifacts(resolved_root)
    warnings_list: list[str] = []
    if completed.returncode != 0:
        lines = (completed.stderr or completed.stdout or "").strip().splitlines()
        excerpt = lines[-1][:200] if lines else f"exit code {completed.returncode}"
        warnings_list.append(
            f"Coverage collection ({build_system}) failed with exit code {completed.returncode} "
            f"({excerpt}); using any available artifact or staying unmeasured."
        )
        return CollectionResult(
            build_system=build_system,
            command=argv,
            executed=True,
            succeeded=False,
            artifacts=tuple(discovered),
            warnings=tuple(warnings_list),
            returncode=completed.returncode,
        )

    if not discovered:
        warnings_list.append(
            f"Coverage collection ({build_system}) succeeded, but no JaCoCo or Scoverage report "
            "was produced; staying unmeasured."
        )
        return CollectionResult(
            build_system=build_system,
            command=argv,
            executed=True,
            succeeded=False,
            artifacts=(),
            warnings=tuple(warnings_list),
            returncode=completed.returncode,
        )

    return CollectionResult(
        build_system=build_system,
        command=argv,
        executed=True,
        succeeded=True,
        artifacts=tuple(discovered),
        warnings=(),
        returncode=completed.returncode,
    )
