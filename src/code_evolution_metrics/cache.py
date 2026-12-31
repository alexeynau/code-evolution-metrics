"""Atomic, versioned graph records. No database or notebook dependencies."""

import gzip
import json
import os
import re
import shutil
import tempfile
import zlib
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from ._models import PropagationCostReport

__all__ = ["CacheMismatch", "GraphCache"]
SCHEMA = 3
_OID = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")
_INVALID_RECORD = (
    gzip.BadGzipFile,
    EOFError,
    zlib.error,
    ValueError,
    TypeError,
    KeyError,
    IndexError,
)


class CacheMismatch(ValueError):
    """The cache belongs to another configuration or dataset."""


def _write(path: Path, obj: Any, reserve: int = 0) -> None:
    """Write on the same filesystem so readers see either the old or the new file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".cem-", suffix=".part")
    try:
        with os.fdopen(fd, "wb") as stream:
            with gzip.GzipFile(fileobj=stream, mode="wb", mtime=0, compresslevel=5) as gz:
                raw = json.dumps(obj, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
                gz.write(raw.encode("ascii"))
            stream.flush()
            os.fsync(stream.fileno())
        if shutil.disk_usage(path.parent).free < reserve:
            raise OSError("disk_reserve")
        os.replace(name, path)
        if hasattr(os, "O_DIRECTORY"):
            dfd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
    finally:
        Path(name).unlink(missing_ok=True)


def _read(path: Path) -> Any:
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        return json.load(stream)


def _read_metadata(path: Path) -> dict:
    """Never silently repin a job when its identity or plan is damaged."""
    try:
        value = _read(path)
        if not isinstance(value, dict):
            raise TypeError("Expected an object")
        return value
    except _INVALID_RECORD as exc:
        raise CacheMismatch(f"Invalid {path.name}. Use a new run directory.") from exc


def _encode(report: PropagationCostReport) -> dict:
    nodes = sorted(report.graph)
    index = {name: i for i, name in enumerate(nodes)}
    links = [[i, index[q]] for i, p in enumerate(nodes) for q in sorted(report.graph[p])]
    return {
        "status": "partial" if report.issues else "ok",
        "nodes": nodes,
        "links": links,
        "pairs": report.pairs,
        "issues": [asdict(issue) for issue in report.issues],
        "shadowed_files": list(report.shadowed_files),
        "excluded_tests": len(report.excluded_tests),
        "excluded_other": len(report.excluded_other),
        "source_root": report.source_root,
        "resolution": asdict(report.resolution),
        "root_path": report.root_path,
        "committed_at": report.committed_at.isoformat(),
    }


def _validate(record: dict, sha: str) -> None:
    if record["schema"] != SCHEMA or record["sha"] != sha:
        raise ValueError("Invalid cache identity")
    if record["status"] == "error":
        if not record["error_type"] or not record["detail"]:
            raise ValueError("Missing error details")
        return
    if record["status"] == "empty":
        return
    if record["status"] not in ("ok", "partial"):
        raise ValueError("Unknown record status")
    resolution = record["resolution"]
    if (
        not isinstance(resolution["ambiguous"], bool)
        or not isinstance(resolution["reason"], str)
        or not isinstance(resolution["roots"], (list, tuple))
        or not resolution["roots"]
        or any(
            not isinstance(root[key], str)
            for root in resolution["roots"]
            for key in ("path", "package")
        )
        or any(
            type(resolution[k]) is not int or resolution[k] < 0
            for k in ("resolved_imports", "suspicious_imports")
        )
        or any(not isinstance(resolution[k], (tuple, list)) for k in ("examples", "warnings"))
    ):
        raise ValueError("Invalid import diagnostics")
    nodes = record["nodes"]
    n = len(nodes)
    if (
        not isinstance(nodes, list)
        or not n
        or not all(isinstance(p, str) for p in nodes)
        or len(set(nodes)) != n
        or type(record["pairs"]) is not int
        or not n <= record["pairs"] <= n * n
    ):
        raise ValueError("Invalid graph or pair count")
    if (
        not isinstance(record["links"], list)
        or not isinstance(record["issues"], list)
        or not isinstance(record["shadowed_files"], list)
        or not set(record["shadowed_files"]).issubset(nodes)
        or not isinstance(record["root_path"], str)
        or not isinstance(record["source_root"], (str, type(None)))
    ):
        raise ValueError("Invalid graph metadata")
    previous = (-1, -1)
    for i, j in record["links"]:
        if not (
            type(i) is int
            and type(j) is int
            and 0 <= i < n
            and 0 <= j < n
            and i != j
            and (i, j) > previous
        ):
            raise ValueError("Invalid or repeated edge")
        previous = i, j
    if bool(record["issues"]) != (record["status"] == "partial"):
        raise ValueError("Inconsistent parser diagnostics")


@dataclass(frozen=True)
class GraphCache:
    """One project in a private run directory. Only use the project ID as key."""

    root: Path
    key: str
    reserve_bytes: int = 0

    def __post_init__(self) -> None:
        if self.key.casefold() == "stop":
            raise ValueError("STOP is reserved for the pipeline stop signal")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,119}", self.key):
            raise ValueError("Use a short project key without directory separators")
        object.__setattr__(self, "root", Path(self.root).resolve())
        if self.directory.is_symlink():
            raise ValueError("A project cache may not be a symbolic link")

    @property
    def directory(self) -> Path:
        return self.root / self.key

    def _path(self, sha: str) -> Path:
        if not _OID.fullmatch(sha):
            raise ValueError("Expected a complete Git object ID")
        return self.directory / f"{sha}.json.gz"

    def _init(self, settings: dict) -> None:
        path = self.directory / "settings.json.gz"
        if path.exists():
            if _read_metadata(path) != settings:
                raise CacheMismatch(f"{self.key}: settings changed. Use a new run directory.")
        elif self.directory.exists() and any(
            not p.match(".cem-*.part") for p in self.directory.iterdir()
        ):
            raise CacheMismatch(f"{self.key}: settings missing in a nonempty cache")
        else:
            _write(path, settings, self.reserve_bytes)

    def _save(self, sha: str, data: dict) -> None:
        record = dict(data, schema=SCHEMA, sha=sha)
        _validate(record, sha)
        _write(self._path(sha), record, self.reserve_bytes)

    def record(self, sha: str) -> dict:
        """Read a snapshot, including parse issues, shadowed paths or the error."""
        obj = _read(self._path(sha))
        _validate(obj, sha)
        return obj

    def _lookup(self, sha: str, retry: bool) -> dict | None:
        try:
            rec = self.record(sha)
        except (FileNotFoundError, *_INVALID_RECORD):
            return None
        return None if retry and rec["status"] == "error" else rec

    def graph(self, sha: str) -> dict[str, set[str]]:
        """Return a fresh graph including isolated vertices, without requiring Git."""
        rec = self.record(sha)
        if rec["status"] not in ("ok", "partial"):
            raise ValueError(f"No graph for {sha}: {rec['status']}")
        nodes = rec["nodes"]
        graph: dict[str, set[str]] = {node: set() for node in nodes}
        for i, j in rec["links"]:
            graph[nodes[i]].add(nodes[j])
        return graph
