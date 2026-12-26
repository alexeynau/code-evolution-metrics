"""One-month and inclusive range calls should agree for both metrics."""

from unittest.mock import patch

from git_helpers import GitTestCase

from code_evolution_metrics import (
    DependencyStrategy,
    Directory,
    NoSnapshotError,
    Repository,
    Scope,
    analyze_cross_module_commits,
    analyze_cross_module_history,
    analyze_propagation_cost,
    analyze_propagation_cost_history,
    calculate_cross_module_share,
    calculate_propagation_cost,
    propagation_cost,
)


class HistoryTests(GitTestCase):
    def test_empty_repository_preserves_months(self):
        snapshots = analyze_propagation_cost_history(self.path, "2024-12", "2025-01")
        changes = analyze_cross_module_history(self.path, "2024-12", "2025-01")
        self.assertEqual(snapshots, {"2024-12": None, "2025-01": None})
        self.assertEqual(list(snapshots), list(changes))
        self.assertTrue(all(report.share is None for report in changes.values()))
        with self.assertRaises(NoSnapshotError):
            analyze_propagation_cost(self.path, "2025-01")

    def test_single_month_is_a_one_entry_range(self):
        first = self.commit("2025-01-01T00:00:00Z", {"a.py": ""})
        self.commit("2025-01-20T00:00:00Z", {"a.py": "import b", "b.py": "", "x/c.py": ""})
        repo = Repository(self.path, Scope.REPOSITORY, DependencyStrategy.IMPORTS, ref=first)
        month = "2025-01"
        for arg in (repo, self.path, str(self.path)):
            for single, history in (
                (analyze_propagation_cost, analyze_propagation_cost_history),
                (analyze_cross_module_commits, analyze_cross_module_history),
            ):
                with self.subTest(repo=arg, history=history.__name__):
                    self.assertEqual(
                        history(arg, start=month, end=month, ref="HEAD"),
                        {month: single(arg, month=month, ref="HEAD")},
                    )
        self.assertEqual(calculate_propagation_cost(repo, month), 1)
        self.assertEqual(calculate_propagation_cost(repo, month, ref="HEAD"), 4 / 9)
        self.assertEqual(calculate_cross_module_share(repo, month, ref="HEAD"), 0.5)
        self.assertEqual(repo.ref, first)

    def test_missing_snapshots_and_quiet_months(self):
        self.commit("2024-12-01T00:00:00Z", {"tests/test_x.py": ""})
        first = self.commit("2024-12-31T23:59:59Z", {"src/a.py": "import b", "src/b.py": ""})
        (self.path / "src/a.py").unlink()
        (self.path / "src/b.py").unlink()
        self.commit("2025-02-01T00:00:00Z", {"outside.py": ""})
        self.commit("2025-04-01T00:00:00Z", {"src/c.py": ""})
        repo = Repository(self.path, Directory("src"), DependencyStrategy.IMPORTS)
        with patch.object(propagation_cost, "import_graph", wraps=propagation_cost.import_graph) as build:
            reports = analyze_propagation_cost_history(repo, "2024-11", "2025-04")
        self.assertEqual(build.call_count, 2)
        self.assertEqual(list(reports), ["2024-11", "2024-12", "2025-01", "2025-02", "2025-03", "2025-04"])
        self.assertEqual(reports["2025-01"].commit, first)
        self.assertEqual(reports["2025-01"].month, "2025-01")
        self.assertEqual(reports["2025-04"].propagation_cost, 1)
        for month, report in reports.items():
            if month in ("2024-11", "2025-02", "2025-03"):
                self.assertIsNone(report)
                with self.assertRaises(NoSnapshotError):
                    analyze_propagation_cost(repo, month)
            else:
                self.assertEqual(report, analyze_propagation_cost(repo, month))
        reports["2025-01"].graph["src/a.py"].clear()
        self.assertEqual(reports["2024-12"].graph["src/a.py"], {"src/b.py"})

    def test_first_parent_chain_uses_utc_cutoffs(self):
        base = self.commit("2024-02-29T23:59:59Z", {"a.py": ""})
        branch = self.git("branch", "--show-current")
        self.git("checkout", "-qb", "side")
        self.commit("2024-03-01T00:00:00Z", {"side.py": ""})
        self.git("checkout", "-q", branch)
        date = "2024-04-01T01:00:00+01:00"
        self.git("merge", "--no-ff", "-qm", "merge", "side",
                 GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
        reports = analyze_propagation_cost_history(self.path, "2024-02", "2024-04")
        self.assertEqual([r.commit for r in reports.values()], [base, base, self.git("rev-parse", "HEAD")])
        self.assertEqual(analyze_cross_module_commits(self.path, "2024-03").eligible, 1)

    def test_invalid_ranges_and_real_errors_propagate(self):
        for history in (analyze_cross_module_history, analyze_propagation_cost_history):
            with self.assertRaisesRegex(ValueError, "YYYY-MM"):
                history(self.path, "2025-01", "2025-13")
            with self.assertRaisesRegex(ValueError, "precedes"):
                history(self.path, "2025-03", "2025-02")
        self.commit("2025-01-01T00:00:00Z", {"broken.py": "x ="})
        with self.assertRaises(SyntaxError):
            analyze_propagation_cost_history(self.path, "2024-12", "2025-02")
        with self.assertRaises(RuntimeError):
            analyze_propagation_cost_history(self.path, "2025-01", "2025-02", ref="unknown")
