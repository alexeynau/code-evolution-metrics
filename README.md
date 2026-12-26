# Code Evolution Metrics

Measure two properties of a Python project from its Git history. Both metrics
use UTC calendar months and work without checking out or running the code.

| Module | What it measures | Time window |
| --- | --- | --- |
| [`propagation_cost`](#propagation-cost) | Fraction of ordered file pairs connected by a direct or indirect import path, including self-pairs | A single snapshot at month-end |
| [`cross_module_commits`](#cross-module-commits) | Fraction of eligible commits touching Python files in different directories | All eligible commits in the month |

## Install

Requires Python 3.11 or later. Git is required for repository analysis.
The base package has no third-party runtime dependencies. From a checkout
of this library, run `python -m pip install .`.

In a hosted Jupyter notebook with Git and network access, install from the
library's GitHub URL in an IPython cell. Use a revision containing version
0.2.0 or later for the two-module API.

```python
%pip install "git+https://github.com/alexeynau/code-evolution-metrics.git"
```

For reproducibility, append `@<full-commit-SHA>` after `.git` to pin the
library revision. For offline installation, upload the wheel and run
`%pip install ./code_evolution_metrics-0.2.0-py3-none-any.whl`.

**Migrating from 0.1.x** — The distribution is now `code-evolution-metrics`
and the Python package is `code_evolution_metrics`. Replace
`from propagation_cost import ...` with
`from code_evolution_metrics.propagation_cost import ...`. The two packages
have different installation names, so an old installation may still exist
in the same environment.

## Measure both metrics

Use a full Git clone of the project under study. The example assumes a
local clone named `target` with Python files by January 2025. In a notebook
you can create it with `!git clone https://github.com/OWNER/PROJECT.git target`
after substituting the project owner and name.

```python
from code_evolution_metrics import DependencyStrategy, Directory, Repository, Scope
from code_evolution_metrics.propagation_cost import analyze_propagation_cost
from code_evolution_metrics.cross_module_commits import analyze_cross_module_commits

repo = Repository(
    "target",
    scope=Scope.REPOSITORY,
    dependency_strategy=DependencyStrategy.IMPORTS,
)
month = "2025-01"
snapshot = analyze_propagation_cost(repo, month)
changes = analyze_cross_module_commits(repo, month)

print(snapshot.commit, snapshot.root_path, snapshot.source_root)
print(f"Propagation cost: {snapshot.propagation_cost:.2%}")
print(f"Cross-module commits: {changes.cross_module} of {changes.eligible}")
if changes.share is not None:
    print(f"Cross-module share: {changes.share:.2%}")
```

Both metrics resolve `repo.ref` (a branch, tag or commit SHA) or default to
`origin/HEAD` when available, falling back to `HEAD`. Use the same fixed
**history tip** for both metrics across a study. Record that SHA separately
from the **snapshot commit** returned by propagation cost. A side-branch
commit reachable from the tip may have a committer date earlier than the
month in which it was merged.

### Scope, source_root and src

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

## Cross-module commits

`analyze_cross_module_history` walks the history once for an inclusive
range of months. It returns an ordered dictionary keyed by `YYYY-MM`,
including months with no eligible commits.

```python
from code_evolution_metrics.cross_module_commits import (
    analyze_cross_module_history,
    calculate_cross_module_share,
)

history = analyze_cross_module_history(repo, "2025-01", "2025-12")
for month, counts in history.items():
    print(month, counts.eligible, counts.cross_module, counts.share, counts.by_depth)

# For a single month and just the fraction, a local path also works.
share = calculate_cross_module_share("target", "2025-01")
```

All three Git functions accept a path or a `Repository`. A path uses the
whole repository and default exclusions. The optional `ref=` argument
overrides `repo.ref`. Pass a `Repository` to customize filters or select
a `Directory`. A shallow clone or `Scope.AUTO` raises `ValueError`.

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
from code_evolution_metrics.cross_module_commits import summarize_commits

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

## Propagation cost

The library follows first parents from the chosen tip to the first commit
at or before month-end UTC. A quiet month can reuse an earlier snapshot.
Missing history or no eligible files raises `NoSnapshotError`. A partial
clone may fetch missing objects. The working tree stays untouched.

`DependencyStrategy.IMPORTS` is the current graph strategy. Static imports
inside functions and conditionals count. Dynamic imports and dependencies
outside the selected files are omitted. Use `calculate_propagation_cost(repo,
"2025-01")` for just the fraction or read `report.propagation_cost` from an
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

When `source_root` is omitted, the library looks for an enclosing `src/`
that is not itself a package, then follows the chain of package
`__init__.py` files in the selected commit, including parents outside the
scope. In a whole repository mixing top-level files and a non-package
`src/`, automatic mode strips `src/` only from files under it and reports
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
`import_graph(snapshot.sources, source_root=snapshot.source_root)`.
Both `import_graph` and `module_index` accept the legacy `root` hint for
automatic detection. Pass only one of `root` and `source_root`.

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

## Development

From a virtual environment in the library checkout, run

```bash
python -m pip install -e ".[recovery]"
python -m unittest discover -s tests -v
```

The tests use temporary local Git repositories and require no network access.
