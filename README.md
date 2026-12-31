# Code Evolution Metrics

Measure Python dependencies and changes in a local Git repository without
checking out historical revisions or running project code.

- **Propagation cost** is the fraction of ordered file pairs connected by
  direct or indirect static imports at month-end. Each file reaches itself.
- **Cross-module share** is the fraction of eligible non-merge commits
  that change Python files in at least two different directories during a month.

## Install

Use Python 3.11+, Git and a full clone of the project under study.
To try 0.4.0 before publication, upload the wheel to Jupyter and run
`%pip install ./code_evolution_metrics-0.4.0-py3-none-any.whl`.
To install the current default branch from Git instead, run

```python
%pip install "git+https://github.com/alexeynau/code-evolution-metrics.git"
```

In a terminal, use `python -m pip` in place of `%pip`. From a checkout
of this library, run `python -m pip install .`.

## Choose a call

| Result | Propagation cost | Cross-module commits |
| --- | --- | --- |
| One report | `analyze_propagation_cost(repo, month)` | `analyze_cross_module_commits(repo, month)` |
| Monthly reports | `analyze_propagation_cost_history(repo, start, end)` | `analyze_cross_module_history(repo, start, end)` |
| One number | `calculate_propagation_cost(repo, month)` | `calculate_cross_module_share(repo, month)` |

All six functions accept a local path or a configured `Repository`, plus
an optional `ref=` branch, tag or commit SHA. A path selects the full
repository with default exclusions for tests and auxiliary files.

### One month

Replace `"target"` with the path to your clone. Choose a month when it
already contained eligible Python files.

```python
import code_evolution_metrics as metrics

repo = "target"
month = "2025-01"
snapshot = metrics.analyze_propagation_cost(repo, month)
changes = metrics.analyze_cross_module_commits(repo, month)
print(snapshot.propagation_cost, changes.share)
```

### A range of months

Both histories return dictionaries keyed by UTC month (`YYYY-MM`) in
chronological order, including both endpoints.

```python
start, end = "2025-01", "2025-12"
snapshots = metrics.analyze_propagation_cost_history(repo, start, end)
changes_by_month = metrics.analyze_cross_module_history(repo, start, end)

for key, report in snapshots.items():
    cost = report.propagation_cost if report is not None else None
    print(key, cost, changes_by_month[key].share)
```

A quiet month reuses the previous snapshot. If there is no commit yet or
no eligible file at month-end, the history entry is `None`. A single-month
propagation cost query raises `NoSnapshotError` in that case.
With no eligible commits, `share` is `None`. A share of `0.0` means eligible
commits occurred and all stayed within individual directories.

For reproducible studies, pin the library revision with `@<SHA>` after
`.git` and pass the same project tip via `ref=` to both metrics.

Version 0.4.0 reads import mappings from each commit. See
[import resolution and migration](docs/import-resolution.md) for multiple
source directories, diagnostics and the 0.3.0 compatibility mode.

For multiple repositories, use the [repository pipeline](docs/pipeline.md)
on Linux or macOS. It saves graphs by commit and resumes interrupted runs.
If your notebook already has commit data, pass `include_commits=False` and
use `summarize_commits` on your own groups of changed paths.

[Metric reference](docs/reference.md) · [Scope and source_root](docs/reference.md#scope-source_root-and-src) · [Development](docs/reference.md#development)
