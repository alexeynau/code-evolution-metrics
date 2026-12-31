"""Shared Git operations, file filters and month-end snapshots."""

import calendar
import re
import subprocess
import tomllib
from datetime import UTC, datetime
from fnmatch import fnmatchcase
from io import BytesIO
from pathlib import Path
from typing import assert_never

from ._layout import choose_layout, metadata_paths
from ._models import Directory, NoSnapshotError, Repository, Scope, Snapshot
from ._resources import git_options


def _git(repo: Repository, *args: str, data: bytes = b"") -> bytes:
    path = Path(repo.path).expanduser().resolve()
    result = subprocess.run(
        ["git", "-C", str(path), *args],
        input=data,
        capture_output=True,
        check=False,
        **git_options(),
    )
    if result.returncode:
        detail = result.stderr.decode(errors="replace").strip()
        raise RuntimeError(detail or f"git {args[0]} exited with code {result.returncode}")
    return result.stdout


def _month_bounds(month: str) -> tuple[datetime, datetime]:
    """Return the inclusive UTC bounds of a month at Git's second precision."""
    if not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", month):
        raise ValueError("Expected a month in YYYY-MM format, e.g. 2025-01")
    year, number = map(int, month.split("-"))
    start = datetime(year, number, 1, tzinfo=UTC)
    last_day = calendar.monthrange(year, number)[1]
    return start, start.replace(day=last_day, hour=23, minute=59, second=59)


def _month_range(start: str, end: str) -> tuple[datetime, datetime, list[str]]:
    """Validate an inclusive interval and return its UTC bounds and ordered keys."""
    lower, _ = _month_bounds(start)
    _, upper = _month_bounds(end)
    if upper < lower:
        raise ValueError("end precedes start")
    months = []
    for year in range(lower.year, upper.year + 1):
        for number in range(1, 13):
            key = f"{year:04d}-{number:02d}"
            if start <= key <= end:
                months.append(key)
    return lower, upper, months


def _resolve_tip(repo: Repository) -> str:
    """Resolve the configured ref, origin/HEAD or HEAD, in that order."""
    ref = repo.ref
    if ref is None:
        remote = _git(repo, "for-each-ref", "--format=%(objectname)", "refs/remotes/origin/HEAD")
        ref = remote.decode().strip() or "HEAD"
    try:
        tip = _git(repo, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}")
    except RuntimeError as exc:
        # A freshly initialized repository has an unborn HEAD. Invalid refs
        # and failures to read a nonempty repository must still surface.
        if ref == "HEAD" and not _git(repo, "rev-list", "--all", "-1").strip():
            raise NoSnapshotError("The repository has no commits") from exc
        raise
    return tip.decode().strip()


def _is_shallow(repo: Repository) -> bool:
    return _git(repo, "rev-parse", "--is-shallow-repository").strip() == b"true"


def month_commit(repo: Repository, month: str) -> tuple[str, datetime]:
    """Find the first commit on the first-parent chain at or before month-end UTC."""
    _, cutoff = _month_bounds(month)
    tip = _resolve_tip(repo)
    line = (
        _git(
            repo,
            "rev-list",
            "--first-parent",
            "--timestamp",
            "-1",
            "--before=" + cutoff.isoformat(),
            tip,
        )
        .decode()
        .strip()
    )
    if not line:
        shallow = _is_shallow(repo)
        hint = " This clone is shallow. Try a full clone." if shallow else ""
        raise NoSnapshotError(f"No commit available by the end of {month}.{hint}")
    epoch, commit = line.split()
    return commit, datetime.fromtimestamp(int(epoch), UTC)


def _month_commits(repo: Repository, months: list[str]) -> dict[str, tuple[str, datetime]]:
    """Select all month-end commits with one walk from a single resolved tip."""
    try:
        tip = _resolve_tip(repo)
    except NoSnapshotError:
        return {}
    lines = _git(repo, "rev-list", "--first-parent", "--timestamp", tip)
    selected = {}
    pending = len(months) - 1
    for line in lines.splitlines():
        epoch, oid = line.split()
        timestamp = datetime.fromtimestamp(int(epoch), UTC)
        key = f"{timestamp.year:04d}-{timestamp.month:02d}"
        # Walk in ancestry order. A parent can have a later clock than its child.
        while pending >= 0 and key <= months[pending]:
            selected[months[pending]] = (oid.decode("ascii"), timestamp)
            pending -= 1
        if pending < 0:
            break
    return selected


