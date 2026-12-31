"""Private one-project worker. Never import or execute the target project's code."""

import json
import platform
import re
from contextlib import nullcontext
from dataclasses import asdict, replace
from datetime import datetime
from importlib.metadata import version
from pathlib import Path

from ._git import _git, _is_shallow, _month_range, _read_snapshot_at
from ._models import (
    AmbiguousModuleError,
    DependencyStrategy,
    Directory,
    ModuleConflict,
    NoSnapshotError,
    Repository,
    RootPolicy,
    Scope,
    SourceRoot,
    SyntaxErrorStrategy,
)
from ._resources import configure_limits, worker_peaks
from .cache import (
    _OID,
    SCHEMA,
    CacheMismatch,
    GraphCache,
    _encode,
    _read_metadata,
    _write,
)
from .cross_module_commits import CrossModuleReport, analyze_cross_module_history
from .git import clone_github, plan_months
from .propagation_cost import _analyze_snapshot
from .utils import check_recovery


def _repo(conf: dict, path: Path) -> Repository:
    scope = Directory(conf["directory"]) if conf["directory"] else Scope(conf["scope"])
    return Repository(
        path,
        scope,
        DependencyStrategy(conf["dependency_strategy"]),
        ref=conf["ref"],
        on_syntax_error=SyntaxErrorStrategy(conf["on_syntax_error"]),
        test_dirs=tuple(conf["test_dirs"]),
        test_files=tuple(conf["test_files"]),
        exclude_dirs=tuple(conf["exclude_dirs"]),
        source_root=conf["source_root"],
        root_policy=RootPolicy(conf["root_policy"]),
        source_roots=tuple(SourceRoot(*r) for r in conf["source_roots"]),
        module_conflict=ModuleConflict(conf["module_conflict"]),
    )


def _message(exc: Exception) -> dict:
    desc = getattr(exc, "stderr", None) or str(exc) or type(exc).__name__
    if isinstance(exc, MemoryError):
        desc = "Python could not allocate memory. Check the worker address-space limit and host capacity."
    if isinstance(desc, bytes):
        desc = desc.decode(errors="replace")
    desc = re.sub(r"https?://\S+", "[URL]", desc)
    desc = re.sub(r"(?i)(authorization|password|token)\s*[:=].*", "[redacted]", desc)
    kind = "ambiguous_module" if isinstance(exc, AmbiguousModuleError) else type(exc).__name__
    return {"error_type": kind, "detail": " ".join(desc.split())[-700:]}


def _analyze(config: Repository, month: str, oid: str, ts: str) -> dict:
    try:
        # The plan is already pinned. Do not walk rev-list again for each month.
        snapshot = _read_snapshot_at(config, month, oid, datetime.fromisoformat(ts))
        return _encode(_analyze_snapshot(config, snapshot))
    except NoSnapshotError:
        return {"status": "empty"}
    except (ValueError, SyntaxError, RecursionError) as exc:
        # File or resolution errors are local to the revision. I/O errors are not.
        return {"status": "error", "stage": "snapshot", **_message(exc)}


def _summary(rec: dict) -> dict:
    n = len(rec.get("nodes", ()))
    resolution = rec.get("resolution", {})
    return {
        "pc_status": rec["status"],
        "snapshot_sha": rec["sha"],
        "n_files": n if n or rec["status"] == "empty" else None,
        "edges": len(rec["links"]) if n else None,
        "pairs": rec.get("pairs"),
        "pc": rec["pairs"] / (n * n) if n else None,
        "parse_issues": len(rec["issues"]) if n else None,
        "shadowed_count": len(rec["shadowed_files"]) if n else None,
        "root_path": rec.get("root_path"),
        "source_root": rec.get("source_root"),
        "source_roots": resolution.get("roots"),
        "root_reason": resolution.get("reason"),
        "root_ambiguous": True
        if rec.get("error_type") == "ambiguous_module"
        else resolution.get("ambiguous"),
        "resolved_imports": resolution.get("resolved_imports"),
        "suspicious_imports": resolution.get("suspicious_imports"),
        "stage": rec.get("stage"),
        "error_type": rec.get("error_type"),
        "detail": rec.get("detail"),
    }


def _commit_summary(report: CrossModuleReport) -> dict:
    return {
        **asdict(report),
        "share": report.share,
        "conditional_share": report.conditional_share,
        "multi_file_share": report.multi_file_share,
    }


def _plan(repo: Repository, settings: dict) -> dict:
    plan = plan_months(repo, settings["start"], settings["end"])
    return {
        "tip": plan.tip,
        "targets": {
            month: [v[0], v[1].isoformat()] if v else None for month, v in plan.targets.items()
        },
    }


def _load_plan(directory: Path, months: list[str]) -> dict | None:
    path = directory / "plan.json.gz"
    if not path.exists():
        if any(p.name != "settings.json.gz" for p in directory.glob("*.json.gz")):
            raise CacheMismatch("Missing plan for cached data. Use a new run directory.")
        return None
    plan = _read_metadata(path)
    try:
        if not _OID.fullmatch(plan["tip"]) or list(plan["targets"]) != months:
            raise ValueError
        for month, target in plan["targets"].items():
            if target is None:
                continue
            oid, timestamp = target
            if not _OID.fullmatch(oid) or datetime.fromisoformat(timestamp).isoformat()[:7] > month:
                raise ValueError
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise CacheMismatch("Invalid cached plan. Use a new run directory.") from exc
    return plan


