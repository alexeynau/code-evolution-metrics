"""Monthly share of commits touching different immediate parent directories.

This adapts the low-level package view of Kouroshfar et al. (MSR 2015,
sections IV.A and V.A, https://doi.org/10.1109/MSR.2015.30). Each eligible
commit contributes once, regardless of the number of files or directories.
The measure does not infer recurrent pairwise coupling.
"""

from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from ._git import _exclude, _git, _is_shallow, _month_bounds, _resolve_tip
from ._models import DependencyStrategy, Directory, Repository, Scope

__all__ = [
    "CrossModuleReport",
    "analyze_cross_module_commits",
    "analyze_cross_module_history",
    "calculate_cross_module_share",
    "first_divergence",
    "summarize_commits",
]

RepoInput = Path | str | Repository


def _config(repo: RepoInput) -> Repository:
    if isinstance(repo, (str, Path)):
        return Repository(repo, Scope.REPOSITORY, DependencyStrategy.IMPORTS)
    if not isinstance(repo, Repository):
        raise TypeError("repo must be a path or Repository")
    if repo.scope is Scope.AUTO:
        raise ValueError("Commit history requires Scope.REPOSITORY or a fixed Directory")
    return repo


@dataclass(frozen=True)
class CrossModuleReport:
    """Counts for one month. Depth is one-based relative to the repository."""

    eligible: int
    multi_file: int
    cross_module: int
    by_depth: dict[int, int]

    @property
    def share(self) -> float | None:
        return self.cross_module / self.eligible if self.eligible else None

    @property
    def conditional_share(self) -> float | None:
        return self.cross_module / self.multi_file if self.multi_file else None

    @property
    def multi_file_share(self) -> float | None:
        return self.multi_file / self.eligible if self.eligible else None


def first_divergence(paths: Iterable[str]) -> int | None:
    """Given eligible Git paths, return the first differing directory level.

    A directory and its descendant are distinct. A commit touching three
    directories is assigned once, at the first split among all paths.

    >>> first_divergence(["src/feature/first/a.py", "src/feature/second/b.py"])
    3
    >>> first_divergence(["src/a.py", "src/b.py"]) is None
    True
    >>> first_divergence(["src/a.py", "src/core/b.py"])
    2
    """
    parents = {PurePosixPath(p).parent.parts for p in paths}
    if len(parents) < 2:
        return None
    # The extremes have the same longest common prefix as the entire set.
    lo, hi = min(parents), max(parents)
    for level, (a, b) in enumerate(zip(lo, hi, strict=False), 1):
        if a != b:
            return level
    return len(lo) + 1  # A file in a directory and another in its descendant.


@dataclass
class _Counts:
    """Aggregate a month without retaining the paths of every commit."""

    eligible: int = 0
    multi_file: int = 0
    levels: Counter[int] = field(default_factory=Counter)

    def add(self, paths: Iterable[str], repo: Repository) -> None:
        prefix = f"{repo.scope.path}/" if isinstance(repo.scope, Directory) else ""
        files = {
            path for path in paths
            if path.startswith(prefix) and path.endswith(".py") and not _exclude(repo, path)
        }
        if not files:
            return
        self.eligible += 1
        if len(files) >= 2:
            self.multi_file += 1
            level = first_divergence(files)
            if level is not None:
                self.levels[level] += 1

    def report(self) -> CrossModuleReport:
        return CrossModuleReport(
            self.eligible, self.multi_file, self.levels.total(), dict(sorted(self.levels.items()))
        )


def summarize_commits(
    commits: Iterable[Iterable[str]], *, repo: RepoInput = "."
) -> CrossModuleReport:
    """Each input list represents one non-merge commit with rename-resolved paths.

    >>> s = summarize_commits([["x/a.py","tests/test_b.py"],["x/a.py","y/b.py"],["README.md"]])
    >>> (s.eligible, s.cross_module, s.share, s.by_depth)
    (2, 1, 0.5, {1: 1})
    >>> summarize_commits([]).share is None
    True
    """
    config = _config(repo)
    counts = _Counts()
    for paths in commits:
        counts.add(paths, config)
    return counts.report()


