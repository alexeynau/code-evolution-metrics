# Propagation Cost

Measure propagation cost from static imports between Python files.
Analyze a Git repository as of the end of a month, or pass source files
directly in memory. The library never imports or runs the analyzed code.

Requires Python 3.11 or later. The base package has no third-party runtime
dependencies. Repository analysis also requires Git on your PATH.

## Install

The distribution is `propagation-cost`. Import it as `propagation_cost`.
From a local checkout, run `python -m pip install .`.

In a hosted Jupyter notebook with an IPython kernel, replace `OWNER/REPO`
with the GitHub location of **this library** and run the following cell.

```python
%pip install "git+https://github.com/alexeynau/propogation_cost.git"
```

This requires Git, network access and permission to install packages in the
kernel environment. For reproducible runs, append `@<full-commit-SHA>` after
`.git`. If network access is restricted, upload a built wheel and run
`%pip install ./propagation_cost-0.1.1-py3-none-any.whl` instead.

## Try it without a repository

```python
from propagation_cost import import_graph, propagation_cost_from_graph

graph = import_graph({
    "app.py": b"import service",
    "service.py": b"from storage import save",
    "storage.py": b"def save(): pass",
})
print(f"{propagation_cost_from_graph(graph):.2%}")  # 66.67%
```

Each file reaches itself and every file it imports directly or indirectly.
Here, `app.py` reaches three files, `service.py` reaches two and `storage.py`
reaches one. Six of the nine ordered pairs are reachable, so propagation cost is 6/9.
The result is a fraction. An empty graph raises `NoSnapshotError`.

### How reachable pairs are counted

