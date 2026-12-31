"""Measure propagation cost in Python repositories and in-memory graphs."""

import warnings
from dataclasses import replace
from typing import assert_never

from ._git import (
    _month_commits,
    _month_range,
    _read_snapshot_at,
    choose_root,
    month_commit,
    read_snapshot,
)
from ._graph import _pair_count, dependency_matrix, propagation_cost_from_graph, reachable
from ._imports import import_graph, module_index
from ._models import (
    DependencyStrategy,
    Directory,
    ImportRecoveryError,
    ImportResolution,
    NoSnapshotError,
    ParseIssue,
    PropagationCostReport,
    RepoInput,
    Repository,
    RootPolicy,
    Scope,
    Snapshot,
    SourceRoot,
    SyntaxErrorStrategy,
    _as_repository,
)

__all__ = [
    "DependencyStrategy",
    "Directory",
    "ImportRecoveryError",
    "ImportResolution",
    "NoSnapshotError",
    "ParseIssue",
    "PropagationCostReport",
    "Repository",
    "RootPolicy",
    "Scope",
    "Snapshot",
    "SourceRoot",
    "SyntaxErrorStrategy",
    "analyze_propagation_cost",
    "analyze_propagation_cost_history",
    "calculate_propagation_cost",
    "choose_root",
    "dependency_matrix",
    "import_graph",
    "module_index",
    "month_commit",
    "propagation_cost_from_graph",
    "reachable",
    "read_snapshot",
]


def _analyze_snapshot(repo: Repository, snapshot: Snapshot) -> PropagationCostReport:
    issues: list[ParseIssue] = []
    shadowed: list[str] = []
    diagnostics: list[ImportResolution] = []
    match repo.dependency_strategy:
        case DependencyStrategy.IMPORTS:
            graph = import_graph(
                snapshot.sources,
                source_roots=snapshot.source_roots,
                diagnostics=diagnostics,
                on_syntax_error=repo.on_syntax_error,
                issues=issues,
                module_conflict=repo.module_conflict,
                shadowed_files=shadowed,
            )
        case _ as unknown:
            assert_never(unknown)

    return PropagationCostReport(
        month=snapshot.month,
        commit=snapshot.commit,
        committed_at=snapshot.committed_at,
        scope=repo.scope,
        dependency_strategy=repo.dependency_strategy,
        root_path=snapshot.root_path,
        source_root=snapshot.source_root,
        graph=graph,
        pairs=_pair_count(graph),
        issues=tuple(issues),
        shadowed_files=tuple(shadowed),
        resolution=replace(
            diagnostics[0],
            reason=snapshot.root_reason,
            warnings=snapshot.root_warnings,
            ambiguous=bool(snapshot.root_warnings) or diagnostics[0].ambiguous,
        ),
        excluded_tests=snapshot.excluded_tests,
        excluded_other=snapshot.excluded_other,
    )


def analyze_propagation_cost(
    repo: RepoInput, month: str, *, ref: str | None = None
) -> PropagationCostReport:
    """Analyze one UTC month-end snapshot. Raise NoSnapshotError if unavailable."""
    config = _as_repository(repo, ref)
    return _analyze_snapshot(config, read_snapshot(config, month))


def analyze_propagation_cost_history(
    repo: RepoInput, start: str, end: str, *, ref: str | None = None
) -> dict[str, PropagationCostReport | None]:
    """Return a report for every UTC month from start through end, inclusive.

    A path selects the full repository. A Repository supplies the scope and
    import settings. A month without a commit by its end or without eligible
    files maps to None. Invalid configuration, Git and parse errors propagate.
    """
    config = _as_repository(repo, ref)
    _, _, months = _month_range(start, end)
    commits = _month_commits(config, months)
    history: dict[str, PropagationCostReport | None] = {}
    previous_commit = None
    previous = None
    for month in months:
        if month not in commits:
            history[month] = None
            continue
        commit, timestamp = commits[month]
        if commit != previous_commit:
            previous_commit = commit
            try:
                snapshot = _read_snapshot_at(config, month, commit, timestamp)
            except NoSnapshotError:
                previous = None
            else:
                previous = _analyze_snapshot(config, snapshot)
            history[month] = previous
        elif previous is None:
            history[month] = None
        else:
            # Quiet months share the calculation, but callers can edit each graph.
            graph = {path: targets.copy() for path, targets in previous.graph.items()}
            history[month] = replace(previous, month=month, graph=graph)
    return history


def calculate_propagation_cost(repo: RepoInput, month: str, *, ref: str | None = None) -> float:
    """Return propagation cost at month-end UTC, warning on partial parses."""
    result = analyze_propagation_cost(repo, month, ref=ref)
    if result.issues:
        warnings.warn(
            f"Partially parsed {len(result.issues)} file(s). "
            "See analyze_propagation_cost(...).issues.",
            RuntimeWarning,
            stacklevel=2,
        )
    return result.propagation_cost