def _load_changes(path: Path, plan: dict) -> dict:
    data = _read_metadata(path)
    rows = data.get("months")
    if (
        data.get("tip") != plan["tip"]
        or not isinstance(rows, dict)
        or rows.keys() != plan["targets"].keys()
    ):
        raise CacheMismatch("Commit summaries do not match the cached plan")
    for row in rows.values():
        try:
            eligible, multi, cross = row["eligible"], row["multi_file"], row["cross_module"]
            if not all(type(n) is int for n in (eligible, multi, cross)):
                raise ValueError
            levels = row["by_depth"]
            if not isinstance(levels, dict) or not eligible >= multi >= cross >= 0:
                raise ValueError
            # JSON object keys are strings. Restore the report's integer depths.
            depths = {int(k): n for k, n in levels.items()}
            if any(k < 1 or type(n) is not int or n < 1 for k, n in depths.items()):
                raise ValueError
            report = CrossModuleReport(eligible, multi, cross, depths)
            if len(depths) != len(levels) or sum(depths.values()) != cross:
                raise ValueError
            row["by_depth"] = depths
            if row != _commit_summary(report):
                raise ValueError
        except (KeyError, TypeError, ValueError) as exc:
            raise CacheMismatch("Invalid cached commit summary") from exc
    return rows


def _run(job: dict, tmp: Path) -> dict:
    def stage(name: str) -> None:
        (tmp / "stage").write_text(name, encoding="ascii")

    stage("preflight")
    spec = job["settings"]
    conf = spec["config"]
    recovery = conf["on_syntax_error"] == "recover"
    if recovery:
        check_recovery()
    settings = dict(
        spec,
        schema=SCHEMA,
        algorithm="cem-0.4.0-1",
        python=platform.python_version(),
        parsers={p: version(p) for p in ("tree-sitter", "tree-sitter-python")} if recovery else {},
    )
    cache = GraphCache(Path(job["cache"]), job["key"], job["reserve"])
    stage("cache")
    cache._init(settings)
    plan_file = cache.directory / "plan.json.gz"
    changes_file = cache.directory / "commits.json.gz"
    plan = _load_plan(cache.directory, _month_range(spec["start"], spec["end"])[2])
    changes = {}
    if plan and spec["include_commits"] and changes_file.exists():
        changes = _load_changes(changes_file, plan)
    summaries = {}
    if plan:
        for target in plan["targets"].values():
            if target and target[0] not in summaries:
                rec = cache._lookup(target[0], job["retry_errors"])
                if rec:
                    summaries[target[0]] = _summary(rec)
                del rec
    hits = len(summaries)
    needed = not plan or any(item and item[0] not in summaries for item in plan["targets"].values())
    # A complete cache can be read even when the working tree is gone.
    if needed or (spec["include_commits"] and not changes):
        source = (
            clone_github(
                spec["github"], branch=spec["branch"], temp_dir=tmp, timeout=job["timeout"]
            )
            if spec["github"]
            else nullcontext(Path(spec["path"]))
        )
        if spec["github"]:
            stage("clone")
        with source as path:
            stage("plan")
            repo = _repo(conf, path)
            if plan is None:
                plan = _plan(repo, settings)
                _write(plan_file, plan, cache.reserve_bytes)
            else:
                if _is_shallow(repo):
                    raise ValueError("A full Git history is required")
                _git(repo, "cat-file", "-e", plan["tip"] + "^{commit}")
            repo = replace(repo, ref=plan["tip"])
            if spec["include_commits"] and not changes:
                stage("commits")
                reports = analyze_cross_module_history(repo, spec["start"], spec["end"])
                changes = {m: _commit_summary(r) for m, r in reports.items()}
                _write(changes_file, {"tip": plan["tip"], "months": changes}, cache.reserve_bytes)
            for month, target in plan["targets"].items():
                if target is None or target[0] in summaries:
                    continue
                oid, ts = target
                stage("snapshot")
                record = _analyze(repo, month, oid, ts)
                stage("cache")
                cache._save(oid, record)
                del record
                summaries[oid] = _summary(cache.record(oid))
    rows = []
    for month, target in plan["targets"].items():
        pc = summaries[target[0]] if target else _summary({"status": "no_revision", "sha": None})
        rows.append(
            dict(key=job["key"], month=month, tip=plan["tip"], **changes.get(month, {}), **pc)
        )
    stage("export")
    _write(cache.directory / "monthly.json.gz", rows, cache.reserve_bytes)
    return {
        "status": "with_errors" if any(r["pc_status"] == "error" for r in rows) else "complete",
        "computed": len(summaries) - hits,
        "reused": hits,
    }


def main() -> None:
    base = Path.cwd()
    job = json.loads((base / "task.json").read_text(encoding="utf-8"))
    limits = {}
    try:
        (base / "stage").write_text("limits")
        limits = configure_limits(job["memory_mib"], job["git_memory_mib"])
        (base / "limits.json").write_text(json.dumps(limits))
        result = _run(job, base)
    except Exception as exc:  # noqa: BLE001 - report any project failure to the supervisor
        result = {"status": "failed", **_message(exc)}
    result.update(limits)
    result.update(worker_peaks())
    (base / "out.json").write_text(json.dumps(result), encoding="utf-8")


if __name__ == "__main__":
    main()