Files in a cycle can reach one another and share the same reachable files.
The library uses two iterative depth-first traversals (Kosaraju's algorithm)
to group mutually reachable files into strongly connected components.
The resulting graph of components has no cycles.

Starting with components that have no outgoing dependencies, the library
combines sets of reachable files using bitwise OR. Each file has its own
bit, so two paths to the same file count only once. A component containing
three files that can each reach seven files contributes 21 ordered pairs.
The count includes each file itself.

Large graphs are processed in blocks of destination files to limit the
memory used by bit sets. If every edge points to a file with no outgoing
edges, the count is simply the number of files plus the number of edges.
Neither approach needs a full dependency matrix. Requesting the matrix
explicitly with `dependency_matrix()` still takes quadratic space.

## Analyze a month in Git

The repository under study must be available to the Python process. In a
hosted notebook, clone it into the runtime once. Substitute the target
owner and project in this cell.

```python
!git clone https://github.com/OWNER/PROJECT.git target
```

Use a clone with enough history for the selected month. The example below
assumes the project already contained Python files in January 2025.

```python
from propagation_cost import (
    DependencyStrategy,
    Directory,
    Repository,
    Scope,
    analyze_propagation_cost,
    calculate_propagation_cost,
)

repo = Repository(
    "target",
    scope=Scope.REPOSITORY,
    dependency_strategy=DependencyStrategy.IMPORTS,
)
report = analyze_propagation_cost(repo, "2025-01")
print(report.commit, report.root_path)
print(f"{report.n} files, {report.edges} imports")
print(f"Propagation cost: {report.propagation_cost:.2%}")
```

If you only need a number, call `calculate_propagation_cost(repo, "2025-01")`.
If you already have the report, read `report.propagation_cost` to avoid
running the analysis twice.

Git history starts at `origin/HEAD` when available, otherwise at `HEAD`.
Pass `ref=` with a branch, tag or commit SHA to override it. The library
walks first parents to the first commit at or before the end of the month
in UTC. A quiet month can reuse an earlier commit. The working tree stays
untouched. Git may fetch missing objects in a partial clone.

### Choose the scope and dependency strategy

Every `Repository` requires both `scope` and `dependency_strategy`.
The scope selects files. The dependency strategy defines edges between
them. The same reachability calculation works on any directed graph.

| Scope | Files considered |
| --- | --- |
| `Scope.REPOSITORY` | All tracked Python files in the repository |
| `Directory("src")` | Only files under the specified repository-relative directory |
| `Scope.AUTO` | Automatically select a directory for this snapshot |

`DependencyStrategy.IMPORTS` is the only built-in strategy at present.
It records static Python imports, including those inside functions and
conditionals. Dynamic imports and dependencies outside the selection are
omitted. To measure a different relation, pass your own graph directly
to `propagation_cost_from_graph`. Include every vertex as a key, even
when it has no outgoing edges.

Automatic selection prefers `src/` with eligible files, then a top-level
package matching the project name in `pyproject.toml`, then a single
top-level package with `__init__.py`. Multiple remaining candidates raise
`ValueError`. With no candidates, the repository root is used.

All scopes exclude test files, test directories and auxiliary directories
such as `docs`, `examples` and `build`. Override the `test_files`, `test_dirs`
and `exclude_dirs` tuples on `Repository` to change those rules. Symlinks and
submodules are skipped. Missing history or an empty selection raises
`NoSnapshotError`.

For comparisons across months, keep the same explicit directory and
exclusions. Automatic selection can change with the file layout. The
library never expands the scope based on a coverage threshold.

### Resolve imports in a nested package

`scope` selects the files in the graph. The optional `source_root` sets the
repository-relative directory from which Python module names are built.
This example analyzes only the `datapipes` package in a local CHA clone.

```python
package = Repository(
    "CHA",
    scope=Directory("src/openCHA/datapipes"),
    dependency_strategy=DependencyStrategy.IMPORTS,
    source_root="src",
)
report = analyze_propagation_cost(package, "2026-11")
```

The file `src/openCHA/datapipes/memory.py` is indexed as
`openCHA.datapipes.memory`. Imports of files outside `datapipes` add no
nodes or edges. An explicit `source_root` must contain every selected file
after exclusions, or the library raises `ValueError`. Use `source_root="."`
to keep all path components, including a leading `src`.

If you omit `source_root`, the library looks for an enclosing `src/` that
is not itself a package. Otherwise it follows the chain of package
`__init__.py` files in the selected commit, including parents outside the
scope. Set the base explicitly for nonstandard layouts or namespace packages
without package markers. For a whole repository mixing top-level files and
a non-package `src/`, automatic mode strips `src/` only from files under it
and reports `source_root=None`.

To reproduce a snapshot's module names in memory, use
`import_graph(snapshot.sources, source_root=snapshot.source_root)`.
Both `import_graph` and `module_index` still accept `root` as a directory
hint for automatic detection. Use only one of `root` and `source_root`.

### Inspect the result

- `report.commit`, `report.committed_at` and `report.root_path` identify the snapshot and scope.
- `report.source_root` and `snapshot.source_root` record the resolved import base.
- `report.scope` records the requested scope, including `Scope.AUTO` when used.
  `report.dependency_strategy` records how the graph was built.
- `report.graph` maps each file to its direct internal dependencies.
- `report.pairs` counts reachable ordered pairs, including the diagonal.
  `report.propagation_cost` equals `report.pairs / report.n**2`.
- `report.excluded_tests` and `report.excluded_other` list excluded Python
  files within the selected scope.
- `dependency_matrix(report.graph, transitive=True)` returns reachability
  rows in graph iteration order. Use `False` for direct imports only.

## Syntax errors

The default `SyntaxErrorStrategy.RAISE` propagates the first `SyntaxError`
from Python's AST parser. For best-effort recovery, install the optional dependencies
with `python -m pip install ".[recovery]"` from the library checkout.
The equivalent notebook command for a GitHub installation is

```python
%pip install "propagation-cost[recovery] @ git+https://github.com/OWNER/REPO.git"
```

Then explicitly request recovery for the target repository.

```python
from propagation_cost import SyntaxErrorStrategy

repo = Repository(
    "target",
    scope=Scope.REPOSITORY,
    dependency_strategy=DependencyStrategy.IMPORTS,
    on_syntax_error=SyntaxErrorStrategy.RECOVER,
)
report = analyze_propagation_cost(repo, "2025-01")
for issue in report.issues:
    print(issue.path, issue.line, issue.message, issue.import_lines)
```

Tree-sitter locates complete import statements and Python parses them
individually. Partial results may miss dependencies. The numeric shortcut
`calculate_propagation_cost()` emits a warning on partial recovery. A damaged import
or missing recovery dependencies can raise `ImportRecoveryError`.

## Development

From the library checkout in a virtual environment, run

```bash
python -m pip install -e ".[recovery]"
python -m unittest discover -s tests -v
```

The tests use temporary local Git repositories and require no network access.
