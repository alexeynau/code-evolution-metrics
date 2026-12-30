"""Build file dependency graphs from static Python imports."""

import ast
import tokenize
import warnings
from importlib.util import resolve_name
from io import BytesIO
from pathlib import Path, PurePosixPath

from ._models import (
    AmbiguousModuleError,
    ImportRecoveryError,
    ModuleConflict,
    ParseIssue,
    SyntaxErrorStrategy,
)
from ._paths import infer_source_root, relative_path, validate_source_root


def module_index(
    sources: dict[str, bytes],
    root: str | None = None,
    *,
    source_root: Path | str | None = None,
    module_conflict: ModuleConflict = ModuleConflict.RAISE,
) -> dict[str, str]:
    """Map qualified names to files. Use source_root for an exact import base.

    The legacy root argument is a directory hint for automatic detection.
    """
    return _index(sources, root, source_root, module_conflict)[0]


def _index(
    sources: dict[str, bytes],
    root: str | None,
    source_root: Path | str | None,
    policy: ModuleConflict,
) -> tuple[dict[str, str], dict[str, str]]:
    """One target per import name, but a package context for every file."""
    if not isinstance(policy, ModuleConflict):
        raise TypeError("module_conflict must be a ModuleConflict")
    if source_root is not None:
        if root is not None:
            raise ValueError("Pass either root or source_root, not both")
        base = relative_path(source_root, "source_root")
        validate_source_root(base, sources)
    else:
        base = infer_source_root(root or ".", sources, sources)
    directory = PurePosixPath(base or ".")
    modules: dict[str, str] = {}
    names: dict[str, str] = {}
    for path in sources:
        relative = PurePosixPath(path).relative_to(directory)
        parts = relative.with_suffix("").parts
        if base is None and parts[0] == "src":
            parts = parts[1:]
        if parts and parts[-1] == "__init__":
            parts = parts[:-1]
        name = ".".join(parts)
        names[path] = name
        if name in modules:
            other = modules[name]
            if policy is ModuleConflict.PREFER_PACKAGE:
                # Match physical siblings only, never a collision across source bases.
                if path == other.removesuffix(".py") + "/__init__.py":
                    modules[name] = path
                    continue
                if other == path.removesuffix(".py") + "/__init__.py":
                    continue
            raise AmbiguousModuleError(f"Ambiguous module {name!r}: {other} and {path}")
        modules[name] = path
    return modules, names


def _recover_imports(data: bytes, path: str) -> list[ast.Import | ast.ImportFrom]:
    """Extract complete imports and reject damaged import statements."""
    try:
        import tree_sitter_python
        from tree_sitter import Language, Parser
    except ImportError as exc:
        raise ImportRecoveryError(
            f"{path}: install code-evolution-metrics with the [recovery] extra to recover imports"
        ) from exc
    encoding, _ = tokenize.detect_encoding(BytesIO(data).readline)
    text = data.decode(encoding).replace("\r\n", "\n").replace("\r", "\n")
    root = Parser(Language(tree_sitter_python.language())).parse(text.encode()).root_node
    stack, imports = [root], []
    while stack:
        item = stack.pop()
        line = item.start_point.row + 1
        if item.type in {"import_statement", "import_from_statement", "future_import_statement"}:
            if item.has_error:
                raise ImportRecoveryError(f"{path}:{line}: malformed import statement")
            try:
                parsed = ast.parse(item.text.decode("utf-8"), filename=path).body
            except SyntaxError as exc:
                raise ImportRecoveryError(f"{path}:{line}: could not parse import") from exc
            if len(parsed) != 1 or not isinstance(parsed[0], (ast.Import, ast.ImportFrom)):
                raise ImportRecoveryError(f"{path}:{line}: unexpected import fragment")
            parsed[0].lineno = line
            imports.append(parsed[0])
        elif item.type == "import":
            # A stray import keyword can indicate an incomplete from ... import.
            raise ImportRecoveryError(f"{path}:{line}: incomplete import")
        else:
            stack.extend(reversed(item.children))
    return imports


def _imports(
    data: bytes, path: str, mode: SyntaxErrorStrategy, issues: list[ParseIssue]
) -> list[ast.Import | ast.ImportFrom]:
    try:
        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore", category=SyntaxWarning, message=".*invalid escape sequence"
            )
            tree = ast.parse(data, filename=path)
    except SyntaxError as exc:
        if mode is SyntaxErrorStrategy.RAISE:
            raise
        parsed = _recover_imports(data, path)
        issues.append(ParseIssue(path, exc.lineno, exc.msg, tuple(x.lineno for x in parsed)))
        return parsed
    return [node for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))]


def import_graph(
    sources: dict[str, bytes],
    root: str | None = None,
    *,
    source_root: Path | str | None = None,
    on_syntax_error: SyntaxErrorStrategy = SyntaxErrorStrategy.RAISE,
    issues: list[ParseIssue] | None = None,
    module_conflict: ModuleConflict = ModuleConflict.RAISE,
    shadowed_files: list[str] | None = None,
) -> dict[str, set[str]]:
    """Build edges within sources, resolving module names relative to source_root."""
    if not isinstance(on_syntax_error, SyntaxErrorStrategy):
        raise TypeError("on_syntax_error must be a SyntaxErrorStrategy")
    log = issues if issues is not None else []
    modules, names = _index(sources, root, source_root, module_conflict)
    if shadowed_files is not None:
        shadowed_files.extend(sorted(set(names).difference(modules.values())))
    graph = {path: set() for path in sorted(sources)}
    for path, module in names.items():
        package = module if PurePosixPath(path).name == "__init__.py" else module.rpartition(".")[0]
        targets = set()
        for node in _imports(sources[path], path, on_syntax_error, log):
            if isinstance(node, ast.Import):
                targets.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                base = node.module or ""
                if node.level:
                    try:
                        base = resolve_name("." * node.level + base, package)
                    except ImportError as exc:
                        raise ValueError(
                            f"{path}:{node.lineno}: check package boundaries and source_root"
                        ) from exc
                for alias in node.names:
                    child = f"{base}.{alias.name}"
                    targets.add(child if child in modules else base)
        graph[path] = {modules[name] for name in targets if name in modules}
        graph[path].discard(path)
    if log and issues is None:
        warnings.warn(
            f"Partially parsed {len(log)} file(s). Pass issues=[] for details.",
            RuntimeWarning,
            stacklevel=2,
        )
    return graph
