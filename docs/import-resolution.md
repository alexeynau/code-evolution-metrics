# Import resolution in 0.4.0

A file has one vertex and one module name. The [scope and filters](reference.md#scope-source_root-and-src)
choose vertices first. Import settings only change the names used to
connect them. For the same selection, the denominator stays `n²`.
Cross-module commits still use immediate parent directories in Git.

## Choose a layout

```python
from dataclasses import replace
import code_evolution_metrics as cem

repo = cem.Repository("target", cem.Scope.REPOSITORY, cem.DependencyStrategy.IMPORTS)
report = cem.analyze_propagation_cost(repo, "2024-12")
print(report.n, report.edges, report.pairs, report.propagation_cost)
print(report.resolution)
```

The default `RootPolicy.AUTO` reads each snapshot independently, including
configuration files in ancestors of the selected directory. `Scope.AUTO`
is a separate choice about which files to include.

1. An explicit `source_root="src"` requires **every** selected file to be
   under `src/`. A root-level runner would raise `ValueError`. Use
   `source_root="."` to keep all path components.
2. Alternatively, supply `source_roots` to map several directories. This
   replaces automatic discovery. Paths use repository-relative coordinates.
   The deepest matching directory wins. Unmatched files keep their
   repository-relative names.
3. Otherwise, use static declarations from the commit. Relative paths in
   each configuration start at that file's directory. Independent subprojects
   can contribute mappings. An unrelated nested declaration leaves the
   conventional top-level non-package `src/` layout available.
4. Without a usable declaration, fall back to the 0.3.0
   [layout heuristic](reference.md#automatic-selection). An
   `__init__.py` in a search directory cannot overrule explicit metadata.

```python
mapped = replace(repo, source_roots=(
    cem.SourceRoot("src/python"),
    cem.SourceRoot("services/billing/lib"),
    cem.SourceRoot("internal/client", package="public.api"),
))
history = cem.analyze_propagation_cost_history(mapped, "2024-12", "2025-01")
```

Here, `src/python/shop/db.py` becomes `shop.db` and
`internal/client/session.py` becomes `public.api.session`. A relative
`from . import session` inside that package uses the same prefix.
Namespace packages need no marker. An unnamed search-directory marker
stays in the graph even if there is no importable name for it.

Use either `source_root` or `source_roots`. The latter requires a single
prefix per directory. Duplicate module names raise `AmbiguousModuleError`
unless the [sibling policy](reference.md#duplicate-module-names) applies.
The resolver builds one index for the selected snapshot. It cannot model
two incompatible runtime search paths exporting the same name. Select a
narrower scope to study those applications separately.

## Supported declarations

| Source | Static forms |
| --- | --- |
| `pyproject.toml` | `[tool.setuptools].package-dir` including `{"" = "src", "public.api" = "internal/client"}` and the equivalent nested table |
| `pyproject.toml` | `[tool.setuptools.packages.find].where` with a list of directories |
| `pyproject.toml` | `[tool.maturin].python-source` with a single directory |
| `pyproject.toml` | `[tool.poetry].packages` entries with a simple package identifier in `include` and optional `from`. Only the declared package is mapped. |
| `setup.cfg` | `[options] package_dir` with one `prefix = directory` entry per line and `[options.packages.find] where` |
| `setup.py` | A single top-level call to an imported setuptools setup function with a literal `package_dir` dictionary of strings. Only the syntax tree is inspected. |

The library reads regular files from Git blobs. It never evaluates
expressions, runs a build backend or imports the target. It does not model
dynamic path changes, conditional builds, glob expansion, arbitrary plugins,
Poetry relocation or distribution inclusion lists. The mappings describe
import names for already selected files. They do not filter the graph.

Unknown configuration keys are ignored. Invalid or unsupported recognized
declarations produce warnings. Different sets of declarations in the same
project directory are considered conflicting, even when some entries agree.
That group is skipped. Incompatible prefixes for one physical directory
across projects discard the conflicting layout. Inspect `resolution.warnings`
and use an explicit mapping when the fallback is unsuitable.

## Read the evidence

`report.resolution` includes the following values.

| Field | Unit or meaning |
| --- | --- |
| `roots`, `reason` | Directory/prefix mappings and the declaration or rule used |
| `resolved_imports` | Imported aliases that resolve inside the selected files, including repeated aliases and self references |
| `suspicious_imports` | Unresolved absolute aliases with a matching dotted path suffix in the selection |
| `examples` | Up to five suspicious alias occurrences with source, line and up to three candidate paths each |
| `ambiguous` | A configuration warning or an unresolved alias with multiple candidate paths |
| `warnings` | Configuration diagnostics, separate from parsing issues |

`import a, b` contributes two aliases. For `from a import b` the resolver
tries `a.b` and then `a`. Edges count distinct ordered pairs of different
files. Repeated imports do not multiply them. Syntax recovery is recorded
separately in `report.issues`.

For diagnostics only, the resolver compares an unresolved name or its
immediate parent to paths after stripping one to three leading directories
and requiring at least two name components. External imports can resemble
local paths. These matches never add edges, set a threshold or exclude a
project. Zero suspicious matches cannot establish completeness.

## Notebook and migration

For an externally defined set of measured commits, keep commit selection
in the notebook and use the [pipeline](pipeline.md) for graphs.

```python
from code_evolution_metrics.pipeline import Project, run

results = run([Project("project-7", repo)], "2024-12", "2025-01",
              cache_dir="cache/auto-040", include_commits=False)
for result in results:
    if result.status in {"failed", "pending"}:
        print(result.key, result.stage, result.detail)
        continue
    for row in result.rows():
        print(row["month"], row["pc"], row["pc_status"], row["root_reason"])
        if row["pc"] is not None and (row["root_ambiguous"] or row["suspicious_imports"]):
            print(result.cache.record(row["snapshot_sha"])["resolution"])
```

To compare with 0.3.0, use `replace(repo, root_policy=cem.RootPolicy.LEGACY)`
with the same tip, filters, parser and conflict settings in a **different**
cache directory. Legacy mode skips packaging metadata and preserves the
old strict `source_root` override. It cannot be combined with `source_roots`.
Use the original tagged environment for exact historical reproduction.

Version 0.4.0 uses schema 3 and algorithm `cem-0.4.0-1`. Rebuild graphs
from pinned sources. Keep old caches read-only with the old library.
Changing policy or explicit mappings invalidates a run. Repeating an
unchanged run can reuse its graphs without Git. Compare vertices, edges,
pairs, parse issues and diagnostics at the same SHA before expanding a study.
