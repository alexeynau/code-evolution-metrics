# Changelog

## 0.3.0 (unreleased)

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
