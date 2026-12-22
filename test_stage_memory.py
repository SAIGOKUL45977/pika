"""Exercise staging in a disposable Git repository with no remote."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tools.stage_memory import stage
from tools.state_store import StateStoreError


class MemoryStagingTests(unittest.TestCase):
    def git(self, *args):
        return subprocess.check_output(['git', *args], text=True).strip()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(tmp.name)
        env = patch.dict(os.environ, GITHUB_EVENT_NAME='schedule')
        env.start()
        self.addCleanup(env.stop)
        for key in ('GIT_INDEX_FILE', 'GIT_DIR', 'GIT_WORK_TREE'):
            os.environ.pop(key, None)
        self.git('init', '-q')
        Path('memory').mkdir()
        for name, key in [('activity_log', 'runs'), ('project_history', 'weeks'), ('seen_internships', 'links')]:
            Path(f'memory/{name}.json').write_text(json.dumps({key: []}))
        self.git('add', 'memory')
        self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                 'commit', '-qm', 'fixture')
        self.private = Path('memory/private.txt')
        self.private.write_text('not for staging')
        self.history = Path('memory/project_history.json')
        self.history.write_text('{"weeks":[{"week":1}]}')

    def test_only_allowed_state_is_staged(self):
        stage()
        self.assertEqual(self.git('diff', '--cached', '--name-only'), self.history.as_posix())

    def test_manual_preview_denied(self):
        os.environ['GITHUB_EVENT_NAME'] = 'workflow_dispatch'
        with self.assertRaises(RuntimeError):
            stage()
        self.assertFalse(self.git('diff', '--cached', '--name-only'))

    def test_unexpected_index_denied(self):
        self.git('add', str(self.private))
        with self.assertRaises(subprocess.CalledProcessError):
            stage()
        self.assertEqual(self.git('diff', '--cached', '--name-only'), self.private.as_posix())

    def test_bad_state_denied(self):
        self.history.write_text('{"weeks":"wrong"}')
        with self.assertRaises(StateStoreError):
            stage()
        self.assertFalse(self.git('diff', '--cached', '--name-only'))

    def test_symlink_denied(self):
        self.history.unlink()
        self.history.symlink_to(self.private.name)
        with self.assertRaises(RuntimeError):
            stage()
