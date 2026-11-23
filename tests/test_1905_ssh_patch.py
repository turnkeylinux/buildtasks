import importlib.machinery
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch as mock_patch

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
                 mock_patch.object(patch, 'install_hotfix_packages', side_effect=lambda: calls.append('hotfix')), \
                 mock_patch.object(patch, 'install_security_updates', side_effect=lambda: calls.append('security')), \
                 mock_patch.object(patch, 'update_ssh_auth_tries', side_effect=lambda: calls.append('ssh')):
                patch.apply()
            self.assertEqual(calls[0][0], 'apt-get')
            self.assertEqual(calls[1:3], ['hotfix', 'security'])
            self.assertEqual(calls[3][0], 'bash')
            self.assertTrue(calls[3][1].endswith('/clean-old-kernels'))
            self.assertEqual(calls[4], 'ssh')

    def test_security_updates_fail_if_candidates_remain(self):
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


class HotfixPackageTests(unittest.TestCase):
    def test_installs_new_webmin_module_on_hub_capable_webmin_image(self):
        old = {'webmin': '2.660', 'turnkey-hub': '2.3.10', 'hubdns': '1.5.0', 'webmin-tklbam': '1.2.7'}
        updated = {'inithooks': '2.3.11', 'confconsole': '2.2.8', 'tklbam': '1.5.8', 'turnkey-hub': '2.3.11',
                   'hubdns': '1.5.1', 'webmin-tklbam': '1.2.8', 'webmin-turnkey': '1.2.8'}
        with mock_patch.object(patch, 'installed_versions', side_effect=[old, updated]), \
             mock_patch.object(patch, 'run') as run:
            patch.install_hotfix_packages()
            run.assert_called_once_with(patch.APT_INSTALL + list(updated))

    def test_omits_unneeded_packages_on_images_without_hub_or_webmin(self):
        updated = {'inithooks': '2.3.11', 'confconsole': '2.2.8', 'tklbam': '1.5.8'}
        with mock_patch.object(patch, 'installed_versions', side_effect=[{}, updated]), \
             mock_patch.object(patch, 'run') as run:
            patch.install_hotfix_packages()
            run.assert_called_once_with(patch.APT_INSTALL + list(updated))

    def test_rejects_a_stale_signed_candidate(self):
        updated = {'inithooks': '2.3.11', 'confconsole': '2.2.7', 'tklbam': '1.5.8'}
        with mock_patch.object(patch, 'installed_versions', side_effect=[{}, updated]), \
             mock_patch.object(patch, 'run'), \
             self.assertRaisesRegex(ValueError, 'confconsole 2.2.8 or later required'):
            patch.install_hotfix_packages()

    def test_exact_candidates_are_bound_to_apt_index_bytes(self):
        hashes = {'confconsole': 'a' * 64, 'inithooks': 'b' * 64}
        rules = {name: {'minimum_version': '1', 'version': '2', 'sha256': digest}
                 for name, digest in hashes.items()}
        with tempfile.TemporaryDirectory() as directory:
            metadata = Path(directory) / 'packages.json'
            metadata.write_text(json.dumps(rules))
            with mock_patch.object(patch, 'HOTFIX_PACKAGES', metadata), \
                 mock_patch.object(patch, 'installed_versions', return_value={}), \
                 mock_patch.object(patch, 'run', side_effect=['SHA256: ' + hashes['confconsole'],
                                                            'SHA256: ' + hashes['inithooks'], '']) as run:
                self.assertEqual(patch.install_hotfix_packages(), rules)
                run.assert_called_with(patch.APT_INSTALL + ['confconsole=2', 'inithooks=2'])
            with mock_patch.object(patch, 'HOTFIX_PACKAGES', metadata), \
                 mock_patch.object(patch, 'installed_versions', return_value={}), \
                 mock_patch.object(patch, 'run', return_value='SHA256: ' + 'f' * 64) as run, \
                 self.assertRaisesRegex(ValueError, 'signed APT candidate bytes differ'):
                patch.install_hotfix_packages()
            run.assert_called_once_with(['apt-cache', 'show', 'confconsole=2'])


if __name__ == '__main__':
    unittest.main()
