import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


class SecurityActionsTest(unittest.TestCase):
    def run_patch(self, failing=False):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            actions = root / 'actions'
            actions.mkdir()
            (actions / '0-update').write_text('  # no action\n\nupdate -o quiet=2\n')
            (actions / '3-download').write_text('')
            (actions / '5-install').write_text(
                'autoclean -y\n'
                'dist-upgrade -y     -o APT::Get::Show-Upgraded=true '
                ' -o Dir::Etc::sourcelist=/etc/apt/sources.list.d/security.sources.sources '
                ' -o Dir::Etc::sourceparts=nonexistent '
                ' -o DPkg::Options::=--force-confdef -o DPkg::Options::=--force-confold\n'
                'update -qq --quiet=2 -oquiet=1\n')
            bin_dir = root / 'bin'
            bin_dir.mkdir()
            calls = root / 'calls'
            apt = bin_dir / 'apt-get'
            apt.write_text('#!/usr/bin/python3\nimport json,os,sys\n'
                           'with open(os.environ["CALLS"],"a") as f: '
                           'f.write(json.dumps(sys.argv[1:])+"\\n")\n'
                           'sys.exit(42 if os.environ.get("FAIL") and sys.argv[1]=="autoclean" else 0)\n')
            apt.chmod(0o755)
            for name, body in {'invoke-rc.d': 'exit 0', 'dpkg-divert': 'exit 0',
                               'dpkg-query': 'exit 0', 'readlink': 'echo boot/vmlinuz-test'}.items():
                path = bin_dir / name
                path.write_text('#!/bin/sh\n' + body + '\n')
                path.chmod(0o755)
            source = (Path(__file__).resolve().parents[1] / 'patches/secupdates/conf').read_text()
            script = root / 'conf'
            script.write_text(source.replace('/etc/cron-apt/action.d/*', str(actions) + '/*'))
            env = dict(os.environ, PATH=str(bin_dir) + ':' + os.environ['PATH'], CALLS=str(calls))
            if failing:
                env['FAIL'] = '1'
            result = subprocess.run(['bash', '-e', str(script)], env=env, capture_output=True, text=True)
            return result, [json.loads(line) for line in calls.read_text().splitlines()]

    def test_actual_actions_preserve_options_and_remove_quiet(self):
        result, calls = self.run_patch()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, [
            ['update'], ['autoclean', '-y'],
            ['dist-upgrade', '-y', '-o', 'APT::Get::Show-Upgraded=true',
             '-o', 'Dir::Etc::sourcelist=/etc/apt/sources.list.d/security.sources.sources',
             '-o', 'Dir::Etc::sourceparts=nonexistent', '-o', 'DPkg::Options::=--force-confdef',
             '-o', 'DPkg::Options::=--force-confold'], ['update']])

    def test_failed_action_stops_processing(self):
        result, calls = self.run_patch(failing=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls, [['update'], ['autoclean', '-y']])


if __name__ == '__main__':
    unittest.main()
