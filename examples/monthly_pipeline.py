"""Run against local full clones. Pass the same paths and cache to resume."""

import argparse
import json
import sys
from pathlib import Path

from code_evolution_metrics import (
    DependencyStrategy,
    ModuleConflict,
    Repository,
    RootPolicy,
    Scope,
    SyntaxErrorStrategy,
    without_vendor,
)
from code_evolution_metrics.pipeline import Limits, Project, run


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="+", type=Path)
    parser.add_argument("--start", required=True, help="first month YYYY-MM")
    parser.add_argument("--end", required=True, help="last month YYYY-MM, inclusive")
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--memory-mib", type=int)
    parser.add_argument("--git-memory-mib", type=int)
    parser.add_argument("--legacy-roots", action="store_true", help="use 0.3.0 import names")
    parser.add_argument("--recover", action="store_true")
    parser.add_argument("--prefer-package", action="store_true")
    parser.add_argument("--without-vendor", action="store_true")
    parser.add_argument("--pc-only", action="store_true")
    parser.add_argument("--retry-errors", action="store_true")
    args = parser.parse_args()
    projects = []
    for path in args.paths:
        config = Repository(
            path=path.resolve(),
            scope=Scope.REPOSITORY,
            dependency_strategy=DependencyStrategy.IMPORTS,
            root_policy=RootPolicy.LEGACY if args.legacy_roots else RootPolicy.AUTO,
            module_conflict=(
                ModuleConflict.PREFER_PACKAGE if args.prefer_package else ModuleConflict.RAISE
            ),
            on_syntax_error=(
                SyntaxErrorStrategy.RECOVER if args.recover else SyntaxErrorStrategy.RAISE
            ),
        )
        # In a real catalog, use an immutable project ID instead of the folder name.
        if args.without_vendor:
            config = without_vendor(config)
        projects.append(Project(path.resolve().name, config))
    results = run(
        projects,
        args.start,
        args.end,
        cache_dir=args.cache,
        limits=Limits(
            workers=args.workers, memory_mib=args.memory_mib, git_memory_mib=args.git_memory_mib
        ),
        include_commits=not args.pc_only,
        retry_errors=args.retry_errors,
    )
    failed = False
    for result in results:
        print(result.key, result.status, result.stage or "", result.detail or "", file=sys.stderr)
        failed |= result.status != "complete"
        if result.status in ("complete", "with_errors"):
            for row in result.rows():
                print(json.dumps(row, ensure_ascii=True, allow_nan=False))
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