def _changes(repo: Repository, shas: list[str]) -> dict[str, set[str]]:
    # No pathspec: filter after rename detection, including extension changes.
    raw = _git(
        repo,
        "diff-tree",
        "--stdin",
        "--root",
        "-r",
        "--raw",
        "-z",
        "--no-abbrev",
        "--no-ext-diff",
        "--no-textconv",
        "--no-color",
        "--find-renames=50%",
        "-l0",
        data=("\n".join(shas) + "\n").encode(),
    )
    fields = iter(raw.split(b"\0"))
    paths = {sha: set() for sha in shas}
    current = None
    for token in fields:
        if not token:
            continue
        if not token.startswith(b":"):
            current = token.decode("ascii")
            if current not in paths:
                raise ValueError("Unexpected diff-tree header")
            continue
        if current is None:
            raise ValueError("Missing diff-tree commit header")
        before, after, prev, new, status = token[1:].split()
        kind = status[:1]
        oldpath = next(fields)
        newpath = next(fields) if kind in (b"R", b"C") else oldpath
        if kind == b"M" and prev == new:  # mode-only change
            continue
        if after.startswith(b"100") and newpath.endswith(b".py"):
            chosen = newpath
        elif kind != b"C" and before.startswith(b"100") and oldpath.endswith(b".py"):
            chosen = oldpath  # deletion or loss of Python eligibility
        else:
            continue
        paths[current].add(chosen.decode("utf-8", "surrogateescape"))
    return paths


def _iter_changes(
    repo: Repository, lower: datetime, upper: datetime, ref: str | None
) -> Iterator[tuple[str, set[str]]]:
    """Use committer time, all reachable branches, root commits and no merges."""
    if _is_shallow(repo):
        raise ValueError("Cross-module commits require a full Git history")
    tip = _resolve_tip(repo, ref)
    lines = _git(repo, "rev-list", "--timestamp", "--no-merges", tip)
    # Check every timestamp because committer times can be out of order.
    batch: dict[str, str] = {}
    for line in lines.splitlines():
        ts, oid = line.split()
        timestamp = datetime.fromtimestamp(int(ts), UTC)
        if lower <= timestamp <= upper:
            batch[oid.decode("ascii")] = f"{timestamp.year:04d}-{timestamp.month:02d}"
            if len(batch) == 256:
                for sha, paths in _changes(repo, list(batch)).items():
                    yield batch[sha], paths
                batch.clear()
    if batch:
        for sha, paths in _changes(repo, list(batch)).items():
            yield batch[sha], paths


def analyze_cross_module_history(
    repo: RepoInput, start: str, end: str, *, ref: str | None = None
) -> dict[str, CrossModuleReport]:
    """One history walk for an inclusive range of UTC calendar months.

    A path selects the full repository. A Repository supplies a fixed scope,
    filters and optional ref. The ref keyword overrides the configured ref.
    By default, use origin/HEAD when available, falling back to HEAD.
    Only regular .py files count. Import settings and source_root are ignored.
    Deletions use the old path. Renames use the new .py path when available,
    otherwise the old .py path. Git rename similarity threshold is 50%.
    Missing months have zero counts and an undefined share (None).
    """
    config = _config(repo)
    lower, _ = _month_bounds(start)
    _, upper = _month_bounds(end)
    if upper < lower:
        raise ValueError("end precedes start")
    months: dict[str, _Counts] = {}
    for year in range(lower.year, upper.year + 1):
        for number in range(1, 13):
            key = f"{year:04d}-{number:02d}"
            if start <= key <= end:
                months[key] = _Counts()
    for month, paths in _iter_changes(config, lower, upper, ref):
        months[month].add(paths, config)
    return {month: counts.report() for month, counts in months.items()}


def analyze_cross_module_commits(
    repo: RepoInput, month: str, *, ref: str | None = None
) -> CrossModuleReport:
    """Return counts, shares and depth distribution for one YYYY-MM month."""
    return analyze_cross_module_history(repo, month, month, ref=ref)[month]


def calculate_cross_module_share(
    repo: RepoInput, month: str, *, ref: str | None = None
) -> float | None:
    """Return cross_module / eligible, or None for a month with no eligible commits."""
    return analyze_cross_module_commits(repo, month, ref=ref).share
