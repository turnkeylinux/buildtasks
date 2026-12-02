"""Exercise ISO conversion identity opt-in without mounts or real images."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class PlatformIdentityTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.bt = self.base / 'bt'
        (self.bt / 'bin').mkdir(parents=True)
        (self.bt / 'config').mkdir()
        self.commands = self.base / 'commands'
        self.commands.mkdir()
        for script in ('bt-container', 'bt-ec2'):
            shutil.copy2(ROOT / script, self.bt / script)
        ec2 = self.bt / 'bt-ec2'
        ec2.write_text(ec2.read_text().replace('/root/ec2-setup.done', str(self.base / 'ec2-setup.done')))
        shutil.copy2(ROOT / 'bin/parse-appname-version', self.bt / 'bin')
        (self.bt / 'config/common.cfg').write_text(
            f'BT_BUILDS="{self.base}/builds"\nBT_ISOS="{self.base}/isos"\n')
        (self.bt / 'config/aws.cfg').write_text('')
        stub = '''name=$(basename "$0")
case "$name" in
 git) echo fixture ;;
 turnkey-version) if [[ " $* " == *" -a "* ]]; then echo "${PARSED_VERSION:-core 19.1 trixie amd64}"; else echo 19; fi ;;
 dpkg) echo amd64 ;;
 grep|netstat) exit 1 ;;
 tklpatch-extract-iso)
   root=turnkey-core-19.1-trixie-amd64.rootfs
   mkdir -p "$root"/{etc,dev,sys,proc}
   printf '%s\\n' "${SOURCE_IDENTITY:-turnkey-core-19.1-trixie-amd64}" > "$root/etc/turnkey_version"
   if [[ ${SYMLINK_IDENTITY:-} == 1 ]]; then mv "$root/etc/turnkey_version" "$root/etc/actual"; ln -s actual "$root/etc/turnkey_version"; fi ;;
 tklpatch-apply) cat "$1/etc/turnkey_version" > "$OBSERVED"; exit 77 ;;
esac
'''
        for name in ('git', 'turnkey-version', 'dpkg', 'grep', 'netstat', 'mount', 'umount',
                     'tklpatch-extract-iso', 'tklpatch-apply'):
            self.stub(self.commands / name, stub)
        for name in ('aws-setup', 'ec2-setup', 'iso-download', 'iso-verify', 'purge-pkgs'):
            self.stub(self.bt / 'bin' / name, 'exit 0')
        self.env = dict(os.environ, PATH=str(self.commands) + ':' + os.environ['PATH'],
                        OBSERVED=str(self.base / 'observed'), BT_DEBUG='1')

    def stub(self, path, body):
        path.write_text('#!/bin/bash\n' + body + '\n')
        path.chmod(0o755)

    def run_conversion(self, script, *options, **env):
        return subprocess.run([str(self.bt / script), *options, 'core-19.1-trixie-amd64'],
                              env=dict(self.env, **env), text=True, capture_output=True)

    def test_opt_in_stamps_before_patching_and_default_stays_unchanged(self):
        for script, expected in (('bt-container', '19.1.2'), ('bt-ec2', '19.1.10')):
            for enabled in (False, True):
                with self.subTest(script=script, enabled=enabled):
                    options = ['--testing'] if script == 'bt-ec2' else []
                    if enabled:
                        options.append('--profile-identity-19.1')
                    result = self.run_conversion(script, *options)
                    self.assertEqual(result.returncode, 77, result.stderr)
                    version = expected if enabled else '19.1'
                    self.assertEqual((self.base / 'observed').read_text(),
                                     f'turnkey-core-{version}-trixie-amd64\n')

    def test_opt_in_rejects_wrong_and_symlinked_identity(self):
        for script in ('bt-container', 'bt-ec2'):
            options = ['--profile-identity-19.1'] + (['--testing'] if script == 'bt-ec2' else [])
            for env in ({'SOURCE_IDENTITY': 'turnkey-core-19.0-trixie-amd64'}, {'SYMLINK_IDENTITY': '1'}):
                with self.subTest(script=script, env=env):
                    result = self.run_conversion(script, *options, **env)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn('source identity', result.stderr)

    def test_rejects_other_versions_and_duplicate_option(self):
        result = subprocess.run([str(self.bt / 'bt-container'), '--profile-identity-19.1',
                                 'core-19.0-trixie-amd64'], env=self.env, text=True, capture_output=True)
        self.assertIn('requires 19.1', result.stderr)
        result = self.run_conversion('bt-ec2', '--testing', '--profile-identity-19.1',
                                     PARSED_VERSION='core 19.0 trixie amd64')
        self.assertIn('requires 19.1', result.stderr)
        for script in ('bt-container', 'bt-ec2'):
            result = self.run_conversion(script, '--profile-identity-19.1', '--profile-identity-19.1')
            self.assertIn('duplicate profile identity', result.stderr)

    def test_rootfs_mode_rejects_profile_option(self):
        result = self.run_conversion('bt-container', '--profile-identity-19.1', '--rootfs', '/unused')
        self.assertIn('requires ISO input', result.stderr)


if __name__ == '__main__':
    unittest.main()
