# Metric reference

[Quick start](../README.md) · [Scope and imports](#scope-source_root-and-src) · [Propagation cost](#propagation-cost) · [Cross-module commits](#cross-module-commits)

## Shared API

Both modules expose the same three operations. Import the functions from
`code_evolution_metrics` or from the corresponding submodule.

| Function | Arguments | Return type |
| --- | --- | --- |
| `analyze_propagation_cost` | `(repo, month, *, ref=None)` | `PropagationCostReport` |
| `analyze_cross_module_commits` | `(repo, month, *, ref=None)` | `CrossModuleReport` |
| `analyze_propagation_cost_history` | `(repo, start, end, *, ref=None)` | `dict[str, PropagationCostReport \| None]` |
| `analyze_cross_module_history` | `(repo, start, end, *, ref=None)` | `dict[str, CrossModuleReport]` |
| `calculate_propagation_cost` | `(repo, month, *, ref=None)` | `float` |
| `calculate_cross_module_share` | `(repo, month, *, ref=None)` | `float \| None` |

A string or `Path` selects the whole local repository with default exclusions
and static imports. For more control, construct a `Repository` with an
explicit `scope` and `dependency_strategy`. A function's `ref=` argument
overrides `repo.ref` for that call only.

```python
from code_evolution_metrics import (
    DependencyStrategy, Directory, Repository, Scope,
    analyze_propagation_cost, analyze_propagation_cost_history,
    analyze_cross_module_history, calculate_cross_module_share,
)

repo = Repository(
    "target",
    scope=Scope.REPOSITORY,
    dependency_strategy=DependencyStrategy.IMPORTS,
)
```

All dates are UTC calendar months in `YYYY-MM` format. A history call
returns a dictionary in chronological order with both endpoints included.
An invalid month or reversed interval raises `ValueError`.

| Month | Propagation cost history | Cross-module history |
| --- | --- | --- |
| No commit yet | `None` | Zero counts and `share=None` |
| No new commits | Same result as the preceding month | Zero counts and `share=None` |
| No eligible files at month-end | `None` | Counts still reflect eligible changes during the month, including deletions |
| Eligible commits, all within single directories | Depends on the import graph | `share=0.0` |

Both metrics resolve `repo.ref` (a branch, tag or commit SHA) or default to
`origin/HEAD` when available, falling back to `HEAD`. Use the same fixed
**history tip** for both metrics across a study. Record that SHA separately
from the **snapshot commit** returned by propagation cost. A side-branch
commit reachable from the tip may have a committer date earlier than the
month in which it was merged.

## Scope, source_root and src

[Multiple directories, package prefixes, diagnostics and migration](import-resolution.md)


| Setting | Meaning | Applies to |
| --- | --- | --- |
| `scope=Scope.REPOSITORY` | Select eligible files across the repository | Both metrics |
| `scope=Directory("src")` | Select eligible files below the actual directory named `src/` | Both metrics |
| `scope=Scope.AUTO` | Select a directory from a single snapshot | Propagation cost only |
| `source_root="src"` | Strip the `src/` path prefix when building Python module names | Propagation cost only |

`src` is a conventional directory name. `scope` determines which files count.
`source_root` determines what those files are called in imports. For example,
to analyze only the `datapipes` package in a local CHA clone, use

```python
package = Repository(
    "CHA",
    scope=Directory("src/openCHA/datapipes"),
    dependency_strategy=DependencyStrategy.IMPORTS,
    source_root="src",
)
```

The file `src/openCHA/datapipes/memory.py` is indexed as
`openCHA.datapipes.memory`. Its dependencies outside `datapipes` add no
nodes or edges. Without the explicit base, this layout also resolves to
`src` automatically. Set `source_root` explicitly to fix the import base
across snapshots or handle a nonstandard layout. Use `source_root="."`
to retain every path component, including a leading `src`.

- Both metrics consider regular `.py` files. The `test_dirs`, `test_files`
  and `exclude_dirs` tuples on `Repository` control exclusions such as
  tests, documentation, examples and build directories. Symlinks and
  submodules are skipped.
- For propagation cost, all selected files must lie under an explicit
  `source_root` after exclusions. Otherwise the library raises `ValueError`.
  To limit analysis to `src/`, select `Directory("src")`.
- For commits, a module is the file's immediate parent directory in Git.
  The metric ignores `source_root`, import resolution and syntax errors.
  A fixed scope keeps the selection rule consistent across commits.

## Propagation cost

```python
report = analyze_propagation_cost(repo, "2025-01")
print(report.commit, report.root_path, report.source_root)
print(f"{report.n} files, {report.edges} imports, {report.propagation_cost:.2%}")

snapshots = analyze_propagation_cost_history(repo, "2025-01", "2025-12")
for month, snapshot in snapshots.items():
    if snapshot is not None:
        print(month, snapshot.commit, snapshot.propagation_cost)
```

A single-month query raises `NoSnapshotError` when no commit exists by
month-end or no eligible files exist in that snapshot. The range function
keeps those months as `None` and continues. It resolves the history tip
once and walks the first-parent chain once. Months with the same commit
reuse the calculation and get independent report graphs. Each report's
`month` is the requested month, even if `committed_at` is earlier.

Git errors, invalid configuration and unhandled syntax errors still
raise exceptions. Use a full clone to distinguish missing history from a
project that did not yet exist.

The library follows first parents from the chosen tip to the first commit
at or before month-end UTC. A quiet month can reuse an earlier snapshot.
A partial clone may fetch missing objects. The working tree stays untouched.

`DependencyStrategy.IMPORTS` is the current graph strategy. Static imports
inside functions and conditionals count. Dynamic imports and dependencies
outside the selected files are omitted. Use
`calculate_propagation_cost(repo, "2025-01")` for just the fraction or read `report.propagation_cost` from an
existing report to avoid running the analysis twice.

### Inspect a PropagationCostReport

- `commit`, `committed_at` and `root_path` identify the snapshot and selected directory.
- `scope`, `source_root` and `dependency_strategy` record the requested scope,
  resolved import base and graph strategy.
- `graph` maps each file to its internal dependencies. `n` counts files
  and `edges` counts direct dependencies between distinct files.
- `pairs` counts reachable ordered pairs, including each file itself.
  `propagation_cost` equals `pairs / n**2`.
- `excluded_tests` and `excluded_other` list excluded Python files in scope.
  `issues` records partially parsed files when recovery is enabled.

### Automatic selection

`Scope.AUTO` prefers `src/` with eligible files, then a top-level package
matching the project name in `pyproject.toml`, then a single top-level
package with `__init__.py`. Multiple remaining candidates raise `ValueError`.
With no candidates, selection falls back to the repository root. There is
no file coverage threshold.

`RootPolicy.AUTO` uses explicit overrides followed by supported static
packaging metadata. The fallback heuristic and `RootPolicy.LEGACY`
look for an enclosing `src/` that is not itself a package, then follow the chain of package
`__init__.py` files in the selected commit, including parents outside the
scope. In a whole repository mixing top-level files and a non-package
`src/`, the heuristic strips `src/` only from files under it and reports
`source_root=None`.

### In-memory graphs

```python
from code_evolution_metrics.propagation_cost import import_graph, propagation_cost_from_graph

graph = import_graph({
    "app.py": b"import service",
    "service.py": b"from storage import save",
    "storage.py": b"def save(): pass",
})
assert propagation_cost_from_graph(graph) == 6 / 9
```

The files reach three, two and one files respectively. You can also supply
your own graph with a key for every vertex, including sinks. An empty graph
raises `NoSnapshotError`. The implementation groups strongly connected
components and combines reachable file sets as bit masks in blocks.
`dependency_matrix(graph, transitive=True)` explicitly builds a quadratic
matrix in graph iteration order. Use `False` for direct edges.

For a snapshot obtained from `read_snapshot`, use
`import_graph(snapshot.sources, source_roots=snapshot.source_roots)`.
Both `import_graph` and `module_index` accept the legacy `root` hint for
automatic detection. Pass only one of `root`, `source_root` and `source_roots`.
In-memory calls cannot discover Git metadata. Use `report.resolution` for
a snapshot’s chosen mappings and import counts. A single `source_root` is
`None` for layouts that require multiple roots or a package prefix.

### Duplicate module names

By default, two files with the same import name raise
`AmbiguousModuleError` (a subclass of `ValueError`). Set
`module_conflict=ModuleConflict.PREFER_PACKAGE` on `Repository`,
`import_graph` or `module_index` to resolve imports of `x` to
`x/__init__.py` when its sibling `x.py` also exists. Both files contribute
to the denominator and keep their outgoing imports. A report lists the
shadowed paths in `shadowed_files`. Other collisions still raise.

### Syntax errors

The default `SyntaxErrorStrategy.RAISE` propagates the first Python
`SyntaxError`. For optional recovery, install `python -m pip install ".[recovery]"`
from a checkout or run the following IPython cell.

```python
%pip install "code-evolution-metrics[recovery] @ git+https://github.com/alexeynau/code-evolution-metrics.git"
```

```python
from code_evolution_metrics import SyntaxErrorStrategy

recovering = Repository(
    "target",
    scope=Scope.REPOSITORY,
    dependency_strategy=DependencyStrategy.IMPORTS,
    on_syntax_error=SyntaxErrorStrategy.RECOVER,
)
report = analyze_propagation_cost(recovering, "2025-01")
for issue in report.issues:
    print(issue.path, issue.line, issue.message, issue.import_lines)
```

Tree-sitter locates complete import statements and Python parses them
individually. Partial results may miss dependencies. The numeric shortcut
warns on partial recovery. A damaged import or missing recovery dependencies
can raise `ImportRecoveryError`.

## Cross-module commits

`analyze_cross_module_history` walks the history once for an inclusive
range of months. It returns an ordered dictionary keyed by `YYYY-MM`,
including months with no eligible commits.

```python
history = analyze_cross_module_history(repo, "2025-01", "2025-12")
for month, counts in history.items():
    print(month, counts.eligible, counts.cross_module, counts.share, counts.by_depth)

# For a single month and just the fraction, a local path also works.
share = calculate_cross_module_share("target", "2025-01")
```

A shallow clone or `Scope.AUTO` raises `ValueError`. Use a full clone and a
fixed scope for the entire interval.

### Reading a CrossModuleReport

| Field | Definition |
| --- | --- |
| `eligible` | Non-merge commits changing at least one eligible Python file |
| `multi_file` | Eligible commits changing at least two distinct eligible files |
| `cross_module` | Eligible commits touching at least two distinct immediate parent directories |
| `share` | `cross_module / eligible` |
| `conditional_share` | `cross_module / multi_file` |
| `multi_file_share` | `multi_file / eligible` |
| `by_depth` | Counts of cross-module commits grouped by the first differing directory level |

A zero denominator gives `None`. A month with eligible commits and no
cross-module changes has `share == 0.0`. Each commit contributes at most
once to each count. The sum of `by_depth` equals `cross_module`.

Depth starts at 1 from the repository root, even for a directory scope.
A parent and a subdirectory count as distinct modules. For example,
`src/a.py` and `src/core/b.py` first differ at depth 2. Use
`first_divergence(paths)` on already filtered paths or `summarize_commits`
on groups of rename-resolved paths without accessing Git.

```python
from code_evolution_metrics import summarize_commits

summary = summarize_commits([
    ["src/app/a.py", "src/app/b.py"],
    ["src/app/a.py", "src/db/store.py", "src/web/view.py"],
    ["src/app/a.py", "tests/test_a.py"],
    ["README.md"],
])
assert (summary.eligible, summary.multi_file, summary.cross_module) == (3, 2, 1)
assert summary.share == 1 / 3
assert summary.conditional_share == 1 / 2
assert summary.by_depth == {2: 1}
```

### History and change rules

The history walk uses **committer time** in UTC. It includes root commits
and non-merge commits from all branches reachable from the chosen tip.
Merge commits themselves are excluded. Git detects renames at 50%
similarity before scope and exclusion filters run. A rename counts the new
regular Python path if available, otherwise the old Python path. Deletions
use the old path. A mode-only change with unchanged file contents is ignored.

This measure adapts the low-level package view and cross-module change
criterion of [Kouroshfar et al., MSR 2015, sections IV.A and V.A](https://doi.org/10.1109/MSR.2015.30).
The observation is a commit. A change to three directories still counts
once. The metric does not estimate repeated coupling between pairs of files.

## Installation and migration

For offline installation, upload the wheel to the notebook environment
and use `%pip install ./code_evolution_metrics-0.4.0-py3-none-any.whl`.
The base package has no third-party runtime dependencies. Git is only
required for repository analysis.

Compared with `v0.2.0-alpha1`, version 0.3.0 adds propagation cost history,
local paths and `ref=` in both modules, plus a [repository pipeline](pipeline.md).
Existing single-month calls still work.

**Migrating from 0.1.x** — The distribution is now `code-evolution-metrics`
and the Python package is `code_evolution_metrics`. Replace
`from propagation_cost import ...` with
`from code_evolution_metrics.propagation_cost import ...`. The two packages
have different installation names, so an old installation may still exist
in the same environment.

## Development

From a virtual environment in the library checkout, run

```bash
python -m pip install -e ".[test]"
python -m pytest -q
python -m pip install -e ".[test,recovery]"
python -m pytest -q
```

Tests use local Git fixtures and require no network access.
`python -m unittest discover -s tests -v` runs the original metric suite.
Use pytest for the full suite including the pipeline.
