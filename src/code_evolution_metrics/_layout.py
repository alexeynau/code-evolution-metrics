"""Static package mappings from files in the selected Git tree only."""

import ast
import configparser
import tomllib
from collections import defaultdict
from pathlib import PurePosixPath

from ._models import Repository, RootPolicy, SourceRoot, _normalize_roots
from ._paths import infer_source_root, relative_path, validate_source_root

_CONFIGS = {"pyproject.toml", "setup.cfg", "setup.py"}


def metadata_paths(repo: Repository, paths: list[str], blobs: dict[str, str]) -> list[str]:
    if repo.source_root is not None or repo.source_roots or repo.root_policy is RootPolicy.LEGACY:
        return []
    parents = {parent for path in paths for parent in PurePosixPath(path).parents}
    return sorted(
        p for p in blobs if p.rsplit("/", 1)[-1] in _CONFIGS and PurePosixPath(p).parent in parents
    )


def _mapping(values: dict) -> tuple[SourceRoot, ...]:
    if not isinstance(values, dict) or not values:
        raise ValueError("expected a nonempty package directory table")
    return _normalize_roots(
        tuple(SourceRoot(folder, package) for package, folder in values.items())
    )


def _where(paths: list) -> tuple[SourceRoot, ...]:
    if not isinstance(paths, list) or not paths:
        raise ValueError("expected a list of search directories")
    return _normalize_roots(tuple(SourceRoot(p) for p in paths))


def _toml(text: str):
    tools = tomllib.loads(text).get("tool", {})
    maturin = tools.get("maturin", {})
    if "python-source" in maturin:
        yield "maturin.python-source", (SourceRoot(maturin["python-source"]),)
    setuptools = tools.get("setuptools", {})
    if "package-dir" in setuptools:
        yield "package-dir", _mapping(setuptools["package-dir"])
    packages = setuptools.get("packages")
    if isinstance(packages, dict) and "where" in packages.get("find", {}):
        yield "find.where", _where(packages["find"]["where"])
    poetry = tools.get("poetry", {})
    if "packages" in poetry:
        roots = []
        for item in poetry["packages"]:
            include = item.get("include", "")
            if not include.isidentifier() or set(item) - {"include", "from"}:
                raise ValueError("unsupported Poetry package entry")
            # Map only the explicitly included package, not all siblings.
            folder = relative_path(item.get("from", "."), "from")
            roots.append(SourceRoot(str(PurePosixPath(folder) / include), include))
        if roots:
            yield "poetry.packages", _normalize_roots(tuple(roots))


def _ini(text: str):
    config = configparser.ConfigParser(interpolation=None)
    config.read_string(text)
    raw = config.get("options", "package_dir", fallback=None)
    if raw is not None:
        table = {}
        for line in raw.splitlines():
            if line.strip():
                name, folder = (part.strip() for part in line.split("=", 1))
                if name in table:
                    raise ValueError("duplicate package name")
                table[name] = folder
        yield "package_dir", _mapping(table)
    where = config.get("options.packages.find", "where", fallback=None)
    if where is not None:
        yield "find.where", _where(where.replace(",", " ").split())


def _setup(text: str):
    """Recognize only a top-level setuptools.setup call with literal string pairs."""
    if "package_dir" not in text:
        return
    body = ast.parse(text).body
    forms = set()
    for stmt in body:
        if isinstance(stmt, ast.ImportFrom) and stmt.module == "setuptools" and not stmt.level:
            forms.update(alias.asname or "setup" for alias in stmt.names if alias.name == "setup")
        if isinstance(stmt, ast.Import):
            forms.update(
                (a.asname or a.name) + ".setup" for a in stmt.names if a.name == "setuptools"
            )
    calls = [
        stmt.value
        for stmt in body
        if isinstance(stmt, ast.Expr)
        and isinstance(stmt.value, ast.Call)
        and isinstance(stmt.value.func, (ast.Name, ast.Attribute))
        and ast.unparse(stmt.value.func) in forms
    ]
    if len(calls) != 1:
        raise ValueError("unsupported setup call")
    values = [kw.value for kw in calls[0].keywords if kw.arg == "package_dir"]
    if len(values) != 1 or not isinstance(values[0], ast.Dict):
        raise ValueError("expected literal package_dir")
    table = {}
    for key, value in zip(values[0].keys, values[0].values, strict=True):
        if not all(isinstance(n, ast.Constant) and isinstance(n.value, str) for n in (key, value)):
            raise ValueError("dynamic package_dir")
        if key.value in table:
            raise ValueError("duplicate package name")
        table[key.value] = value.value
    yield "package_dir", _mapping(table)


def _declared(configs: dict[str, bytes], paths: list[str], blobs: dict[str, str]):
    parsers = {"pyproject.toml": _toml, "setup.cfg": _ini, "setup.py": _setup}
    groups = defaultdict(list)
    warnings = []
    for path, data in configs.items():
        file = PurePosixPath(path)
        try:
            entries = list(parsers[file.name](data.decode("utf-8-sig")))
        except (
            ValueError,
            KeyError,
            SyntaxError,
            AttributeError,
            TypeError,
            RecursionError,
            configparser.Error,
        ):
            warnings.append(f"{path}: unsupported or invalid package configuration")
            continue
        for label, roots in entries:
            groups[file.parent].append((f"{path} ({label})", roots))

    roots, reasons = [], []
    for parent, declarations in groups.items():
        if len({item[1] for item in declarations}) > 1:
            warnings.append(f"{parent}: conflicting package declarations")
            continue
        label, local = declarations[0]
        used = False
        for item in local:
            directory = str(parent / item.path)
            if directory == "." or any(p.startswith(directory + "/") for p in paths):
                roots.append(SourceRoot(directory, item.package))
                used = True
        if used:
            reasons.append(label)
        else:
            warnings.append(f"{parent}: no declared root contains selected files")
    # A nested distribution must not disable the existing top-level src layout.
    if (
        roots
        and PurePosixPath(".") not in groups
        and "src/__init__.py" not in blobs
        and any(
            p.startswith("src/") and not any(p.startswith(f"{r.path}/") for r in roots)
            for p in paths
        )
    ):
        roots.append(SourceRoot("src"))
        reasons.append("src layout heuristic")
    try:
        return _normalize_roots(tuple(roots)), ", ".join(reasons), tuple(warnings)
    except ValueError:
        return (), "", (*warnings, "conflicting package prefixes across projects")


def choose_layout(
    repo: Repository, root: str, paths: list[str], blobs: dict[str, str], configs: dict[str, bytes]
):
    """Return one legacy-compatible base when possible and all effective mappings."""
    warnings = ()
    if repo.source_root is not None:
        validate_source_root(str(repo.source_root), paths)
        roots, reason = (SourceRoot(repo.source_root),), "source_root"
    elif repo.source_roots:
        roots, reason = repo.source_roots, "source_roots"
    else:
        roots, reason, warnings = _declared(configs, paths, blobs)
        if not roots:
            base = infer_source_root(root, blobs, paths)
            roots = (SourceRoot(base),) if base else (SourceRoot("."), SourceRoot("src"))
            reason = "legacy" if repo.root_policy is RootPolicy.LEGACY else "layout heuristic"
    if not any(r.path == "." for r in roots) and any(
        not any(p.startswith(f"{r.path}/") for r in roots) for p in paths
    ):
        roots = _normalize_roots((*roots, SourceRoot(".")))
    base = str(roots[0].path) if len(roots) == 1 and not roots[0].package else None
    return base, roots, reason, warnings
