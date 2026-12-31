"""Bounded local execution, one isolated process per repository (POSIX)."""

import contextlib
import json
import math
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

from ._git import _month_range
from ._models import Directory, RepoInput, Scope, SyntaxErrorStrategy, _as_repository
from ._resources import sample_git
from .cache import GraphCache, _read, _write
from .git import _validate_github, branch_name
from .utils import check_recovery

__all__ = ["Limits", "Project", "ProjectResult", "run"]


@dataclass(frozen=True)
class Project:
    """A local repo, or a GitHub name plus a Repository filter template."""

    key: str
    repo: RepoInput = "."
    github: str | None = None
    branch: str | None = None

    def _spec(self, include_commits: bool) -> dict:
        r = _as_repository(self.repo)
        if include_commits and r.scope is Scope.AUTO:
            raise ValueError("Commit history requires a fixed scope")
        if self.github is not None:
            _validate_github(self.github)
            if self.branch is not None:
                branch_name(self.branch)
        elif self.branch is not None:
            raise ValueError("For an existing repository use Repository.ref, not branch")
        return {
            "path": str(Path(r.path).expanduser().resolve()) if not self.github else None,
            "github": self.github,
            "branch": self.branch,
            "include_commits": include_commits,
            "config": {
                "scope": r.scope.value if isinstance(r.scope, Scope) else None,
                "directory": str(r.scope.path) if isinstance(r.scope, Directory) else None,
                "ref": r.ref,
                "dependency_strategy": r.dependency_strategy.value,
                "source_root": str(r.source_root) if r.source_root is not None else None,
                "root_policy": r.root_policy.value,
                "source_roots": [[str(item.path), item.package] for item in r.source_roots],
                "on_syntax_error": r.on_syntax_error.value,
                "module_conflict": r.module_conflict.value,
                "test_dirs": list(r.test_dirs),
                "test_files": list(r.test_files),
                "exclude_dirs": list(r.exclude_dirs),
            },
        }


@dataclass(frozen=True)
class Limits:
    """Poll-based disk/timeout guards. Linux memory limit applies per process."""

    workers: int = 1
    timeout_s: float = 1800
    memory_mib: int | None = None
    min_free_bytes: int = 3 * 2**30
    max_temp_bytes: int = 2 * 2**30
    max_cache_bytes: int | None = None
    temp_dir: Path | None = None
    git_memory_mib: int | None = None

    def __post_init__(self) -> None:
        for name in (
            "workers",
            "memory_mib",
            "git_memory_mib",
            "max_temp_bytes",
            "max_cache_bytes",
        ):
            value = getattr(self, name)
            if value is None and name in ("memory_mib", "git_memory_mib", "max_cache_bytes"):
                continue
            if type(value) is not int or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        if (
            not math.isfinite(self.timeout_s)
            or self.timeout_s <= 0
            or type(self.min_free_bytes) is not int
            or self.min_free_bytes < 0
        ):
            raise ValueError("Invalid timeout or disk reserve")
        if (self.memory_mib or self.git_memory_mib) and not sys.platform.startswith("linux"):
            raise ValueError("memory_mib is supported only on Linux")


@dataclass(frozen=True)
class ProjectResult:
    key: str
    status: str
    cache: GraphCache
    seconds: float
    computed: int = 0
    reused: int = 0
    peak_kib: int | None = None
    git_peak_kib: int | None = None
    temp_peak_bytes: int = 0
    error_type: str | None = None
    detail: str | None = None
    stage: str | None = None
    python_limit_bytes: int | None = None
    git_limit_bytes: int | None = None
    requested_memory_mib: int | None = None
    requested_git_memory_mib: int | None = None

    def rows(self) -> list[dict]:
        """Load summaries lazily. Failed runs never silently return an old export."""
        if self.status not in {"complete", "with_errors"}:
            raise RuntimeError(self.detail or self.status)
        rows = _read(self.cache.directory / "monthly.json.gz")
        for row in rows:
            if "by_depth" in row:
                row["by_depth"] = {int(k): v for k, v in row["by_depth"].items()}
        return rows


