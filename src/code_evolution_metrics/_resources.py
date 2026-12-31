"""Resource accounting for isolated pipeline workers. No limits in the caller."""

import sys
from pathlib import Path

_git_limit: tuple[int, int] | None = None


def configure_limits(memory_mib: int | None, git_memory_mib: int | None) -> dict:
    """Called once in a fresh worker. Never relax the launching environment's limits."""
    import resource

    global _git_limit
    if not sys.platform.startswith("linux"):
        return {}
    soft, hard = resource.getrlimit(resource.RLIMIT_AS)

    def effective(requested: int | None) -> int:
        if requested is None:
            return soft
        size = requested * 2**20
        return size if soft == resource.RLIM_INFINITY else min(soft, size)

    python = effective(memory_mib)
    git = effective(git_memory_mib if git_memory_mib is not None else memory_mib)
    if python != soft:
        resource.setrlimit(resource.RLIMIT_AS, (python, hard))
    _git_limit = (git, hard) if git != python else None
    return {
        "python_limit_bytes": None if python == resource.RLIM_INFINITY else python,
        "git_limit_bytes": None if git == resource.RLIM_INFINITY else git,
    }


def git_options() -> dict:
    """Only the single-threaded worker can request a separate Git soft limit."""
    if _git_limit is None:
        return {}
    import resource
    import threading
    from functools import partial

    if threading.active_count() != 1:
        raise RuntimeError("Separate Git limits require a single-threaded worker")
    return {"preexec_fn": partial(resource.setrlimit, resource.RLIMIT_AS, _git_limit)}


def _hwm(status: Path) -> int | None:
    try:
        for line in status.read_bytes().splitlines():
            if line.startswith(b"VmHWM:"):
                _, value, unit = line.split()
                if unit == b"kB" and int(value) > 0:
                    return int(value)
    except (OSError, ValueError):
        return None
    return None


def sample_git(pid: int, proc: Path = Path("/proc")) -> int | None:
    """Sample direct Git processes after exec. Neither sum RSS nor include the parent."""
    try:
        children = (proc / str(pid) / "task" / str(pid) / "children").read_text().split()
    except OSError:
        return None
    peak = 0
    for child in children:
        directory = proc / child
        try:
            if (directory / "comm").read_bytes().strip() == b"git":
                peak = max(peak, _hwm(directory / "status") or 0)
        except OSError:
            continue
    return peak or None


def worker_peaks() -> dict:
    if sys.platform.startswith("linux"):
        # Unlike ru_maxrss, this high-water mark belongs to the post-exec image.
        return {"peak_kib": _hwm(Path("/proc/self/status"))}
    if sys.platform == "darwin":
        import resource

        def peak(who: int) -> int | None:
            value = resource.getrusage(who).ru_maxrss
            return value // 1024 if value > 0 else None

        return {
            "peak_kib": peak(resource.RUSAGE_SELF),
            "git_peak_kib": peak(resource.RUSAGE_CHILDREN),
        }
    return {}
