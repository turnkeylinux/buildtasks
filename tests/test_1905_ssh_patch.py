import importlib.machinery
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader(
    'hotfix_1905', str(ROOT / 'patches/library-19.0.5/conf/post-overlay'))
patch = loader.load_module()


class SSHAuthTriesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_root = patch.ROOT
        patch.ROOT = Path(self.tmp.name)
        self.config = patch.ROOT / 'etc/ssh/sshd_config.d/turnkey.conf'
        self.config.parent.mkdir(parents=True)

    def tearDown(self):
        patch.ROOT = self.old_root
        self.tmp.cleanup()

    def test_updates_limit_and_preserves_other_settings(self):
        self.config.write_text('PermitRootLogin yes\nMaxAuthTries 3\nMatch user root\nBanner /root/.ssh/banner\n')
        patch.update_ssh_auth_tries()
        self.assertEqual(self.config.read_text(), 'PermitRootLogin yes\nMaxAuthTries 6\nMatch user root\nBanner /root/.ssh/banner\n')
        patch.update_ssh_auth_tries()
        self.assertEqual(self.config.read_text().count('MaxAuthTries 6'), 1)

    def test_rejects_unexpected_setting(self):
        self.config.write_text('MaxAuthTries 12\n')
        with self.assertRaisesRegex(ValueError, 'unexpected TurnKey MaxAuthTries'):
            patch.update_ssh_auth_tries()
        self.assertEqual(self.config.read_text(), 'MaxAuthTries 12\n')


if __name__ == '__main__':
    unittest.main()
