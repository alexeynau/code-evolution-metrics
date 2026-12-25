"""Resolve Python module bases independently of the files selected for analysis."""

from collections.abc import Collection, Container
from pathlib import Path, PurePosixPath, PureWindowsPath


def relative_path(path: Path | str, label: str) -> str:
    if not isinstance(path, (str, Path)):
        raise TypeError(f"{label} requires a string or Path")
    root = PurePosixPath(str(path).replace("\\", "/"))
    if not path or root.is_absolute() or PureWindowsPath(path).drive or ".." in root.parts:
        raise ValueError(f"{label} must be a non-empty path relative to the repository root")
    return str(root)


def infer_source_root(
    scope_root: str, files: Container[str], selected: Collection[str]
) -> str | None:
    """Infer a module base using package markers, including those outside the scope."""
    directory = PurePosixPath(scope_root)
    if directory == PurePosixPath("."):
        # Whole repositories may combine top-level scripts with a src layout.
        if "src/__init__.py" in files or not any(p.startswith("src/") for p in selected):
            return "."
        return "src" if all(p.startswith("src/") for p in selected) else None

    # A src directory also supports namespace packages without __init__.py.
    for parent in (directory, *directory.parents):
        if parent.name == "src" and str(parent / "__init__.py") not in files:
            return str(parent)

    # Keep the entire chain of regular packages in the qualified module name.
    base = directory
    if base.parent.parts and str(base.parent / "__init__.py") in files:
        base = base.parent
    while base.parts and str(base / "__init__.py") in files:
        base = base.parent
    return str(base)


def validate_source_root(source_root: str, paths: Collection[str]) -> None:
    """Reject a partial match instead of dropping files from the selected scope."""
    if source_root == ".":
        return
    prefix = source_root + "/"
    for path in paths:
        if not path.startswith(prefix):
            raise ValueError(f"Selected file {path!r} is outside source_root {source_root!r}")
