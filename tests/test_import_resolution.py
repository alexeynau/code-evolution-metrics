"""Public API regressions for static, revision-specific import resolution."""

import json
import os
from dataclasses import asdict, replace
from unittest import skipUnless

from git_helpers import GitTestCase

import code_evolution_metrics as cem
from code_evolution_metrics.cache import _read, _write
from code_evolution_metrics.pipeline import Limits, Project, run
from code_evolution_metrics.propagation_cost import import_graph, read_snapshot

DEC = "2024-12-10T12:00:00Z"
JAN = "2025-01-10T12:00:00Z"
MONTH = "2024-12"
WINDOW = (MONTH, "2025-02")
SRC = '[tool.setuptools]\npackage-dir = {"" = "src"}\n'
SHOP_GRAPH = {
    "runner.py": {"src/shop/api.py"},
    "src/__init__.py": set(),
    "src/shop/__init__.py": set(),
    "src/shop/api.py": {"src/shop/db.py"},
    "src/shop/db.py": set(),
}


def shop(base="src"):
    name = "shop" if base == "src" else "src.shop"
    packages = '["shop"]' if base == "src" else '["src", "src.shop"]'
    return {
        "pyproject.toml": SRC.replace('"src"', f'"{base}"') + f"packages = {packages}\n",
        "runner.py": f"from {name} import api",
        "src/__init__.py": "",
        "src/shop/__init__.py": "",
        "src/shop/api.py": f"from {name} import db",
        "src/shop/db.py": "VALUE = 1",
    }


