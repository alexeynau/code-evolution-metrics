"""Local Git fixtures only. No dashboard, network, or project code execution."""

import gzip
import json
import os
import shutil
import subprocess
import unittest
from unittest.mock import patch

try:
    import pytest
except ModuleNotFoundError:
    raise unittest.SkipTest("Install the test extra to run the pipeline tests") from None

import code_evolution_metrics as cem
from code_evolution_metrics.cache import GraphCache, _write
from code_evolution_metrics.git import branch_name, clone_github, plan_months
from code_evolution_metrics.pipeline import Limits, Project, run

POSIX = pytest.mark.skipif(os.name != "posix", reason="POSIX process groups")
WINDOW = ("2023-12", "2024-03")


def git(path, *args, day="2024-01-02"):
    stamp = day + "T12:00:00+00:00"
    return subprocess.run(
        [
            "git",
            "-C",
            str(path),
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=demo@example.invalid",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        check=True,
        text=True,
        capture_output=True,
        env={**os.environ, "GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp},
    ).stdout.strip()


def commit(root, message, day):
    git(root, "add", "-A")
    git(root, "commit", "-qm", message, day=day)
    return git(root, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path):
    p = tmp_path / "input"
    p.mkdir()
    git(p, "init", "-q", "-b", "main")
    for name in ("pkg", "tests", "_vendor"):
        (p / name).mkdir()
    (p / "a.py").write_text("import pkg.b\n")
    (p / "pkg/b.py").write_text("pass\n")
    (p / "pkg/c.py").write_text("pass\n")
    (p / "tests/test_file.py").write_text("import a\n")
    (p / "_vendor/third.py").write_text("import a\n")
    commit(p, "root and package", "2024-01-02")
    (p / "pkg/b.py").write_text("import pkg.c\n")
    commit(p, "one file", "2024-03-03")
    return p


def local(key, repo):
    return Project(key, cem.without_vendor(repo))


def limits(**kwargs):
    return Limits(min_free_bytes=0, **kwargs)


def test_branch_path_and_guardrails():
    for ref in ("origin/release/stable", "release/stable", "refs/remotes/origin/release/stable"):
        assert branch_name(ref) == "release/stable"
    assert branch_name("refs/heads/origin/x") == "origin/x"
    for ref in ("--branch", "", "origin/", "HEAD"):
        with pytest.raises(ValueError):
            branch_name(ref)
    for name in ("../x", "a/.", "a/b/c", "https://example.invalid/x"):
        with pytest.raises(ValueError), clone_github(name):
            pytest.fail("invalid owner/repo accepted")


def test_git_clone_lifecycle(repo, tmp_path):
    git(repo, "branch", "release/stable")
    original = subprocess.run

    def redirect(args, **kw):
        assert args[-2] == "https://github.com/acme/demo.git"
        assert args[args.index("--branch") + 1] == "release/stable"
        assert "--no-checkout" in args and "--single-branch" in args
        assert "--depth" not in args
        return original([*args[:-2], str(repo), args[-1]], **kw)

    with (
        patch("code_evolution_metrics.git.subprocess.run", side_effect=redirect),
        pytest.raises(LookupError),
        clone_github("acme/demo", branch="origin/release/stable", temp_dir=tmp_path) as clone,
    ):
        assert (clone / ".git").exists() and not (clone / "a.py").exists()
        raise LookupError("injected failure")
    assert not clone.exists() and repo.exists()


def test_filters_are_opt_in(repo):
    original = cem.Repository(repo, cem.Scope.REPOSITORY, cem.DependencyStrategy.IMPORTS)
    filtered = cem.without_vendor(original)
    assert cem.is_source_path("a/_VENDOR/file.py", repo=original)
    assert not cem.is_source_path("a/_VENDOR/file.py", repo=filtered)
    assert not cem.is_source_path("x/tests/file.py", repo=filtered)
    assert cem.without_vendor(filtered) == filtered
    assert cem.summarize_commits([["x/a.py", "_vendor/y.py"]], repo=filtered).cross_module == 0
    assert "vendor" not in original.exclude_dirs


@pytest.mark.parametrize("reverse", [True, False])
def test_sibling_policy_keeps_both_sources_and_outgoing_imports(reverse):
    files = {
        "pkg/x.py": b"from . import y",
        "pkg/x/__init__.py": b"import z",
        "pkg/y.py": b"",
        "a.py": b"import pkg.x",
        "z.py": b"",
    }
    if reverse:
        files = dict(reversed(files.items()))
    with pytest.raises(cem.AmbiguousModuleError):
        cem.propagation_cost.import_graph(files)
    shadowed = []
    g = cem.propagation_cost.import_graph(
        files,
        module_conflict=cem.ModuleConflict.PREFER_PACKAGE,
        shadowed_files=shadowed,
    )
    assert set(g) == set(files)
    assert g["a.py"] == {"pkg/x/__init__.py"}
    assert g["pkg/x.py"] == {"pkg/y.py"}
    assert g["pkg/x/__init__.py"] == {"z.py"}
    assert shadowed == ["pkg/x.py"]


def test_unrelated_conflicts_never_silently_resolved():
    with pytest.raises(cem.AmbiguousModuleError):
        cem.propagation_cost.import_graph(
            {"src/a.py": b"", "a.py": b""},
            module_conflict=cem.ModuleConflict.PREFER_PACKAGE,
        )


def test_shallow_rejected(repo, tmp_path):
    target = tmp_path / "shallow"
    git(tmp_path, "clone", "--depth=1", "-q", repo.as_uri(), str(target))
    with pytest.raises(ValueError, match="full Git history"):
        plan_months(target, *WINDOW)


def test_cache_write_is_atomic(tmp_path):
    f = tmp_path / "test.json.gz"
    _write(f, {"old": True})
    with pytest.raises(OSError):
        _write(f, {"new": True}, reserve=10**30)
    assert json.loads(gzip.decompress(f.read_bytes())) == {"old": True}
    assert not list(tmp_path.glob("*.part"))
    with pytest.raises(ValueError):
        GraphCache(tmp_path, "../escape")


@POSIX
def test_months_match_public_020_and_reuse_without_local_repo(repo, tmp_path):
    job = local("p", repo)
    cache = tmp_path / "cache"
    plan = plan_months(job.repo, *WINDOW)
    assert plan.targets["2023-12"] is None
    assert plan.targets["2024-01"] == plan.targets["2024-02"]
    expected = cem.analyze_propagation_cost_history(job.repo, *WINDOW, ref=plan.tip)
    changes = cem.analyze_cross_module_history(job.repo, *WINDOW, ref=plan.tip)
    (first,) = run([job], *WINDOW, cache_dir=cache, limits=limits())
    assert first.computed == 2 and first.status == "complete"
    rows = first.rows()
    assert [r["pairs"] if r["pc"] else None for r in rows] == [None, 4, 4, 6]
    assert [r["share"] for r in rows] == [None, 1, None, 0]
    for r in rows:
        pc = expected[r["month"]]
        assert r["share"] == changes[r["month"]].share
        assert r["by_depth"] == changes[r["month"]].by_depth
        if pc is not None:
            assert r["pc"] == pc.propagation_cost
            assert first.cache.graph(r["snapshot_sha"]) == pc.graph
            assert len(first.cache.graph(r["snapshot_sha"])) == 3
    shutil.move(repo, tmp_path / "detached")
    (second,) = run([job], *WINDOW, cache_dir=cache, limits=limits())
    assert second.computed == 0 and second.reused == 2
    assert second.rows() == rows


@POSIX
def test_corrupt_snapshot_recomputed_at_frozen_tip(repo, tmp_path):
    job = local("p", repo)
    kwargs = {"cache_dir": tmp_path / "cache", "limits": limits()}
    (first,) = run([job], *WINDOW, **kwargs)
    before = first.rows()
    (repo / "extra.py").write_text("pass")
    commit(repo, "new tip", "2024-03-15")
    first.cache._path(before[-1]["snapshot_sha"]).write_bytes(b"broken")
    (next_result,) = run([job], *WINDOW, **kwargs)
    assert next_result.reused == 1 and next_result.computed == 1
    assert next_result.rows() == before
    (stale,) = run([Project("p", repo)], *WINDOW, **kwargs)
    assert stale.error_type == "CacheMismatch"
    with pytest.raises(RuntimeError):
        stale.rows()


@POSIX
def test_parallel_matches_sequential_and_cleans_up(repo, tmp_path):
    src2 = tmp_path / "second"
    git(tmp_path, "clone", "-q", str(repo), str(src2))
    jobs = [local("a", repo), local("b", src2)]
    work = tmp_path / "work"
    work.mkdir()
    a = run(jobs, *WINDOW, cache_dir=tmp_path / "parallel", limits=limits(workers=2, temp_dir=work))
    b = run(jobs, *WINDOW, cache_dir=tmp_path / "serial", limits=limits())
    assert [r.key for r in a] == ["a", "b"]
    assert [r.rows() for r in a] == [r.rows() for r in b]
    assert not list(work.iterdir())
    assert (repo / "a.py").exists() and (src2 / "a.py").exists()


@POSIX
def test_isolated_failures_and_pc_only(repo, tmp_path):
    (repo / "a.py").write_text("import (\n")
    commit(repo, "broken", "2024-03-04")
    kwargs = {
        "cache_dir": tmp_path / "cache",
        "limits": limits(workers=2),
        "include_commits": False,
    }
    projects = [local("absent", tmp_path / "missing"), local("p", repo)]
    bad, good = run(projects, *WINDOW, **kwargs)
    assert bad.status == "failed"
    assert good.status == "with_errors"
    assert [r["pc_status"] for r in good.rows()] == ["no_revision", "ok", "ok", "error"]
    assert good.rows()[-1]["error_type"] == "SyntaxError"
    assert all("eligible" not in r for r in good.rows())
    (repeat,) = run([projects[1]], *WINDOW, retry_errors=True, **kwargs)
    assert repeat.computed == 1 and repeat.reused == 1


@POSIX
def test_stop_duplicate_and_disk_guards(repo, tmp_path):
    job = local("key", repo)
    path = tmp_path / "work"
    path.mkdir()
    (path / "STOP").touch()
    (paused,) = run([job], *WINDOW, cache_dir=path, limits=limits())
    assert paused.status == "pending" and paused.detail == "stop_requested"
    with pytest.raises(ValueError, match="Duplicate"):
        run([job, job], *WINDOW, cache_dir=path)
    (path / "STOP").unlink()
    (blocked,) = run([job], *WINDOW, cache_dir=path, limits=Limits(min_free_bytes=10**30))
    assert blocked.status == "pending" and blocked.detail == "disk_reserve"


@POSIX
def test_sibling_diagnostics_round_trip(repo, tmp_path):
    (repo / "a").mkdir()
    (repo / "a/__init__.py").write_text("pass")
    commit(repo, "sibling", "2024-03-04")
    cfg = cem.Repository(
        repo,
        cem.Scope.REPOSITORY,
        cem.DependencyStrategy.IMPORTS,
        module_conflict=cem.ModuleConflict.PREFER_PACKAGE,
    )
    (result,) = run([Project("one", cfg)], *WINDOW, cache_dir=tmp_path / "history", limits=limits())
    row = result.rows()[-1]
    assert row["shadowed_count"] == 1
    assert result.cache.record(row["snapshot_sha"])["shadowed_files"] == ["a.py"]


def test_preflight_has_explicit_message_if_dependency_missing():
    with (
        patch("code_evolution_metrics._imports.import_graph", side_effect=ImportError("absent")),
        pytest.raises(RuntimeError, match="recovery"),
    ):
        cem.check_recovery()


@POSIX
def test_progress_is_independent_of_graph_cache(repo, tmp_path):
    root = tmp_path / "run"
    (first,) = run([local("p", repo)], *WINDOW, cache_dir=root, limits=limits())
    assert first.computed == 2
    progress = json.loads(gzip.decompress((root / ".progress/p.json.gz").read_bytes()))
    assert progress["status"] == "complete" and progress["computed"] == 2
    (mismatch,) = run([Project("p", repo)], *WINDOW, cache_dir=root, limits=limits())
    assert mismatch.error_type == "CacheMismatch"
    assert json.loads(gzip.decompress((root / ".progress/p.json.gz").read_bytes())) == progress


@POSIX
def test_empty_graph_and_nonempty_graph_are_distinct(repo, tmp_path):
    git(repo, "rm", "-q", "a.py", "pkg/b.py", "pkg/c.py")
    commit(repo, "only tests and vendor", "2024-03-10")
    (r,) = run([local("p", repo)], *WINDOW, cache_dir=tmp_path / "run", limits=limits())
    assert [(row["pc_status"], row.get("n_files")) for row in r.rows()] == [
        ("no_revision", None),
        ("ok", 3),
        ("ok", 3),
        ("empty", 0),
    ]


@POSIX
def test_exclusive_run_lock_is_released(repo, tmp_path):
    from code_evolution_metrics.pipeline import _exclusive

    cache = tmp_path / "run"
    cache.mkdir()
    with _exclusive(cache), pytest.raises(RuntimeError, match="another pipeline"):
        run([local("p", repo)], *WINDOW, cache_dir=cache, limits=limits())
    (result,) = run([local("p", repo)], *WINDOW, cache_dir=cache, limits=limits())
    assert result.status == "complete"


@POSIX
def test_invalid_cache_never_repins_or_drops_months(repo, tmp_path):
    from code_evolution_metrics.cache import _read

    job = local("p", repo)
    kwargs = {"cache_dir": tmp_path / "cache", "limits": limits()}
    (first,) = run([job], *WINDOW, **kwargs)
    directory = first.cache.directory
    plan = directory / "plan.json.gz"
    commits = directory / "commits.json.gz"
    saved = _read(plan)
    changes = _read(commits)
    del changes["months"]["2024-01"]
    _write(commits, changes)
    (incomplete,) = run([job], *WINDOW, **kwargs)
    assert incomplete.error_type == "CacheMismatch"
    commits.unlink()
    _write(plan, dict(saved, tip="HEAD"))
    (invalid,) = run([job], *WINDOW, **kwargs)
    assert invalid.error_type == "CacheMismatch"
    plan.unlink()
    (repo / "extra.py").write_text("pass")
    commit(repo, "new tip", "2024-03-15")
    (missing,) = run([job], *WINDOW, **kwargs)
    assert missing.error_type == "CacheMismatch"
    assert not plan.exists()
    _write(plan, saved)
    (restored,) = run([job], *WINDOW, **kwargs)
    assert restored.reused == 2 and restored.rows()[-1]["tip"] == saved["tip"]
    assert restored.rows()[-1]["eligible"] == 1


def test_cache_namespace(tmp_path):
    from code_evolution_metrics.cache import CacheMismatch

    with pytest.raises(ValueError, match="STOP"):
        GraphCache(tmp_path, "stop")
    old = GraphCache(tmp_path, "project")
    old.directory.mkdir()
    (old.directory / "old-graph.json").write_text("{}")
    with pytest.raises(CacheMismatch):
        old._init({})


@POSIX
def test_remote_resume_without_git_and_bad_ref(repo, tmp_path, monkeypatch):
    # Exercise the actual git clone command with a local transport.
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", f"url.{repo.as_uri()}.insteadOf")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "https://github.com/acme/demo.git")
    job = Project("p", github="acme/demo", branch="origin/main")
    bad_ref = cem.Repository(
        repo, cem.Scope.REPOSITORY, cem.DependencyStrategy.IMPORTS, ref="absent"
    )
    kwargs = {"cache_dir": tmp_path / "cache", "limits": limits()}
    first, bad = run([job, Project("bad", bad_ref)], *WINDOW, **kwargs)
    assert first.computed == 2 and bad.status == "failed"
    monkeypatch.setenv("PATH", str(tmp_path / "no-executables"))
    (cached,) = run([job], *WINDOW, **kwargs)
    assert cached.reused == 2 and cached.rows() == first.rows()


@POSIX
@pytest.mark.parametrize("reason", ["timeout", "temp_limit", "disk_full"])
def test_failed_clone_cleanup(tmp_path, monkeypatch, reason):
    work = tmp_path / "work"
    work.mkdir()
    fake = tmp_path / "git"
    command = {
        "timeout": "exec /bin/sleep 20",
        "temp_limit": "/bin/dd if=/dev/zero of=pack bs=8192 count=1\nexec /bin/sleep 20",
        "disk_full": "echo 'fatal: No space left on device' >&2\nexit 128",
    }[reason]
    fake.write_text("#!/bin/sh\n" + command + "\n")
    fake.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path))
    guard = limits(temp_dir=work, timeout_s=0.5 if reason == "timeout" else 5, max_temp_bytes=4096)
    (result,) = run(
        [Project("p", github="acme/demo")], *WINDOW, cache_dir=tmp_path / "cache", limits=guard
    )
    assert result.status == "failed"
    if reason == "disk_full":
        assert "No space left" in result.detail
    else:
        assert result.error_type == reason
    assert not list(work.iterdir())


