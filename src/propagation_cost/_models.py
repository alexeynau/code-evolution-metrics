"""Configuration, analysis results and exceptions."""

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path, PurePosixPath, PureWindowsPath


class Scope(Enum):
    """Choose the whole repository or detect a source directory per snapshot."""

    REPOSITORY = "repository"
    AUTO = "auto"


@dataclass(frozen=True)
class Directory:
    """Limit analysis to a specific subdirectory of the Git repository."""

    path: Path | str

    def __post_init__(self) -> None:
        if not isinstance(self.path, (str, Path)):
            raise TypeError("Directory requires a string or Path")
        root = PurePosixPath(str(self.path).replace("\\", "/"))
        if not root.parts:
            raise ValueError("Use Scope.REPOSITORY to analyze the full repository")
        if root.is_absolute() or PureWindowsPath(self.path).drive or ".." in root.parts:
            raise ValueError("Directory must be relative to the repository root")
        object.__setattr__(self, "path", str(root))


class DependencyStrategy(Enum):
    """Define which dependencies become edges in the graph."""

    IMPORTS = "imports"


class SyntaxErrorStrategy(Enum):
    """Select how the parser handles invalid Python source."""

    RAISE = "raise"
    RECOVER = "recover"


@dataclass(frozen=True)
class Repository:
    """A local Git repository with explicit scope and dependency rules."""

    path: Path | str
    scope: Scope | Directory
    dependency_strategy: DependencyStrategy
    ref: str | None = None  # Branch, tag or commit SHA.
    on_syntax_error: SyntaxErrorStrategy = SyntaxErrorStrategy.RAISE
    test_dirs: tuple[str, ...] = ("test", "tests", "testing", "__tests__")
    test_files: tuple[str, ...] = (
        "test.py", "tests.py", "test_*.py", "test[A-Z]*.py", "*_test.py",
        "*_tests.py", "conftest.py", "tests_*.py",
    )
    exclude_dirs: tuple[str, ...] = (
        "doc", "docs", "examples", "benchmarks", ".github", ".venv", "venv",
        "build", "dist", "__pycache__", "site-packages",
    )

    def __post_init__(self) -> None:
        if not isinstance(self.scope, (Scope, Directory)):
            raise TypeError("scope must be a Scope or Directory")
        if not isinstance(self.dependency_strategy, DependencyStrategy):
            raise TypeError("dependency_strategy must be a DependencyStrategy")
        if not isinstance(self.on_syntax_error, SyntaxErrorStrategy):
            raise TypeError("on_syntax_error must be a SyntaxErrorStrategy")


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
