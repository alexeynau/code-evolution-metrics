"""Cross-module commit counts, Git history and scope semantics."""

import unittest

from git_helpers import GitTestCase

from code_evolution_metrics import (
    DependencyStrategy,
    Directory,
    Repository,
    Scope,
    analyze_propagation_cost,
)
from code_evolution_metrics.cross_module_commits import (
    CrossModuleReport,
    analyze_cross_module_commits,
    analyze_cross_module_history,
    calculate_cross_module_share,
    first_divergence,
    summarize_commits,
)


class CommitSummaryTests(unittest.TestCase):
    def test_first_divergence(self):
        self.assertIsNone(first_divergence([]))
        self.assertIsNone(first_divergence(["a.py", "b.py"]))
        self.assertEqual(first_divergence(["a.py", "lib/b.py"]), 1)
        self.assertEqual(first_divergence(["src/a.py", "src/lib/b.py"]), 2)
        self.assertEqual(first_divergence(["src/p/a/x.py", "src/p/b/y.py"]), 3)

    def test_commit_counted_once_and_paths_deduplicated(self):
        report = summarize_commits([
            ["src/x/a.py", "src/x/a.py", "tests/b.py", "docs/demo.py", "test_c.py"],
            ["src/x/a.py", "src/x/b.py"],
            ["src/x/a.py", "src/y/b.py", "src/z/c.py"],
            ["a.py", "src/z/c.py"],
            ["notes.md"],
        ])
        self.assertEqual(report, CrossModuleReport(4, 3, 2, {1: 1, 2: 1}))
        self.assertEqual(report.share, 0.5)
        self.assertEqual(report.conditional_share, 2 / 3)
        self.assertEqual(report.multi_file_share, 0.75)

    def test_zero_and_undefined_shares(self):
        empty = summarize_commits([["tests/helpers.py"], []])
        self.assertIsNone(empty.share)
        self.assertIsNone(empty.multi_file_share)
        self.assertIsNone(empty.conditional_share)
        single = summarize_commits([["a.py"]])
        self.assertEqual(single.share, 0)
        self.assertEqual(single.multi_file_share, 0)
        self.assertIsNone(single.conditional_share)

    def test_auto_scope_and_invalid_months(self):
        repo = Repository(".", Scope.AUTO, DependencyStrategy.IMPORTS)
        with self.assertRaisesRegex(ValueError, "Directory"):
            analyze_cross_module_commits(repo, "2024-01")
        with self.assertRaisesRegex(ValueError, "YYYY-MM"):
            analyze_cross_module_commits(".", "2024-13")
        with self.assertRaisesRegex(ValueError, "precedes"):
            analyze_cross_module_history(".", "2025-01", "2024-12")