@POSIX
def test_interrupted_worker_can_resume(repo, tmp_path):
    import signal

    from code_evolution_metrics import pipeline

    work = tmp_path / "work"
    work.mkdir()
    job = local("p", repo)
    kwargs = {"cache_dir": tmp_path / "cache", "limits": limits(temp_dir=work)}
    start = pipeline._start

    def terminate(*args):
        active = start(*args)
        active.proc.send_signal(signal.SIGKILL)
        return active

    with patch.object(pipeline, "_start", side_effect=terminate):
        (failed,) = run([job], *WINDOW, **kwargs)
    assert failed.error_type == "worker_exit" and not list(work.iterdir())
    with (
        patch.object(pipeline.time, "sleep", side_effect=KeyboardInterrupt),
        pytest.raises(KeyboardInterrupt),
    ):
        run([job], *WINDOW, **kwargs)
    assert not list(work.iterdir())
    (recovered,) = run([job], *WINDOW, **kwargs)
    assert recovered.status == "complete" and len(recovered.rows()) == 4


@POSIX
def test_recovery_preflight_and_partial_results(repo, tmp_path):
    from importlib.util import find_spec

    (repo / "a.py").write_text("import pkg.b\nprint 'ok'\n")
    commit(repo, "old syntax", "2024-03-15")
    cfg = cem.Repository(
        repo,
        cem.Scope.REPOSITORY,
        cem.DependencyStrategy.IMPORTS,
        on_syntax_error=cem.SyntaxErrorStrategy.RECOVER,
    )
    kwargs = {"cache_dir": tmp_path / "cache", "limits": limits()}
    if not find_spec("tree_sitter") or not find_spec("tree_sitter_python"):
        with pytest.raises(RuntimeError, match="recovery"):
            run([Project("p", cfg, github="acme/demo")], *WINDOW, **kwargs)
        assert not kwargs["cache_dir"].exists()
        return
    (result,) = run([Project("p", cfg)], *WINDOW, **kwargs)
    row = result.rows()[-1]
    assert row["pc_status"] == "partial" and row["parse_issues"] == 1
    assert result.cache.graph(row["snapshot_sha"])["a.py"] == {"pkg/b.py"}


