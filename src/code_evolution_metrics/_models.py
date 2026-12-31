"""Configuration, analysis results and exceptions."""

from dataclasses import dataclass, replace
from datetime import datetime
from enum import Enum
from pathlib import Path

from ._paths import relative_path


class Scope(Enum):
    """Choose the whole repository or detect a source directory per snapshot."""

    REPOSITORY = "repository"
    AUTO = "auto"


@dataclass(frozen=True)
class Directory:
    """Limit analysis to a specific subdirectory of the Git repository."""

    path: Path | str

    def __post_init__(self) -> None:
        root = relative_path(self.path, "Directory")
        if root == ".":
            raise ValueError("Use Scope.REPOSITORY to analyze the full repository")
        object.__setattr__(self, "path", root)


class DependencyStrategy(Enum):
    """Define which dependencies become edges in the graph."""

    IMPORTS = "imports"


class RootPolicy(Enum):
    """Choose revision metadata or the historical 0.3.0 layout heuristic."""

    AUTO = "auto"
    LEGACY = "legacy"


@dataclass(frozen=True)
class SourceRoot:
    """Map a repository-relative directory to an optional dotted package prefix."""

    path: Path | str
    package: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "path", relative_path(self.path, "SourceRoot"))
        if not isinstance(self.package, str) or (
            self.package and not all(p.isidentifier() for p in self.package.split("."))
        ):
            raise ValueError("Expected a dotted package name or an empty prefix")


def _normalize_roots(roots: tuple[SourceRoot, ...]) -> tuple[SourceRoot, ...]:
    if not all(isinstance(r, SourceRoot) for r in roots):
        raise TypeError("source_roots must contain SourceRoot instances")
    unique = set(roots)
    if len({r.path for r in unique}) != len(unique):
        raise ValueError("Conflicting package prefixes for the same source directory")
    return tuple(sorted(unique, key=lambda r: str(r.path)))


@dataclass(frozen=True)
class ImportResolution:
    """Import alias counts and bounded diagnostics, independent of parse errors."""

    roots: tuple[SourceRoot, ...] = ()
    reason: str = ""
    warnings: tuple[str, ...] = ()
    ambiguous: bool = False
    resolved_imports: int = 0
    suspicious_imports: int = 0
    examples: tuple[str, ...] = ()


class ModuleConflict(Enum):
    """How to handle sibling x.py and x/__init__.py in the same directory."""

    RAISE = "raise"
    PREFER_PACKAGE = "prefer_package"


class AmbiguousModuleError(ValueError):
    """Multiple files claim a name and the chosen policy cannot resolve it."""


class SyntaxErrorStrategy(Enum):
    """Select how the parser handles invalid Python source."""

    RAISE = "raise"
    RECOVER = "recover"


@dataclass(frozen=True)
class Repository:
    """A Git repository with a file selection and a base for Python module names."""

    path: Path | str
    scope: Scope | Directory
    dependency_strategy: DependencyStrategy
    ref: str | None = None  # Branch, tag or commit SHA.
    on_syntax_error: SyntaxErrorStrategy = SyntaxErrorStrategy.RAISE
    test_dirs: tuple[str, ...] = ("test", "tests", "testing", "__tests__")
    test_files: tuple[str, ...] = (
        "test.py",
        "tests.py",
        "test_*.py",
        "test[A-Z]*.py",
        "*_test.py",
        "*_tests.py",
        "conftest.py",
        "tests_*.py",
    )
    exclude_dirs: tuple[str, ...] = (
        "doc",
        "docs",
        "examples",
        "benchmarks",
        ".github",
        ".venv",
        "venv",
        "build",
        "dist",
        "__pycache__",
        "site-packages",
    )
    source_root: Path | str | None = None
    module_conflict: ModuleConflict = ModuleConflict.RAISE
    root_policy: RootPolicy = RootPolicy.AUTO
    source_roots: tuple[SourceRoot, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.scope, (Scope, Directory)):
            raise TypeError("scope must be a Scope or Directory")
        if not isinstance(self.dependency_strategy, DependencyStrategy):
            raise TypeError("dependency_strategy must be a DependencyStrategy")
        if not isinstance(self.on_syntax_error, SyntaxErrorStrategy):
            raise TypeError("on_syntax_error must be a SyntaxErrorStrategy")
        if not isinstance(self.module_conflict, ModuleConflict):
            raise TypeError("module_conflict must be a ModuleConflict")
        if not isinstance(self.root_policy, RootPolicy):
            raise TypeError("root_policy must be a RootPolicy")
        roots = _normalize_roots(tuple(self.source_roots))
        if roots and (self.source_root is not None or self.root_policy is RootPolicy.LEGACY):
            raise ValueError("source_roots cannot be combined with source_root or LEGACY")
        object.__setattr__(self, "source_roots", roots)
        if self.source_root is not None:
            object.__setattr__(self, "source_root", relative_path(self.source_root, "source_root"))


RepoInput = Path | str | Repository


def _as_repository(repo: RepoInput, ref: str | None = None) -> Repository:
    """Apply the same path defaults and optional ref override to both metrics."""
    if isinstance(repo, (str, Path)):
        return Repository(repo, Scope.REPOSITORY, DependencyStrategy.IMPORTS, ref=ref)
    if not isinstance(repo, Repository):
        raise TypeError("repo must be a path or Repository")
    return repo if ref is None else replace(repo, ref=ref)


@dataclass(frozen=True)
class Snapshot:
    """Tracked Python sources and exclusions at the selected commit."""

    month: str
    commit: str
    committed_at: datetime
    root_path: str
    sources: dict[str, bytes]
    excluded_tests: tuple[str, ...]
    excluded_other: tuple[str, ...]
    source_root: str | None = None
    source_roots: tuple[SourceRoot, ...] = ()
    root_reason: str = ""
    root_warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class ParseIssue:
    """A syntax error and the line numbers of successfully recovered imports."""

    path: str
    line: int | None
    message: str
    import_lines: tuple[int, ...]  # Found by Tree-sitter and verified by ast.parse.


@dataclass(frozen=True)
class PropagationCostReport:
    """The dependency graph, reachability count and diagnostics for one snapshot."""

    month: str
    commit: str
    committed_at: datetime
    scope: Scope | Directory
    dependency_strategy: DependencyStrategy
    root_path: str
    graph: dict[str, set[str]]
    pairs: int
    issues: tuple[ParseIssue, ...]
    excluded_tests: tuple[str, ...]
    excluded_other: tuple[str, ...]
    source_root: str | None = None
    shadowed_files: tuple[str, ...] = ()
    resolution: ImportResolution = ImportResolution()

    @property
    def n(self) -> int:
        """Number of files in the graph."""
        return len(self.graph)

    @property
    def edges(self) -> int:
        """Number of direct dependencies between distinct files."""
        return sum(map(len, self.graph.values()))

    @property
    def propagation_cost(self) -> float:
        """Fraction of reachable ordered pairs, including each file itself."""
        return self.pairs / self.n**2


class ImportRecoveryError(ValueError):
    """An import could not be recovered from invalid Python source."""


class NoSnapshotError(ValueError):
    """No commit or eligible source files are available for this measurement."""
