# Changelog

## 0.4.0 (unreleased)

- [Resolve imports](docs/import-resolution.md) with static packaging metadata
  from each Git revision or explicit directory and package mappings.
  `RootPolicy.LEGACY` keeps the 0.3.0 layout heuristic.
- Report alias counts, unresolved candidates and configuration warnings
  separately from syntax recovery. Existing file and commit filters,
  denominators and month selection are unchanged.
- Start a fresh cache for schema 3. Policy, mappings and algorithm version
  are part of the compatibility check.
- [Pipeline memory](docs/pipeline.md#memory-and-failures) now supports a
  separate Git budget on Linux. Failure details include stage and limits.
  Unavailable peaks are returned as `None`.

## 0.3.0

Changes since `v0.2.0-alpha1`

- Both metrics accept local paths and explicit Git refs. Propagation cost
  supports inclusive month ranges and keeps missing observations as `None`.
- The optional [pipeline](docs/pipeline-0.3.md) processes local clones or
  temporary GitHub clones on POSIX. It pins a tip per project, reuses graphs
  by commit, records monthly diagnostics and resumes interrupted runs.
- Use `summarize_commits`, `is_source_path` and `without_vendor` from the
  package root to apply shared filters to external commit data.
- `ModuleConflict.PREFER_PACKAGE` resolves sibling file/package collisions
  and reports shadowed paths. Strict parsing and conflict handling remain
  the defaults. `check_recovery()` verifies the optional parser installation.
- The base package still has no third-party runtime dependencies. Start a
  new cache directory when moving from notebook or prototype caches.