@POSIX
def test_algorithm_and_graph_metadata_are_checked(repo, tmp_path):
    from code_evolution_metrics.cache import _read

    job = local("p", repo)
    kwargs = {"cache_dir": tmp_path / "cache", "limits": limits()}
    (first,) = run([job], *WINDOW, **kwargs)
    rows = first.rows()
    assert rows[0].keys() == rows[-1].keys()
    path = first.cache._path(rows[-1]["snapshot_sha"])
    damaged = _read(path)
    del damaged["shadowed_files"]
    _write(path, damaged)
    (repaired,) = run([job], *WINDOW, **kwargs)
    assert repaired.rows() == rows and repaired.computed == 1
    settings = first.cache.directory / "settings.json.gz"
    _write(settings, dict(_read(settings), algorithm="old"))
    (rejected,) = run([job], *WINDOW, **kwargs)
    assert rejected.error_type == "CacheMismatch"


@POSIX
def test_nested_scope_and_source_root_survive_worker_boundary(repo, tmp_path):
    package = repo / "src/outer/inner"
    package.mkdir(parents=True)
    (package / "a.py").write_text("import outer.inner.b")
    (package / "b.py").write_text("pass")
    commit(repo, "nested sources", "2024-03-15")
    cfg = cem.Repository(
        repo, cem.Directory("src/outer/inner"), cem.DependencyStrategy.IMPORTS, source_root="src"
    )
    (result,) = run([Project("p", cfg)], *WINDOW, cache_dir=tmp_path / "cache", limits=limits())
    row = result.rows()[-1]
    assert (row["root_path"], row["source_root"]) == ("src/outer/inner", "src")
    assert (row["edges"], row["n_files"], row["pc"]) == (1, 2, 0.75)
    assert (row["eligible"], row["cross_module"]) == (1, 0)