class ImportResolutionTests(GitTestCase):
    def setUp(self):
        super().setUp()
        self.repo = cem.Repository(
            self.path,
            cem.Scope.REPOSITORY,
            cem.DependencyStrategy.IMPORTS,
            module_conflict=cem.ModuleConflict.PREFER_PACKAGE,
        )

    def assert_shop(self, month):
        report = cem.analyze_propagation_cost(self.repo, month)
        self.assertEqual(report.graph, SHOP_GRAPH)
        self.assertEqual(
            (report.n, report.edges, report.pairs, report.propagation_cost), (5, 2, 8, 8 / 25)
        )
        self.assertEqual(report.resolution.resolved_imports, 2)
        self.assertEqual(report.resolution.suspicious_imports, 0)
        self.assertFalse(report.shadowed_files)
        snapshot = read_snapshot(self.repo, month)
        self.assertEqual(
            import_graph(snapshot.sources, source_roots=snapshot.source_roots), SHOP_GRAPH
        )

    def test_marker_under_declared_search_directory(self):
        self.commit(DEC, shop())
        self.assert_shop(MONTH)
        legacy = replace(self.repo, root_policy=cem.RootPolicy.LEGACY)
        old = cem.analyze_propagation_cost(legacy, MONTH)
        self.assertEqual((old.n, old.edges, old.pairs, old.propagation_cost), (5, 0, 5, 0.2))
        self.assertEqual(old.resolution.suspicious_imports, 2)
        self.assertEqual(
            cem.analyze_cross_module_commits(self.repo, MONTH),
            cem.analyze_cross_module_commits(legacy, MONTH),
        )

    def test_src_is_the_actual_package(self):
        self.commit(DEC, shop("."))
        self.assert_shop(MONTH)
        self.assertEqual(cem.analyze_propagation_cost(self.repo, MONTH).source_root, ".")

    def test_explicit_mappings_override_metadata_and_keep_files(self):
        self.commit(DEC, dict(shop(), **{"pyproject.toml": SRC.replace('"src"', '"."')}))
        config = replace(self.repo, source_roots=(cem.SourceRoot("src"),))
        self.assertEqual(cem.analyze_propagation_cost(config, MONTH).graph, SHOP_GRAPH)
        self.assertEqual(
            cem.analyze_propagation_cost(replace(self.repo, source_root="."), MONTH).edges, 0
        )
        with self.assertRaisesRegex(ValueError, "outside source_root"):
            cem.analyze_propagation_cost(replace(self.repo, source_root="src"), MONTH)
        for kwargs in ({"source_root": "."}, {"root_policy": cem.RootPolicy.LEGACY}):
            with self.assertRaises(ValueError):
                replace(config, **kwargs)
        with self.assertRaises(ValueError):
            replace(config, source_roots=(cem.SourceRoot("a"), cem.SourceRoot("a", "foo")))
        for invalid in ("../outside", "/tmp", "C:/bad"):
            with self.assertRaises(ValueError):
                cem.SourceRoot(invalid)

    def test_namespace_relative_imports_named_packages_and_nested_configs(self):
        self.commit(
            DEC,
            {
                "one/pyproject.toml": '[tool.setuptools.package-dir]\n"public.api" = "hidden"\n',
                "one/hidden/model.py": "from . import store",
                "one/hidden/store.py": "import other.db",
                "two/pyproject.toml": '[tool.setuptools.packages.find]\nwhere = ["src/python", "lib"]',
                "two/src/python/other/db.py": "from util import helper",
                "two/lib/util/helper.py": "",
                "run.py": "import public.api.model\nimport public.api.model",
                "idle.py": "",
            },
        )
        report = cem.analyze_propagation_cost(self.repo, MONTH)
        self.assertEqual(
            report.graph,
            {
                "one/hidden/model.py": {"one/hidden/store.py"},
                "one/hidden/store.py": {"two/src/python/other/db.py"},
                "two/src/python/other/db.py": {"two/lib/util/helper.py"},
                "two/lib/util/helper.py": set(),
                "run.py": {"one/hidden/model.py"},
                "idle.py": set(),
            },
        )
        self.assertEqual((report.n, report.edges, report.pairs), (6, 4, 16))
        self.assertEqual(report.resolution.resolved_imports, 5)
        self.assertIsNone(report.source_root)

    def test_static_ini_and_poetry_do_not_alias_siblings(self):
        self.commit(
            DEC,
            {
                "a/setup.cfg": "[options]\npackage_dir =\n    = lib\n[options.packages.find]\nwhere = lib",
                "a/lib/first/module.py": "import second.help",
                "b/pyproject.toml": '[tool.poetry]\npackages = [{include="second", from="code"}]',
                "b/code/second/help.py": "",
                "b/code/external/help.py": "",
                "run.py": "import first.module, external.help, requests",
            },
        )
        report = cem.analyze_propagation_cost(self.path, MONTH)
        self.assertEqual((report.n, report.edges, report.pairs), (4, 2, 7))
        self.assertEqual(report.resolution.suspicious_imports, 1)
        self.assertFalse(report.resolution.ambiguous)
        self.assertIn("external.help", report.resolution.examples[0])

    def test_maturin_python_source_is_relative_to_project(self):
        self.commit(
            DEC,
            {
                "pkg/pyproject.toml": '[tool.maturin]\npython-source = "src/python"',
                "pkg/src/python/acme/data.py": "",
                "pkg/run.py": "from acme import data",
            },
        )
        report = cem.analyze_propagation_cost(self.repo, MONTH)
        self.assertEqual(report.graph["pkg/run.py"], {"pkg/src/python/acme/data.py"})
        self.assertIn("maturin.python-source", report.resolution.reason)

    def test_literal_setup_py_is_never_executed(self):
        marker = self.path / "side_effect"
        code = (
            f"from setuptools import setup\nopen({str(marker)!r}, 'w')\n"
            "setup(package_dir={'': 'src'})"
        )
        self.commit(
            DEC,
            {
                "src/__init__.py": "",
                "__init__.py": "",
                "src/shop/db.py": "",
                "run.py": "import shop.db",
                "setup.py": code,
            },
        )
        self.commit(JAN, {"setup.py": code.replace("{'': 'src'}", "get_layout()")})
        reports = cem.analyze_propagation_cost_history(self.path, *WINDOW)
        self.assertEqual(reports[MONTH].edges, 1)
        self.assertEqual(reports["2025-01"].edges, 0)
        self.assertTrue(reports["2025-01"].resolution.warnings)
        self.assertFalse(marker.exists())

    def test_suffix_matches_are_diagnostic_only(self):
        self.commit(
            DEC,
            {
                "runner.py": "import cloud.api, unrelated\n" * 7,
                "old/cloud/api.py": "",
                "data/cloud/api.py": "",
            },
        )
        report = cem.analyze_propagation_cost(self.repo, MONTH)
        self.assertEqual((report.edges, report.pairs), (0, 3))
        self.assertEqual(report.resolution.suspicious_imports, 7)
        self.assertTrue(report.resolution.ambiguous)
        self.assertEqual(len(report.resolution.examples), 5)
        self.assertFalse(report.issues)

    def test_contradictory_declarations_fall_back_with_warning(self):
        self.commit(DEC, {**shop(), "setup.cfg": "[options]\npackage_dir =\n    = ."})
        report = cem.analyze_propagation_cost(self.path, MONTH)
        self.assertEqual(report.edges, 0)
        self.assertTrue(report.resolution.ambiguous)
        self.assertIn("conflicting", report.resolution.warnings[0])

    def test_conflicts_across_mappings_cannot_use_package_preference(self):
        roots = (cem.SourceRoot("a"), cem.SourceRoot("b"))
        sources = {"a/x.py": b"", "b/x/__init__.py": b""}
        for files in (sources, dict(reversed(sources.items()))):
            with self.assertRaises(cem.AmbiguousModuleError):
                import_graph(
                    files, source_roots=roots, module_conflict=cem.ModuleConflict.PREFER_PACKAGE
                )

    @skipUnless(os.name == "posix", "pipeline requires POSIX")
    def test_history_pipeline_cache_and_policy_isolation(self):
        dec = self.commit(DEC, shop())
        jan = self.commit(JAN, {"pyproject.toml": SRC.replace('"src"', '"."')})
        (self.path / "pyproject.toml").write_text(SRC)
        history = cem.analyze_propagation_cost_history(self.repo, *WINDOW)
        self.assertEqual([r.edges for r in history.values()], [2, 0, 0])
        configs = [
            self.repo,
            replace(self.repo, root_policy=cem.RootPolicy.LEGACY),
            replace(self.repo, source_roots=(cem.SourceRoot("src"),)),
        ]
        jobs = [Project(f"p{i}", config) for i, config in enumerate(configs)]
        cache = self.path

        def scan(workers, directory, projects=jobs):
            return run(
                projects,
                *WINDOW,
                cache_dir=cache / directory,
                include_commits=False,
                limits=Limits(workers=workers, min_free_bytes=0),
            )

        serial = scan(1, "serial")
        parallel = scan(2, "parallel")
        expected = [r.rows() for r in serial]
        self.assertEqual([r.rows() for r in parallel], expected)
        self.assertEqual(
            [[r["edges"] for r in rows] for rows in expected], [[2, 0, 0], [0, 0, 0], [2, 2, 2]]
        )
        self.assertEqual([r["snapshot_sha"] for r in expected[0]], [dec, jan, jan])
        for result, other, config in zip(serial, parallel, configs, strict=True):
            for row in result.rows():
                report = cem.analyze_propagation_cost(config, row["month"])
                self.assertEqual(row["pc_status"], "ok")
                self.assertEqual(row["pc"], report.propagation_cost)
                self.assertEqual(row["pairs"], report.pairs)
                for cache_result in (result, other):
                    self.assertEqual(cache_result.cache.graph(report.commit), report.graph)
                    record = cache_result.cache.record(report.commit)
                    self.assertEqual(
                        record["resolution"], json.loads(json.dumps(asdict(report.resolution)))
                    )
                self.assertEqual(row["suspicious_imports"], report.resolution.suspicious_imports)
        for different in configs[1:]:
            (mismatch,) = scan(1, "serial", [Project("p0", different)])
            self.assertEqual(mismatch.error_type, "CacheMismatch")
        self.path.joinpath(".git").rename(self.path / "offline")
        warm = scan(2, "serial")
        self.assertTrue(all(r.reused == 2 and r.computed == 0 for r in warm))
        self.assertEqual([r.rows() for r in warm], expected)
        settings = warm[0].cache.directory / "settings.json.gz"
        _write(settings, dict(_read(settings), schema=2, algorithm="cem-0.3.0-2"))
        (mismatch,) = scan(1, "serial", jobs[:1])
        self.assertEqual(mismatch.error_type, "CacheMismatch")

    def test_nested_config_keeps_unrelated_top_level_src_package(self):
        self.commit(
            DEC,
            {
                "src/app/run.py": "import app.data, tools.cli",
                "src/app/data.py": "",
                "tools/pyproject.toml": SRC,
                "tools/src/tools/cli.py": "",
            },
        )
        report = cem.analyze_propagation_cost(self.repo, MONTH)
        self.assertEqual(
            report.graph["src/app/run.py"], {"src/app/data.py", "tools/src/tools/cli.py"}
        )

    @skipUnless(os.name == "posix", "pipeline requires POSIX")
    def test_resume_after_interrupt_during_second_snapshot(self):
        from unittest.mock import patch

        from code_evolution_metrics import _worker

        first = self.commit(DEC, shop())
        self.commit(JAN, {"src/shop/db.py": "x = 2"})
        job = Project("p", self.repo, github="local/sample")
        root = self.path / "interrupted"
        temp = self.path / "work"
        temp.mkdir()
        settings = dict(job._spec(False), start=MONTH, end="2025-01")
        task = {
            "settings": settings,
            "cache": str(root),
            "key": "p",
            "retry_errors": False,
            "reserve": 0,
            "timeout": 30,
        }
        analyze = _worker._analyze

        def interrupt(repo, month, sha, timestamp):
            if sha != first:
                raise KeyboardInterrupt
            return analyze(repo, month, sha, timestamp)

        env = {
            "GIT_CONFIG_COUNT": "1",
            "GIT_ALLOW_PROTOCOL": "file",
            "GIT_CONFIG_KEY_0": f"url.{self.path.as_uri()}.insteadOf",
            "GIT_CONFIG_VALUE_0": "https://github.com/local/sample.git",
        }
        with patch.dict(os.environ, env):
            with (
                patch.object(_worker, "_analyze", side_effect=interrupt),
                self.assertRaises(KeyboardInterrupt),
            ):
                _worker._run(task, temp)
            self.assertFalse(list(temp.glob("cem-clone-*")))
            self.assertTrue((root / "p" / f"{first}.json.gz").exists())
            (result,) = run(
                [job],
                MONTH,
                "2025-01",
                cache_dir=root,
                include_commits=False,
                limits=Limits(min_free_bytes=0, temp_dir=temp),
            )
            self.assertEqual((result.status, result.computed, result.reused), ("complete", 1, 1))
            self.assertEqual(result.cache.graph(first), SHOP_GRAPH)
            self.assertFalse(list(temp.glob("cem-*")))

    def test_bad_metadata_does_not_override_a_valid_scope(self):
        self.commit(
            DEC, {"pyproject.toml": "[invalid", "lib/pkg/db.py": "", "run.py": "import pkg.db"}
        )
        report = cem.analyze_propagation_cost(replace(self.repo, scope=cem.Scope.AUTO), MONTH)
        self.assertEqual((report.n, report.edges), (2, 0))
        self.assertTrue(report.resolution.warnings)
        self.assertTrue(report.resolution.ambiguous)
        self.assertEqual(report.resolution.suspicious_imports, 1)
