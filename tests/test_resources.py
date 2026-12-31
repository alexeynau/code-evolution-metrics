"""Accounting and separate address-space budgets for supervised processes."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from code_evolution_metrics import _resources
from code_evolution_metrics.pipeline import Limits, Project, run


class ResourceTests(unittest.TestCase):
    def test_linux_status_units_missing_and_exec_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            children = root / "1/task/1/children"
            children.parent.mkdir(parents=True)
            self.assertIsNone(_resources.sample_git(1, root))
            children.write_text("2 3 4 5")
            for pid, command, size in [(2, "python", 900), (3, "git", 8), (4, "git", 14)]:
                folder = root / str(pid)
                folder.mkdir()
                (folder / "comm").write_text(command + "\n")
                (folder / "status").write_text(f"VmRSS: 4 kB\nVmHWM:\t{size} kB\n")
            self.assertEqual(_resources.sample_git(1, root), 14)
            children.write_text("2 5")
            self.assertIsNone(_resources.sample_git(1, root))
            for invalid in ("", "VmHWM: 0 kB", "VmHWM: 12 MB", "VmHWM: absent"):
                children.write_text(invalid)
                self.assertIsNone(_resources._hwm(children))

    def test_invalid_budget(self):
        for value in (0, -1, True, 2.5):
            with self.assertRaises(ValueError):
                Limits(git_memory_mib=value)
        if not sys.platform.startswith("linux"):
            with self.assertRaisesRegex(ValueError, "Linux"):
                Limits(git_memory_mib=1024)

    @unittest.skipUnless(os.name == "posix", "POSIX worker")
    def test_respect_inherited_ceiling_and_separate_git_override(self):
        import resource

        unit = 2**20
        with (
            patch.object(sys, "platform", "linux"),
            patch.object(_resources, "_git_limit", None),
            patch.object(resource, "getrlimit", return_value=(800 * unit, 900 * unit)),
            patch.object(resource, "setrlimit") as setlimit,
        ):
            actual = _resources.configure_limits(640, 1024)
            self.assertEqual(
                actual, {"python_limit_bytes": 640 * unit, "git_limit_bytes": 800 * unit}
            )
            setlimit.assert_called_once_with(resource.RLIMIT_AS, (640 * unit, 900 * unit))
            _resources.git_options()["preexec_fn"]()
            setlimit.assert_called_with(resource.RLIMIT_AS, (800 * unit, 900 * unit))
            self.assertEqual(_resources.configure_limits(640, None)["git_limit_bytes"], 640 * unit)
            self.assertFalse(_resources.git_options())

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux RLIMIT_AS and procfs")
    def test_linux_real_limit_and_peak_after_exec(self):
        # Only the disposable interpreter changes its limits, never the test runner.
        code = """
import resource, sys, subprocess
from code_evolution_metrics import _resources as r
soft, hard = resource.getrlimit(resource.RLIMIT_AS)
cap = r.configure_limits(512, 768)
assert resource.getrlimit(resource.RLIMIT_AS)[0] == cap['python_limit_bytes']
cmd = 'import resource;print(resource.getrlimit(resource.RLIMIT_AS)[0])'
child = int(subprocess.check_output([sys.executable, '-c', cmd], **r.git_options()))
assert child == cap['git_limit_bytes']
if soft == resource.RLIM_INFINITY or soft >= 768*2**20:
    assert child == 768*2**20
assert resource.getrlimit(resource.RLIMIT_AS)[0] <= 512*2**20
before = r.worker_peaks()['peak_kib']
load = bytearray(32 * 2**20)
assert before and r.worker_peaks()['peak_kib'] > before + 16 * 1024
"""
        subprocess.run([sys.executable, "-c", code], check=True)

    @unittest.skipUnless(os.name == "posix", "POSIX worker")
    def test_clone_failure_includes_stage_and_preserves_work_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "work"
            work.mkdir()
            fake = root / "git"
            fake.write_text(
                "#!/bin/sh\necho 'fatal: packfile cannot be mapped: Cannot allocate memory' >&2\nexit 128\n"
            )
            fake.chmod(0o700)
            linux = sys.platform.startswith("linux")
            guard = Limits(
                temp_dir=work,
                min_free_bytes=0,
                memory_mib=512 if linux else None,
                git_memory_mib=768 if linux else None,
            )
            with patch.dict(os.environ, PATH=tmp):
                (result,) = run(
                    [Project("p", github="org/example")],
                    "2024-12",
                    "2024-12",
                    cache_dir=root / "cache",
                    limits=guard,
                )
            self.assertEqual((result.status, result.stage), ("failed", "clone"))
            self.assertEqual(result.error_type, "CalledProcessError")
            self.assertIn("cannot be mapped", result.detail)
            self.assertEqual(result.requested_memory_mib, guard.memory_mib)
            self.assertEqual(result.requested_git_memory_mib, guard.git_memory_mib)
            if linux:
                self.assertLessEqual(result.python_limit_bytes, 512 * 2**20)
                self.assertLessEqual(result.git_limit_bytes, 768 * 2**20)
            self.assertFalse(list(work.iterdir()))