class CommitHistoryTests(GitTestCase):
    def test_root_commit_utc_boundaries_and_empty_months(self):
        self.commit("2024-12-31T23:59:59Z", {"a.py": "", "core/b.py": ""})
        self.commit("2025-01-01T01:00:00+01:00", {"core/b.py": "x ="})
        self.commit("2025-02-01T00:00:00Z", {"tests/util.py": ""})
        self.commit("2025-03-01T00:00:00Z", {"a.py": "y ="})
        history = analyze_cross_module_history(self.path, "2024-12", "2025-02")
        self.assertEqual(list(history), ["2024-12", "2025-01", "2025-02"])
        self.assertEqual(history["2024-12"], CrossModuleReport(1, 1, 1, {1: 1}))
        self.assertEqual(history["2025-01"].share, 0)
        self.assertEqual(history["2025-02"], CrossModuleReport(0, 0, 0, {}))
        self.assertIsNone(calculate_cross_module_share(self.path, "2025-02"))

    def test_scope_and_filters_ignore_source_root_and_preserve_repository_depth(self):
        self.commit("2025-01-03T00:00:00Z", {
            "src/p/x/a.py": "bad syntax !",
            "src/p/y/b.py": "",
            "src/p/skip.py": "",
            "src/p/vendor/helper.py": "",
            "src/p_other/c.py": "",
        })
        repo = Repository(
            self.path, Directory("src/p"), DependencyStrategy.IMPORTS,
            source_root="unrelated", test_files=("skip.py",), exclude_dirs=("vendor",),
        )
        self.assertEqual(
            analyze_cross_module_commits(repo, "2025-01"),
            CrossModuleReport(1, 1, 1, {3: 1}),
        )

    def test_origin_head_precedence_and_ref_override(self):
        first = self.commit("2025-01-01T00:00:00Z", {"a.py": ""})
        self.git("update-ref", "refs/remotes/origin/main", first)
        self.git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
        self.commit("2025-01-02T00:00:00Z", {"a.py": "import os", "lib/b.py": ""})
        repo = Repository(self.path, Scope.REPOSITORY, DependencyStrategy.IMPORTS)
        self.assertEqual(analyze_propagation_cost(repo, "2025-01").commit, first)
        for arg in (repo, self.path, str(self.path)):
            self.assertEqual(calculate_cross_module_share(arg, "2025-01"), 0)
            self.assertEqual(calculate_cross_module_share(arg, "2025-01", ref="HEAD"), 0.5)
        local = Repository(self.path, Scope.REPOSITORY, DependencyStrategy.IMPORTS, ref="HEAD")
        self.assertEqual(calculate_cross_module_share(local, "2025-01"), 0.5)
        self.assertEqual(calculate_cross_module_share(local, "2025-01", ref=first), 0)

    def test_includes_side_branch_and_skips_merge_commit(self):
        self.commit("2025-01-01T00:00:00Z", {"a.py": ""})
        branch = self.git("branch", "--show-current")
        self.git("checkout", "-qb", "side")
        self.commit("2025-01-02T00:00:00Z", {"x/a.py": "", "y/b.py": ""})
        self.git("checkout", "-q", branch)
        date = "2025-01-03T00:00:00Z"
        self.git("merge", "--no-ff", "-qm", "merge", "side",
                 GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
        report = analyze_cross_module_commits(self.path, "2025-01")
        self.assertEqual(report, CrossModuleReport(2, 1, 1, {1: 1}))

    def test_renames_extension_changes_deletions_and_mode_only_changes(self):
        self.commit("2025-01-01T00:00:00Z", {"x/a.py": "x = 1", "y/b.py": "y = 2"})
        (self.path / "x/a.py").rename(self.path / "y/a.py")
        self.commit("2025-02-01T00:00:00Z", {"y/b.py": "y = 3"})
        (self.path / "y/a.py").rename(self.path / "y/a.txt")
        (self.path / "y/b.py").unlink()
        self.commit("2025-03-01T00:00:00Z", {"z/c.py": "z = 4"})
        self.git("update-index", "--chmod=+x", "z/c.py")
        date = "2025-04-01T00:00:00Z"
        self.git("commit", "-qm", "mode", GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
        history = analyze_cross_module_history(self.path, "2025-02", "2025-04")
        self.assertEqual(history["2025-02"], CrossModuleReport(1, 1, 0, {}))
        self.assertEqual(history["2025-03"], CrossModuleReport(1, 1, 1, {1: 1}))
        self.assertEqual(history["2025-04"].eligible, 0)
        for folder in ("x", "y"):
            repo = Repository(self.path, Directory(folder), DependencyStrategy.IMPORTS)
            self.assertEqual(analyze_cross_module_commits(repo, "2025-02").eligible, int(folder == "y"))

    def test_shallow_history_is_rejected(self):
        self.commit("2025-01-01T00:00:00Z", {"a.py": ""})
        self.commit("2025-01-02T00:00:00Z", {"a.py": "x=1"})
        self.git("clone", "-q", "--depth=1", "--no-checkout", self.path.as_uri(), "shallow")
        with self.assertRaisesRegex(ValueError, "full Git history"):
            analyze_cross_module_commits(self.path / "shallow", "2025-01")
