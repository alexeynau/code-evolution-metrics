"""Reusable file selection and optional parser checks. No study-specific policy."""

from dataclasses import replace
from typing import Final

from ._git import _exclude
from ._models import (
    Directory,
    RepoInput,
    Repository,
    Scope,
    SyntaxErrorStrategy,
    _as_repository,
)

__all__ = ["VENDOR_DIRS", "check_recovery", "is_source_path", "without_vendor"]

# Opt in. A directory name is a heuristic, not evidence of code ownership.
VENDOR_DIRS: Final = (
    "vendor",
    "_vendor",
    "vendored",
    "_vendored",
    "third_party",
    "third-party",
    "thirdparty",
)


def without_vendor(repo: RepoInput) -> Repository:
    """Return a new configuration without changing the caller's filters."""
    config = _as_repository(repo)
    combined = tuple(dict.fromkeys((*config.exclude_dirs, *VENDOR_DIRS)))
    return replace(config, exclude_dirs=combined)


def is_source_path(path: str, *, repo: RepoInput = ".") -> bool:
    """Check a Git-relative path without filesystem access. Requires a fixed scope."""
    config = _as_repository(repo)
    if config.scope is Scope.AUTO:
        raise ValueError("Path filtering requires a fixed scope")
    if isinstance(config.scope, Directory) and not path.startswith(f"{config.scope.path}/"):
        return False
    return path.endswith(".py") and _exclude(config, path) is None


def check_recovery() -> None:
    """Fail before any clones if the optional parser cannot recover a known import."""
    from ._imports import import_graph

    issues = []
    try:
        graph = import_graph(
            {"a.py": b"import b\nprint 'ok'\n", "b.py": b""},
            on_syntax_error=SyntaxErrorStrategy.RECOVER,
            issues=issues,
        )
        if not issues or "b.py" not in graph["a.py"]:
            raise ValueError("Recovery probe lost a complete import")
    except (ImportError, ValueError, TypeError, OSError, AttributeError) as exc:
        raise RuntimeError(
            "Recovery unavailable. Install code-evolution-metrics[recovery] "
            "or explicitly select SyntaxErrorStrategy.RAISE."
        ) from exc
