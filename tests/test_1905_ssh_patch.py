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

class SecurityUpdateTests(unittest.TestCase):
    def test_apply_updates_before_kernel_cleanup_and_ssh(self):
        from unittest.mock import patch as mock_patch
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as directory:
            old_root = patch.ROOT
            self.addCleanup(setattr, patch, 'ROOT', old_root)
            patch.ROOT = Path(directory)
            sources = patch.ROOT / patch.SECURITY_SOURCES.lstrip('/')
            sources.parent.mkdir(parents=True)
            sources.write_text('Types: deb\n')
            calls = []
            with mock_patch.object(patch.subprocess, 'run', return_value=SimpleNamespace(returncode=101)), \
                 mock_patch.object(patch, 'run', side_effect=lambda args: calls.append(args)), \
                 mock_patch.object(patch, 'install_security_updates', side_effect=lambda: calls.append('security')), \
                 mock_patch.object(patch, 'update_ssh_auth_tries', side_effect=lambda: calls.append('ssh')):
                patch.apply()
            self.assertEqual(calls[0][0], 'apt-get')
            self.assertEqual(calls[1], 'security')
            self.assertEqual(calls[2][0], 'bash')
            self.assertTrue(calls[2][1].endswith('/clean-old-kernels'))
            self.assertEqual(calls[3], 'ssh')

    def test_security_updates_fail_if_candidates_remain(self):
        from unittest.mock import patch as mock_patch
        with tempfile.TemporaryDirectory() as directory:
            old_root = patch.ROOT
            self.addCleanup(setattr, patch, 'ROOT', old_root)
            patch.ROOT = Path(directory)
            index = patch.ROOT / 'trusted-index'
            index.write_text('index')
            with mock_patch.object(patch, 'run', side_effect=['/trusted-index yes', '']), \
                 mock_patch.object(patch, 'security_candidates', side_effect=[['demo=2'], ['demo=2']]):
                with self.assertRaisesRegex(ValueError, 'security upgrades still pending'):
                    patch.install_security_updates()


if __name__ == '__main__':
    unittest.main()
