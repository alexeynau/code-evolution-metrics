"""Integration tests using a local Git history with fixed commit dates."""

import os
import subprocess
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path

from propagation_cost import (
    DependencyStrategy,
    Directory,
    ImportRecoveryError,
    NoSnapshotError,
    Repository,
    Scope,
    SyntaxErrorStrategy,
    analyze_propagation_cost,
    calculate_propagation_cost,
)


class RepositoryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        self.git("init", "--quiet")

    def git(self, *args, **env):
        return subprocess.check_output(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com",
             "-c", "commit.gpgsign=false", *args],
            cwd=self.path,
            env={**os.environ, **env},
            text=True,
        ).strip()

    def commit(self, date, files):
        for name, source in files.items():
            path = self.path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(source, encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-qm", "snapshot", GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
        return self.git("rev-parse", "HEAD")

    def test_month_end_in_utc_and_unchanged_worktree(self):
        first = self.commit("2025-01-31T23:59:59Z", {
            "a.py": "import b",
            "b.py": "raise RuntimeError('must never be executed')",
            "test_a.py": "",
            "tests/util.py": "",
            "docs/example.py": "",
        })
        self.commit("2025-02-01T00:00:00Z", {"a.py": ""})
        (self.path / "a.py").write_text("unfinished =", encoding="utf-8")
        repo = Repository(self.path, Scope.REPOSITORY, DependencyStrategy.IMPORTS)
        report = analyze_propagation_cost(repo, "2025-01")
        self.assertEqual(report.commit, first)
        self.assertEqual((report.n, report.edges, report.pairs), (2, 1, 3))
        self.assertEqual(report.propagation_cost, 0.75)
        self.assertEqual(report.excluded_tests, ("test_a.py", "tests/util.py"))
        self.assertEqual(report.excluded_other, ("docs/example.py",))
        self.assertEqual(calculate_propagation_cost(repo, "2025-03"), 0.5)
        self.assertEqual((self.path / "a.py").read_text(encoding="utf-8"), "unfinished =")
        pinned = Repository(self.path, Scope.REPOSITORY, DependencyStrategy.IMPORTS, ref=first)
        self.assertEqual(calculate_propagation_cost(pinned, "2025-03"), 0.75)

    def test_strategies_are_required(self):
        with self.assertRaisesRegex(TypeError, "scope"):
            Repository(self.path, dependency_strategy=DependencyStrategy.IMPORTS)
        with self.assertRaisesRegex(TypeError, "dependency_strategy"):
            Repository(self.path, scope=Scope.AUTO)
        for scope in (None, ".", "auto", "src"):
            with self.subTest(scope=scope), self.assertRaises(TypeError):
                Repository(self.path, scope, DependencyStrategy.IMPORTS)
        with self.assertRaisesRegex(TypeError, "dependency_strategy"):
            Repository(self.path, Scope.AUTO, "imports")

    def test_directory_must_be_a_relative_subdirectory(self):
        for path in ("", ".", "../src", "pkg/../lib", "/src", "C:/src"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                Directory(path)
        self.assertEqual(Directory(Path("src/pkg")), Directory("src\\pkg"))

    def test_auto_scope_never_expands_on_low_coverage(self):
        self.commit("2025-01-01T10:00:00Z", {
            "src/main.py": "", "other/a.py": "", "other/b.py": "",
        })
        for scope, selected, count in [
            (Scope.AUTO, "src", 1),
            (Scope.REPOSITORY, ".", 3),
            (Directory("other"), "other", 2),
        ]:
            with self.subTest(scope=scope):
                repo = Repository(self.path, scope, DependencyStrategy.IMPORTS)
                report = analyze_propagation_cost(repo, "2025-01")
                self.assertEqual(report.scope, scope)
                self.assertIs(report.dependency_strategy, DependencyStrategy.IMPORTS)
                self.assertEqual((report.root_path, report.n), (selected, count))

    def test_no_snapshot(self):
        self.commit("2025-01-01T10:00:00Z", {"tests/test_a.py": ""})
        repo = Repository(self.path, Scope.REPOSITORY, DependencyStrategy.IMPORTS)
        for month in ("2024-12", "2025-01"):
            with self.subTest(month=month), self.assertRaises(NoSnapshotError):
                analyze_propagation_cost(repo, month)

    def test_repository_defaults_to_strict_parsing(self):
        self.commit("2025-01-01T10:00:00Z", {"broken.py": "x ="})
        repo = Repository(self.path, Scope.REPOSITORY, DependencyStrategy.IMPORTS)
        with self.assertRaises(SyntaxError):
            analyze_propagation_cost(repo, "2025-01")
        with self.assertRaises(SyntaxError):
            calculate_propagation_cost(repo, "2025-01")
        self.assertIs(repo.on_syntax_error, SyntaxErrorStrategy.RAISE)
        with self.assertRaises(TypeError):
            Repository(
                self.path, Scope.REPOSITORY, DependencyStrategy.IMPORTS,
                on_syntax_error="recover",
            )

    def test_auto_rejects_ambiguous_packages(self):
        self.commit("2025-01-01T10:00:00Z", {
            "one/__init__.py": "",
            "two/__init__.py": "",
        })
        repo = Repository(self.path, Scope.AUTO, DependencyStrategy.IMPORTS)
        with self.assertRaisesRegex(ValueError, "Multiple packages"):
            analyze_propagation_cost(repo, "2025-01")
        selected = Repository(self.path, Directory("one"), DependencyStrategy.IMPORTS)
        self.assertEqual(analyze_propagation_cost(selected, "2025-01").n, 1)

    def test_recovery_requires_explicit_opt_in(self):
        self.commit("2025-01-01T10:00:00Z", {"a.py": "import b\nx =", "b.py": ""})
        repo = Repository(
            self.path,
            scope=Scope.REPOSITORY,
            dependency_strategy=DependencyStrategy.IMPORTS,
            on_syntax_error=SyntaxErrorStrategy.RECOVER,
        )
        if find_spec("tree_sitter") is None or find_spec("tree_sitter_python") is None:
            with self.assertRaisesRegex(ImportRecoveryError, "recovery"):
                analyze_propagation_cost(repo, "2025-01")
            return

        report = analyze_propagation_cost(repo, "2025-01")
        self.assertEqual(report.issues[0].path, "a.py")
        self.assertEqual(report.propagation_cost, 0.75)
        with self.assertWarns(RuntimeWarning):
            self.assertEqual(calculate_propagation_cost(repo, "2025-01"), 0.75)
