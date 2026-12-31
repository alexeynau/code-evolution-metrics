# Repository pipeline

Use `run` for repeated measurements across repositories. It needs Python
3.11+, Git, a POSIX host (Linux or macOS), permission to start subprocesses
and a private persistent cache with file locks and atomic file replacement.
The [metric functions](reference.md) work independently of the supervisor.

## Start in Jupyter

Install the [library](../README.md#install) in the kernel environment and
restart the kernel after upgrading. Check which copy Python imports if an
older notebook directory contains its own `code_evolution_metrics` folder.

```python
from importlib.metadata import version
import code_evolution_metrics as cem
from code_evolution_metrics.pipeline import Limits, Project, run

print(version("code-evolution-metrics"), cem.__file__)
```

Replace `"target"` with a full local clone. Use a stable project key and
a writable cache directory. Each project runs in a separate process.
The example keeps commit selection in the notebook.

```python
config = cem.Repository("target", cem.Scope.REPOSITORY, cem.DependencyStrategy.IMPORTS)
jobs = [Project("project-7", config)]
results = run(
    jobs, "2025-01", "2025-12",
    cache_dir="cache/run-01", limits=Limits(workers=1),
    include_commits=False,
)
for result in results:
    print(result.key, result.status, result.computed, result.reused)
    if result.status in {"failed", "pending"}:
        print(result.error_type, result.detail)
        continue
    for row in result.rows():
        print(row["month"], row["pc"], row["pc_status"])
```

### Choose the commit source

- **External commits** — keep `include_commits=False`. For each project
  and UTC month, supply one list of repository-relative, rename-resolved
  paths per measured non-merge commit. Use the same fixed scope and filters
  as for propagation cost. Join the results by project key and month in
  the notebook. Preserve missing observations and failure reasons.
- **Git** — use `include_commits=True` (the default) to include all non-merge
  commits reachable from the pinned tip. The counts may differ from a
  measured subset. Graph snapshots always follow first parents.
  [How the metrics count files and commits](reference.md#history-and-change-rules)

```python
paths = [["src/a.py", "src/b/c.py"], ["README.md"], ["src/a.py"]]
report = cem.summarize_commits(paths, repo=config)
assert (report.eligible, report.cross_module, report.share) == (2, 1, 0.5)
assert cem.is_source_path("src/a.py", repo=config)
```

With no eligible commits, `share` is `None`. Commit counts support
`Scope.REPOSITORY` and `Directory(...)`. Use `Scope.AUTO` only for graphs.
[Scope selects files and source_root resolves imports](reference.md#scope-source_root-and-src).

### Optional settings

- `config = cem.without_vendor(config)` returns a new configuration.
  Apply it before constructing jobs and reuse it for external commits.
  The directory names in `code_evolution_metrics.utils.VENDOR_DIRS`
  are a heuristic. The default filters keep these directories.
- Syntax errors and duplicate module names are strict by default.
  [Package preference](reference.md#duplicate-module-names) and
  [syntax recovery](reference.md#syntax-errors) are independent choices.
  For recovery, install the recovery extra and set
  `on_syntax_error=cem.SyntaxErrorStrategy.RECOVER` on the repository.
  The pipeline calls `cem.check_recovery()` before cloning.
- For a temporary full, single-branch clone without checkout, use
  `Project("project-8", config, github="owner/repo", branch="origin/main")`.
  Only the configuration is reused. Its local path is ignored. Omit
  `branch` for the remote default. An explicit `config.ref` must be available
  in that clone. Local clones use `config.ref` if set, then
  `origin/HEAD` with a fallback to `HEAD`. A repository without any commit
  cannot supply a tip and fails the project.
- For individual operations, import `branch_name`, `clone_github` and
  `plan_months` from `code_evolution_metrics.git`. The clone context manager
  removes its temporary directory on exit. `plan_months(config, start, end)`
  returns a tip and a mapping of UTC months to (SHA, timestamp) or `None`.

## Read results

Results follow input order. `computed` and `reused` count distinct snapshot
commits. A quiet month can reuse the previous snapshot. During a run,
`.progress/KEY.json.gz` records the most recent finished attempt for each key.

| Project status | Meaning |
| --- | --- |
| `complete` | All months examined. Check individual snapshot statuses. |
| `with_errors` | At least one snapshot failed. Other rows remain available. |
| `failed` | Project error. Inspect `error_type` and `detail`. |
| `pending` | The supervisor paused before starting this project. |

`result.rows()` loads the latest completed summary from disk. It raises for
failed or pending attempts. Each row has `key`, `month`, `tip`, `snapshot_sha`,
`root_path`, `source_root`, `n_files`, `edges`, `pairs`, `pc`, `pc_status`,
`parse_issues`, `shadowed_count`, `error_type` and `detail`. With Git commits
enabled it also has the [commit report fields](reference.md#reading-a-crossmodulereport).

Rows include `source_roots`, `root_reason`, `root_ambiguous`,
`resolved_imports`, `suspicious_imports` and the failure `stage`.
Inspect [import diagnostics](import-resolution.md#read-the-evidence)
independently of parse status. A successful parse can still miss edges.

| `pc_status` | Meaning |
| --- | --- |
| `ok` | Parsed without recovery. The fraction includes all self-pairs. |
| `partial` | Numeric result with recovered imports. Inspect parser issues. |
| `no_revision` | No commit yet by month-end. |
| `empty` | Commit exists but no files qualify. |
| `error` | Snapshot failed. Inspect the error type and detail. |

The last three statuses have `pc=None`. For a successful snapshot, read
its graph without Git, including isolated files and parser diagnostics.

```python
from code_evolution_metrics.cache import GraphCache

cache = GraphCache("cache/run-01", "project-7")
# Pick a successful snapshot from a completed project.
row = next(r for r in results[0].rows() if r["pc"] is not None)
graph = cache.graph(row["snapshot_sha"])
assert cem.propagation_cost_from_graph(graph) == row["pc"]
issues = cache.record(row["snapshot_sha"])["issues"]
```

## Resume and resource limits

- Use unique short ASCII project keys without slashes. `STOP` is reserved.
  Each key pins its first tip, period, configuration, Python and parser
  versions, schema and algorithm. Use a new directory for new commits,
  changed settings or migration from older notebook caches.
- Repeat the same call to reuse compressed JSON graphs, even offline.
  Damaged graph records and missing commit summaries require the pinned
  source. Missing or invalid identity data can cause `CacheMismatch`.
  Restore a backup or use a fresh run directory. To retry cached snapshot
  errors, pass `retry_errors=True`. A different worker count is safe.
- Create an empty `STOP` file in the cache root to let active jobs finish.
  Remove it before resuming. Three consecutive project failures also pause
  scheduling. A controlled interruption removes temporary working folders.
  A machine crash can leave temporary files.
- Start with one worker. Compare `seconds`, `peak_kib` (Python),
  `git_peak_kib` (children) and `temp_peak_bytes` before increasing concurrency.
  See the measurement boundaries below.
- Defaults are 1,800 seconds per project, 2 GiB of temporary files per job
  and 3 GiB free on both cache and temporary volumes. Set `max_cache_bytes`
  for a run-wide cache budget. Time and disk guards use polling and can
  miss brief spikes. A full cache can still be read with `GraphCache`.

## Memory and failures

On Linux, `Limits(memory_mib=640)` preserves the shared per-process soft
address-space cap. Set `git_memory_mib` explicitly to override it for Git
and its descendants, or set only that option to limit Git alone. Both
budgets respect the original inherited soft ceiling. The separate cap is
applied in the child of the single-threaded worker before Git starts.
A mapping failure can be caused by an address-space limit even when
physical RAM is available. Use a container quota for an aggregate limit.

- On Linux, `peak_kib` reads the worker's post-exec `VmHWM` from procfs.
  `git_peak_kib` is the maximum sampled `VmHWM` of direct children named
  `git` (roughly every 20 ms while waiting). Short commands, helpers and
  late spikes may be missed.
- On macOS, the worker and child figures use the operating system's
  `ru_maxrss` converted from bytes. The child figure covers waited-for
  children. Both fields use KiB. Missing measurements are `None`.
  These peaks are separate and do not estimate simultaneous use.
- Check `ProjectResult.stage`, `error_type` and `detail` after failure.
  `requested_memory_mib` and `requested_git_memory_mib` record requests.
  `python_limit_bytes` and `git_limit_bytes` record the effective Linux
  budgets when known. Unlimited or unavailable values are `None`.
  Per-snapshot errors stay in monthly rows. A failed worker may exit before
  it can report measurements.

For a terminal run on local clones, see the [JSON Lines example](../examples/monthly_pipeline.py).

```bash
python examples/monthly_pipeline.py target another-clone --start 2025-01 --end 2025-12 --cache cache/run-02 --pc-only
```