@dataclass
class _Active:
    cache: GraphCache
    path: Path
    proc: subprocess.Popen
    started: float
    temp_peak: int = 0
    git_peak: int | None = None


def _bytes(path: Path) -> int:
    total = 0
    for root, _, names in os.walk(path):
        for name in names:
            try:
                total += (Path(root) / name).stat(follow_symlinks=False).st_size
            except FileNotFoundError:
                continue  # atomic rename during the scan
    return total


@contextlib.contextmanager
def _exclusive(root: Path) -> Iterator[None]:
    import fcntl

    with (root / ".pipeline.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("This cache is in use by another pipeline") from exc
        yield


def _stop(active: _Active) -> None:
    # Git may still be running if the worker has already been killed.
    with contextlib.suppress(ProcessLookupError):
        os.killpg(active.proc.pid, signal.SIGKILL)
    active.proc.wait()


def _start(cache: GraphCache, task: dict, tmp: Path) -> _Active:
    path = Path(tempfile.mkdtemp(prefix="cem-", dir=tmp))
    try:
        (path / "task.json").write_text(json.dumps(task), encoding="utf-8")
        env = os.environ.copy()
        # Works in src-layout checkouts, installed wheels and notebook kernels.
        parent = str(Path(__file__).resolve().parents[1])
        env["PYTHONPATH"] = os.pathsep.join([parent, *(p for p in sys.path if p)])
        with (path / "stderr.log").open("wb") as stream:
            proc = subprocess.Popen(
                [sys.executable, "-m", "code_evolution_metrics._worker"],
                cwd=path,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=stream,
                start_new_session=True,
            )
        return _Active(cache, path, proc, time.monotonic())
    except BaseException:
        shutil.rmtree(path)
        raise


def _finish(a: _Active, reason: str | None = None) -> ProjectResult:
    if reason:
        _stop(a)
        outcome = {"status": "failed", "error_type": reason, "detail": reason}
    elif a.proc.returncode == 0 and (a.path / "out.json").is_file():
        outcome = json.loads((a.path / "out.json").read_text(encoding="utf-8"))
    else:
        _stop(a)
        outcome = {
            "status": "failed",
            "error_type": "worker_exit",
            "detail": f"Worker exit {a.proc.returncode}",
        }
    if sys.platform.startswith("linux"):
        outcome["git_peak_kib"] = a.git_peak
    task = json.loads((a.path / "task.json").read_text(encoding="utf-8"))
    if outcome["status"] == "failed":
        with contextlib.suppress(OSError, ValueError):
            outcome["stage"] = (a.path / "stage").read_text().strip() or "startup"
        outcome.setdefault("stage", "startup")
        with contextlib.suppress(OSError, ValueError):
            outcome.update(json.loads((a.path / "limits.json").read_text()))
    return ProjectResult(
        a.cache.key,
        requested_memory_mib=task["memory_mib"],
        requested_git_memory_mib=task["git_memory_mib"],
        cache=a.cache,
        seconds=time.monotonic() - a.started,
        temp_peak_bytes=a.temp_peak,
        **outcome,
    )


def run(
    projects: Iterable[Project],
    start: str,
    end: str,
    *,
    cache_dir: Path | str,
    limits: Limits = Limits(),
    include_commits: bool = True,
    retry_errors: bool = False,
) -> list[ProjectResult]:
    """Run bounded parallel jobs and return lightweight results in input order.

    Each key pins one tip and interval. Reusing the directory resumes that run.
    To refresh moving branches or change methodology use a new cache directory.
    Touch cache_dir/STOP to drain running jobs and leave queued projects pending.
    """
    if os.name != "posix":
        raise NotImplementedError("The supervised pipeline requires POSIX")
    _month_range(start, end)
    root = Path(cache_dir).expanduser().resolve()
    tmp = Path(limits.temp_dir or tempfile.gettempdir()).expanduser().resolve()
    if not tmp.is_dir():
        raise FileNotFoundError(tmp)
    jobs = []
    seen = set()
    for project in projects:
        cache = GraphCache(root, project.key, limits.min_free_bytes)
        key = project.key.casefold()
        if key in seen:
            raise ValueError(f"Duplicate project key: {project.key}")
        seen.add(key)
        settings = project._spec(include_commits)
        settings.update(start=start, end=end)
        jobs.append(
            (
                cache,
                {
                    "key": cache.key,
                    "settings": settings,
                    "cache": str(root),
                    "reserve": limits.min_free_bytes,
                    "retry_errors": retry_errors,
                    "timeout": limits.timeout_s,
                    "memory_mib": limits.memory_mib,
                    "git_memory_mib": limits.git_memory_mib,
                },
            )
        )
    if any(
        t["settings"]["config"]["on_syntax_error"] == SyntaxErrorStrategy.RECOVER.value
        for _, t in jobs
    ):
        check_recovery()
    root.mkdir(exist_ok=True, parents=True)
    if (root / ".progress").is_symlink():
        raise ValueError("Invalid progress directory")
    with _exclusive(root):
        return _schedule(jobs, root, tmp, limits)


def _schedule(jobs: list, root: Path, tmp: Path, limits: Limits) -> list[ProjectResult]:
    results: dict[str, ProjectResult] = {}
    active: list[_Active] = []
    cursor = 0
    paused = None
    failures = 0
    # Count completed project directories once instead of rescanning the entire run.
    sizes = {}
    if limits.max_cache_bytes is not None:
        sizes = {p: _bytes(p) for p in root.iterdir() if p.is_dir() and not p.is_symlink()}
    try:
        while active or (not paused and cursor < len(jobs)):
            if (root / "STOP").exists():
                paused = "stop_requested"
            if min(shutil.disk_usage(p).free for p in (root, tmp)) < limits.min_free_bytes:
                paused = "disk_reserve"
            if limits.max_cache_bytes is not None:
                for a in active:
                    sizes[a.cache.directory] = _bytes(a.cache.directory)
                if sum(sizes.values()) >= limits.max_cache_bytes:
                    paused = "cache_limit"
            for a in active.copy():
                a.temp_peak = max(a.temp_peak, _bytes(a.path))
                reason = paused if paused in {"disk_reserve", "cache_limit"} else None
                if a.temp_peak > limits.max_temp_bytes:
                    reason = "temp_limit"
                elif a.proc.poll() is not None:
                    reason = None
                elif time.monotonic() - a.started > limits.timeout_s:
                    reason = "timeout"
                elif not reason:
                    continue
                result = _finish(a, reason)
                results[result.key] = result
                # Preserve diagnostics even if the notebook is interrupted later.
                # This is separate from the immutable, methodology-bound graph cache.
                if result.error_type != "CacheMismatch":
                    try:
                        _write(
                            root / ".progress" / f"{result.key}.json.gz",
                            {k: v for k, v in vars(result).items() if k != "cache"},
                            limits.min_free_bytes,
                        )
                    except OSError:
                        paused = "progress_write_failed"
                shutil.rmtree(a.path)
                active.remove(a)
                failures = failures + 1 if result.status == "failed" else 0
                if failures >= 3 and not paused:
                    paused = "consecutive_failures"
            while not paused and cursor < len(jobs) and len(active) < limits.workers:
                cache, task = jobs[cursor]
                active.append(_start(cache, task, tmp))
                cursor += 1
            if active:
                remaining = min(a.started for a in active) + limits.timeout_s - time.monotonic()
                delay = max(0, min(0.1, remaining))
                if sys.platform.startswith("linux"):
                    deadline = time.monotonic() + delay
                    while (left := deadline - time.monotonic()) > 0:
                        for a in active:
                            a.git_peak = max(a.git_peak or 0, sample_git(a.proc.pid) or 0) or None
                        time.sleep(min(left, 0.02))
                else:
                    time.sleep(delay)
    finally:
        for a in active:
            _stop(a)
            shutil.rmtree(a.path, ignore_errors=True)
    for cache, _ in jobs[cursor:]:
        results[cache.key] = ProjectResult(cache.key, "pending", cache, 0, detail=paused)
    return [results[c.key] for c, _ in jobs]
