"""Measure Python dependencies and changes in Git repositories."""

from . import cross_module_commits, propagation_cost
from ._models import (
    AmbiguousModuleError,
    DependencyStrategy,
    Directory,
    ImportResolution,
    ModuleConflict,
    NoSnapshotError,
    Repository,
    RootPolicy,
    Scope,
    SourceRoot,
    SyntaxErrorStrategy,
)
from .cross_module_commits import (
    CrossModuleReport,
    analyze_cross_module_commits,
    analyze_cross_module_history,
    calculate_cross_module_share,
    summarize_commits,
)
from .propagation_cost import (
    PropagationCostReport,
    analyze_propagation_cost,
    analyze_propagation_cost_history,
    calculate_propagation_cost,
    propagation_cost_from_graph,
)
from .utils import check_recovery, is_source_path, without_vendor

__all__ = [
    "AmbiguousModuleError",
    "CrossModuleReport",
    "DependencyStrategy",
    "Directory",
    "ImportResolution",
    "ModuleConflict",
    "NoSnapshotError",
    "PropagationCostReport",
    "Repository",
    "RootPolicy",
    "Scope",
    "SourceRoot",
    "SyntaxErrorStrategy",
    "analyze_cross_module_commits",
    "analyze_cross_module_history",
    "analyze_propagation_cost",
    "analyze_propagation_cost_history",
    "calculate_cross_module_share",
    "calculate_propagation_cost",
    "check_recovery",
    "cross_module_commits",
    "is_source_path",
    "propagation_cost",
    "propagation_cost_from_graph",
    "summarize_commits",
    "without_vendor",
]
