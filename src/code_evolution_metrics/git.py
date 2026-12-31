"""Git inputs and deterministic UTC month-end plans shared by clients."""

import os
import re
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from ._git import _is_shallow, _month_commits, _month_range, _resolve_tip
from ._models import RepoInput, _as_repository
from ._resources import git_options

__all__ = ["MonthPlan", "branch_name", "clone_github", "plan_months"]


def branch_name(ref: str) -> str:
    """Strip one remote prefix, preserving the rest of a nested branch name."""
    for prefix in ("refs/remotes/origin/", "refs/heads/", "origin/"):
        if ref.startswith(prefix):
            ref = ref[len(prefix) :]
            break
    if not ref or ref.startswith("-") or ref == "HEAD" or "\x00" in ref:
        raise ValueError("Invalid branch")
    return ref


def _validate_github(name: str) -> None:
    parts = name.split("/")
    if len(parts) != 2 or any(
        p in {".", ".."} or not re.fullmatch(r"[a-zA-Z0-9._-]+", p) for p in parts
    ):
        raise ValueError("Expected owner/repository, without URL or credentials")


@contextmanager
def clone_github(
    name: str,
    *,
    branch: str | None = None,
    temp_dir: Path | None = None,
    timeout: float = 1800,
) -> Iterator[Path]:
    """Full history of one branch, no checkout. Only this temporary clone is removed."""
    _validate_github(name)
    args = [
        "git",
        "-c",
        "pack.threads=1",
        "clone",
        "--no-checkout",
        "--no-tags",
        "--single-branch",
        "--no-recurse-submodules",
    ]
    if branch is not None:
        args.extend(["--branch", branch_name(branch)])
    with TemporaryDirectory(prefix="cem-clone-", dir=temp_dir) as tmp:
        path = Path(tmp) / "repo"
        subprocess.run(
            [*args, "--", f"https://github.com/{name}.git", str(path)],
            capture_output=True,
            check=True,
            timeout=timeout,
            **git_options(),
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
        yield path


@dataclass(frozen=True)
class MonthPlan:
    """A fixed tip and UTC first-parent snapshots. None denotes a pre-history month."""

    tip: str
    targets: dict[str, tuple[str, datetime] | None]


def plan_months(
    repo: RepoInput,
    start: str,
    end: str,
    *,
    ref: str | None = None,
) -> MonthPlan:
    """Resolve the moving ref once for both metrics. Reject shallow histories."""
    config = _as_repository(repo, ref)
    _, _, months = _month_range(start, end)
    if _is_shallow(config):
        raise ValueError("A full Git history is required")
    tip = _resolve_tip(config)
    commits = _month_commits(replace(config, ref=tip), months)
    return MonthPlan(tip, {month: commits.get(month) for month in months})
