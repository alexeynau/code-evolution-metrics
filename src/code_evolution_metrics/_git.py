"""Shared Git operations, file filters and month-end snapshots."""

import calendar
import re
import subprocess
import tomllib
from datetime import datetime, timezone
from fnmatch import fnmatchcase
from io import BytesIO
from pathlib import Path
from typing import assert_never

from ._models import Directory, NoSnapshotError, Repository, Scope, Snapshot
from ._paths import infer_source_root, validate_source_root


def _git(repo: Repository, *args: str, data: bytes = b"") -> bytes:
    path = Path(repo.path).expanduser().resolve()
    result = subprocess.run(
        ["git", "-C", str(path), *args], input=data, capture_output=True
    )
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors="replace").strip())
    return result.stdout


def _month_bounds(month: str) -> tuple[datetime, datetime]:
    """Return the inclusive UTC bounds of a month at Git's second precision."""
    if not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", month):
        raise ValueError("Expected a month in YYYY-MM format, e.g. 2025-01")
    year, number = map(int, month.split("-"))
    start = datetime(year, number, 1, tzinfo=timezone.utc)
    last_day = calendar.monthrange(year, number)[1]
    return start, start.replace(day=last_day, hour=23, minute=59, second=59)


def _resolve_tip(repo: Repository, ref: str | None = None) -> str:
    """Resolve an override, the configured ref, origin/HEAD or HEAD, in that order."""
    if ref is None:
        ref = repo.ref
    if ref is None:
        remote = _git(repo, "for-each-ref", "--format=%(objectname)", "refs/remotes/origin/HEAD")
        ref = remote.decode().strip() or "HEAD"
    tip = _git(repo, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}")
    return tip.decode().strip()


def _is_shallow(repo: Repository) -> bool:
    return _git(repo, "rev-parse", "--is-shallow-repository").strip() == b"true"


def month_commit(repo: Repository, month: str) -> tuple[str, datetime]:
    """Find the first commit on the first-parent chain at or before month-end UTC."""
    _, cutoff = _month_bounds(month)
    tip = _resolve_tip(repo)
    line = _git(
        repo,
        "rev-list",
        "--first-parent",
        "--timestamp",
        "-1",
        "--before=" + cutoff.isoformat(),
        tip,
    ).decode().strip()
    if not line:
        shallow = _is_shallow(repo)
        hint = " This clone is shallow. Try a full clone." if shallow else ""
        raise NoSnapshotError(f"No commit available by the end of {month}.{hint}")
    epoch, commit = line.split()
    return commit, datetime.fromtimestamp(int(epoch), timezone.utc)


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
        metadata = tomllib.loads(raw.decode("utf-8-sig"))
        name = metadata.get("project", {}).get("name", "")
        package = re.sub(r"[-.]+", "_", name).lower()
        if package and f"{package}/__init__.py" in candidates:
            return package

    packages = sorted(
        p.split("/")[0] for p in candidates
        if p.count("/") == 1 and p.endswith("/__init__.py")
    )
    if len(packages) == 1:
        return packages[0]
    if len(packages) > 1:
        raise ValueError(f"Multiple packages found {packages}. Use Directory or Scope.REPOSITORY.")
    return "."


def read_snapshot(repo: Repository, month: str) -> Snapshot:
    """Read tracked sources directly from Git without a checkout."""
    commit, timestamp = month_commit(repo, month)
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

    if repo.source_root is None:
        source_root = infer_source_root(root, blobs, paths)
    else:
        source_root = str(repo.source_root)
        validate_source_root(source_root, paths)

    # Read all blobs in one Git process. Each header gives the length in bytes.
    request = "".join(blobs[p] + "\n" for p in paths).encode()
    stream = BytesIO(_git(repo, "cat-file", "--batch", data=request))
    sources = {}
    for path in paths:
        oid, kind, length = stream.readline().split()
        if oid.decode() != blobs[path] or kind != b"blob":
            raise RuntimeError(f"Invalid Git response for {path}")
        sources[path] = stream.read(int(length))
        if stream.read(1) != b"\n":
            raise RuntimeError(f"Incomplete Git response for {path}")
    return Snapshot(
        month, commit, timestamp, root, sources, tuple(tests), tuple(other),
        source_root=source_root,
    )
