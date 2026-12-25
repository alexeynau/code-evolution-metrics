"""Measure propagation cost in Python repositories and in-memory graphs."""

import warnings
from typing import assert_never

from ._git import choose_root, month_commit, read_snapshot
from ._graph import _pair_count, dependency_matrix, propagation_cost_from_graph, reachable
from ._imports import import_graph, module_index
from ._models import (
    DependencyStrategy,
    Directory,
    ImportRecoveryError,
    NoSnapshotError,
    ParseIssue,
    PropagationCostReport,
    Repository,
    Scope,
    Snapshot,
    SyntaxErrorStrategy,
)

__all__ = [
    "DependencyStrategy",
    "Directory",
    "ImportRecoveryError",
    "NoSnapshotError",
    "ParseIssue",
    "PropagationCostReport",
    "Repository",
    "Scope",
    "Snapshot",
    "SyntaxErrorStrategy",
    "analyze_propagation_cost",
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


def analyze_propagation_cost(repo: Repository, month: str) -> PropagationCostReport:
    """Return the graph, propagation cost and diagnostics for a month-end snapshot."""
    snapshot = read_snapshot(repo, month)
    issues: list[ParseIssue] = []
    match repo.dependency_strategy:
        case DependencyStrategy.IMPORTS:
            graph = import_graph(
                snapshot.sources,
                source_root=snapshot.source_root,
                on_syntax_error=repo.on_syntax_error,
                issues=issues,
            )
        case _ as unknown:
            assert_never(unknown)

    return PropagationCostReport(
        month=month,
        commit=snapshot.commit,
        committed_at=snapshot.committed_at,
        scope=repo.scope,
        dependency_strategy=repo.dependency_strategy,
        root_path=snapshot.root_path,
        source_root=snapshot.source_root,
        graph=graph,
        pairs=_pair_count(graph),
        issues=tuple(issues),
        excluded_tests=snapshot.excluded_tests,
        excluded_other=snapshot.excluded_other,
    )


def calculate_propagation_cost(repo: Repository, month: str) -> float:
    """Return propagation cost at month-end UTC, warning on partial parses."""
    result = analyze_propagation_cost(repo, month)
    if result.issues:
        warnings.warn(
            f"Partially parsed {len(result.issues)} file(s). "
            "See analyze_propagation_cost(...).issues.",
            RuntimeWarning,
            stacklevel=2,
        )
    return result.propagation_cost