def _tree(repo: Repository, commit: str) -> dict[str, str]:
    """Map regular file paths to blob IDs, skipping symlinks and submodules."""
    records = _git(repo, "ls-tree", "-rz", "--full-tree", commit).split(b"\0")
    blobs = {}
    for record in records:
        if not record:
            continue
        meta, name = record.split(b"\t", 1)
        mode, kind, oid = meta.split()
        if kind == b"blob" and mode in (b"100644", b"100755"):
            blobs[name.decode("utf-8", "surrogateescape")] = oid.decode()
    return blobs


def _exclude(repo: Repository, path: str) -> str | None:
    *parents, name = path.split("/")
    if any(p.lower() in repo.test_dirs for p in parents):
        return "test"
    if any(fnmatchcase(name, pattern) for pattern in repo.test_files):
        return "test"
    if any(p.lower() in repo.exclude_dirs for p in parents):
        return "other"
    return None


def choose_root(repo: Repository, blobs: dict[str, str]) -> str:
    """Select the source directory from the files at a specific commit."""
    match repo.scope:
        case Scope.REPOSITORY:
            return "."
        case Directory(path):
            return str(path)
        case Scope.AUTO:
            return _detect_root(repo, blobs)
        case _ as unknown:
            assert_never(unknown)


def _detect_root(repo: Repository, blobs: dict[str, str]) -> str:
    candidates = [p for p in blobs if p.endswith(".py") and not _exclude(repo, p)]
    if any(p.startswith("src/") for p in candidates):
        return "src"

    if "pyproject.toml" in blobs:
        raw = _git(repo, "cat-file", "blob", blobs["pyproject.toml"])
        try:
            metadata = tomllib.loads(raw.decode("utf-8-sig"))
            name = metadata.get("project", {}).get("name", "")
        except (ValueError, AttributeError):
            # Unusable metadata cannot identify a scope. The layout reader
            # records its own diagnostic for the selected snapshot.
            name = ""
        if not isinstance(name, str):
            name = ""
        package = re.sub(r"[-.]+", "_", name).lower()
        if package and f"{package}/__init__.py" in candidates:
            return package

    packages = sorted(
        p.split("/")[0] for p in candidates if p.count("/") == 1 and p.endswith("/__init__.py")
    )
    if len(packages) == 1:
        return packages[0]
    if len(packages) > 1:
        raise ValueError(f"Multiple packages found {packages}. Use Directory or Scope.REPOSITORY.")
    return "."


def read_snapshot(repo: Repository, month: str) -> Snapshot:
    """Read tracked sources directly from Git without a checkout."""
    return _read_snapshot_at(repo, month, *month_commit(repo, month))


def _read_snapshot_at(repo: Repository, month: str, commit: str, timestamp: datetime) -> Snapshot:
    blobs = _tree(repo, commit)
    root = choose_root(repo, blobs)
    prefix = "" if root == "." else root + "/"
    paths, tests, other = [], [], []
    buckets = {None: paths, "test": tests, "other": other}
    for path in sorted(blobs):
        if path.startswith(prefix) and path.endswith(".py"):
            buckets[_exclude(repo, path)].append(path)
    if not paths:
        raise NoSnapshotError(f"No eligible .py files under {root!r} at {commit[:12]}")

    metadata = metadata_paths(repo, paths, blobs)
    requested = list(dict.fromkeys(paths + metadata))
    # Read all blobs in one Git process. Each header gives the length in bytes.
    request = "".join(blobs[p] + "\n" for p in requested).encode()
    stream = BytesIO(_git(repo, "cat-file", "--batch", data=request))
    sources = {}
    for path in requested:
        oid, kind, length = stream.readline().split()
        if oid.decode() != blobs[path] or kind != b"blob":
            raise RuntimeError(f"Invalid Git response for {path}")
        sources[path] = stream.read(int(length))
        if stream.read(1) != b"\n":
            raise RuntimeError(f"Incomplete Git response for {path}")
    base, roots, reason, warnings = choose_layout(
        repo, root, paths, blobs, {name: sources[name] for name in metadata}
    )
    return Snapshot(
        month,
        commit,
        timestamp,
        root,
        {p: sources[p] for p in paths},
        tuple(tests),
        tuple(other),
        source_root=base,
        source_roots=roots,
        root_reason=reason,
        root_warnings=warnings,
    )
