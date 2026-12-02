import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[1]


class DirectContainerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.bt = self.base / 'buildtasks'
        for name in ('bin', 'config', 'patches/headless', 'patches/container'):
            (self.bt / name).mkdir(parents=True)
        shutil.copy2(REPO / 'bt-container', self.bt)
        shutil.copy2(REPO / 'bin/parse-appname-version', self.bt / 'bin')
        shutil.copy2(REPO / 'bin/rootfs-mounts', self.bt / 'bin')
        (self.bt / 'config/common.cfg').write_text(
            'BT_BUILDS="' + str(self.base / 'builds') + '"\n'
            'BT_ISOS="' + str(self.base / 'isos') + '"\n')
        self.stubdir = self.base / 'stubs'
        self.stubdir.mkdir()
        for name in ('purge-pkgs', 'rootfs-cleanup', 'aptconf-tag', 'build-tag'):
            self.stub(self.bt / 'bin' / name, 'exit 0')
        for name in ('iso-download', 'iso-verify', 'generate-signature', 'generate-buildenv'):
            self.stub(self.bt / 'bin' / name, 'echo unexpected ISO operation >&2; exit 1')
        self.stub(self.stubdir / 'tklpatch-apply', 'echo "$(basename "$2")" >> "$1/patch-order"')
        self.root = self.base / 'source root'
        (self.root / 'etc').mkdir(parents=True)
        (self.root / 'var/spool/postfix').mkdir(parents=True)
        (self.root / 'etc/turnkey_version').write_text('turnkey-core-19.0.5-trixie-amd64\n')
        (self.root / 'etc/data').write_text('original\n')
        os.setxattr(self.root / 'etc/data', b'user.turnkey-qa', b'preserved')
        self.env = dict(os.environ, PATH=str(self.stubdir) + ':' + os.environ['PATH'])

    @staticmethod
    def stub(path, body):
        path.write_text('#!/bin/bash\n' + body + '\n')
        path.chmod(0o755)

    def run_bt(self, *args):
        return subprocess.run([str(self.bt / 'bt-container'), *map(str, args)],
                              env=self.env, text=True, capture_output=True)

    def test_direct_conversion_preserves_source_and_applies_container_patches(self):
        result = self.run_bt('--rootfs', self.root, 'core-19.0.5-trixie-amd64')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        outputs = list((self.base / 'builds/container').glob('direct-*/*.tar.gz'))
        self.assertEqual(len(outputs), 1)
        with tarfile.open(outputs[0], 'r:gz') as archive:
            self.assertEqual(archive.extractfile('./etc/data').read(), b'original\n')
            self.assertEqual(archive.getmember('./etc/data').pax_headers.get(
                'SCHILY.xattr.user.turnkey-qa'), 'preserved')
            self.assertEqual(archive.extractfile('./patch-order').read(), b'headless\ncontainer\n')
        self.assertFalse((self.root / 'patch-order').exists())
        for suffix in ('.sha256', '.sha512', '.buildenv'):
            self.assertTrue(Path(str(outputs[0]) + suffix).is_file())
        self.assertFalse(list((self.base / 'builds/container').glob('direct-*/*.rootfs')))

    def test_failed_patch_removes_copied_root(self):
        self.stub(self.stubdir / 'tklpatch-apply', 'exit 1')
        result = self.run_bt('--rootfs', self.root, 'core-19.0.5-trixie-amd64')
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(list((self.base / 'builds/container').glob('direct-*/*.rootfs')))
        self.assertTrue((self.root / 'etc/data').is_file())

    @unittest.skipUnless(shutil.which('zstd'), 'requires zstd')
    def test_zstd_template_preserves_files_and_pax_attributes(self):
        result = self.run_bt('--compression', 'zstd', '--rootfs', self.root,
                             'core-19.0.5-trixie-amd64')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        output, = (self.base / 'builds/container').glob('direct-*/*.tar.zst')
        tar = subprocess.check_output(['zstd', '-qdc', str(output)])
        with tempfile.TemporaryFile() as data:
            data.write(tar)
            data.seek(0)
            with tarfile.open(fileobj=data, mode='r:') as archive:
                self.assertEqual(archive.extractfile('./etc/data').read(), b'original\n')
                self.assertEqual(archive.getmember('./etc/data').pax_headers.get(
                    'SCHILY.xattr.user.turnkey-qa'), 'preserved')
        for suffix in ('.sha256', '.sha512', '.buildenv'):
            self.assertTrue(Path(str(output) + suffix).is_file())

    @unittest.skipUnless(os.environ.get('QA_CAPABILITY_TESTS') == '1',
                         'requires file capability support and setcap')
    def test_file_capability_survives_archive_and_pve_style_extraction(self):
        source = self.root / 'etc/capable'
        shutil.copy2('/bin/true', source)
        subprocess.run(['setcap', 'cap_net_raw=ep', str(source)], check=True)
        original = os.getxattr(source, 'security.capability')
        result = self.run_bt('--rootfs', self.root, 'core-19.0.5-trixie-amd64')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        archive = next((self.base / 'builds/container').glob('direct-*/*.tar.gz'))
        restored = self.base / 'restored'
        restored.mkdir()
        subprocess.run(['tar', '--xattrs', '--xattrs-include=user.*',
                        '--xattrs-include=security.capability', '-xzf', str(archive),
                        '-C', str(restored)], check=True)
        self.assertEqual(os.getxattr(restored / 'etc/capable', 'security.capability'),
                         original)

    @unittest.skipUnless(os.environ.get('QA_MOUNT_TESTS') == '1', 'requires a disposable mount-capable worker')
    def test_bind_mounts_are_excluded_and_workspace_mounts_are_detached(self):
        mounted = self.root / 'external[1]'
        mounted.mkdir()
        external = self.base / 'external'
        external.mkdir()
        (external / 'must-not-copy').write_text('private\n')
        subprocess.run(['mount', '--bind', str(external), str(mounted)], check=True)
        self.addCleanup(subprocess.run, ['umount', str(mounted)], check=True)
        self.stub(self.stubdir / 'tklpatch-apply',
                  'mkdir -p "$1/workspace-mount"\n'
                  'if [ "$(basename "$2")" = headless ]; then '
                  'mount --bind "' + str(external) + '" "$1/workspace-mount"; fi')
        result = self.run_bt('--rootfs', self.root, 'core-19.0.5-trixie-amd64')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        output = next((self.base / 'builds/container').glob('direct-*/*.tar.gz'))
        with tarfile.open(output, 'r:gz') as archive:
            self.assertNotIn('./external[1]/must-not-copy', archive.getnames())
            self.assertNotIn('./workspace-mount/must-not-copy', archive.getnames())
        self.assertTrue((external / 'must-not-copy').is_file())
        self.assertFalse(list((self.base / 'builds/container').glob('direct-*/*.rootfs')))

    @unittest.skipUnless(os.environ.get('QA_MOUNT_TESTS') == '1', 'requires a disposable mount-capable worker')
    def test_patch_failure_detaches_workspace_mount(self):
        external = self.base / 'external'
        external.mkdir()
        (external / 'preserve').write_text('safe\n')
        self.stub(self.stubdir / 'tklpatch-apply',
                  'mkdir -p "$1/workspace-mount"\n'
                  'mount --bind "' + str(external) + '" "$1/workspace-mount"\nexit 1')
        result = self.run_bt('--rootfs', self.root, 'core-19.0.5-trixie-amd64')
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue((external / 'preserve').is_file())
        self.assertFalse(list((self.base / 'builds/container').glob('direct-*/*.rootfs')))

    @unittest.skipUnless(os.environ.get('QA_MOUNT_TESTS') == '1', 'requires a disposable mount-capable worker')
    def test_unmount_failure_retains_workspace_and_fails(self):
        external = self.base / 'external'
        external.mkdir()
        self.stub(self.stubdir / 'tklpatch-apply',
                  'mkdir -p "$1/workspace-mount"\n'
                  'if [ "$(basename "$2")" = headless ]; then '
                  'mount --bind "' + str(external) + '" "$1/workspace-mount"; fi')
        self.stub(self.stubdir / 'umount', 'exit 1')
        result = self.run_bt('--rootfs', self.root, 'core-19.0.5-trixie-amd64')
        roots = list((self.base / 'builds/container').glob('direct-*/*.rootfs'))
        self.assertEqual(len(roots), 1)
        subprocess.run(['/usr/bin/umount', str(roots[0] / 'workspace-mount')], check=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Workspace mounts could not be removed', result.stdout)
        self.assertFalse(list((self.base / 'builds/container').glob('direct-*/*.tar.gz')))

    def test_identity_and_publication_are_rejected(self):
        result = self.run_bt('--rootfs', self.root, 'lamp-19.0.5-trixie-amd64')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('does not match', result.stderr)
        result = self.run_bt('--publish', '--rootfs', self.root, 'core-19.0.5-trixie-amd64')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('cannot be published', result.stderr)

    def test_iso_conversion_remains_available(self):
        for name in ('iso-download', 'iso-verify', 'generate-signature', 'generate-buildenv'):
            self.stub(self.bt / 'bin' / name, 'exit 0')
        self.stub(self.stubdir / 'tklpatch-extract-iso',
                  'mkdir -p turnkey-core-19.0.5-trixie-amd64.rootfs/var/spool/postfix\n'
                  'cp -a "' + str(self.root / 'etc/data') + '" '
                  'turnkey-core-19.0.5-trixie-amd64.rootfs/data')
        result = self.run_bt('core-19.0.5-trixie-amd64')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        output = self.base / 'builds/container/debian-13-turnkey-core_19.0.5-1_amd64.tar.gz'
        self.assertTrue(output.is_file())
        with tarfile.open(output, 'r:gz') as archive:
            self.assertEqual(archive.extractfile('./patch-order').read(), b'headless\ncontainer\n')
            self.assertEqual(archive.getmember('./data').pax_headers.get(
                'SCHILY.xattr.user.turnkey-qa'), 'preserved')


if __name__ == '__main__':
    unittest.main()
