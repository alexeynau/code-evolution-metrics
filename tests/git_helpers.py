"""Temporary Git histories for testing both metrics."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path


class GitTestCase(unittest.TestCase):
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
