import os
from pathlib import Path
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / 'bin/purge-pkgs'


class PurgePackagesArguments(unittest.TestCase):
    def test_help_must_be_a_whole_argument(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'turnkey-faveo-helpdesk-19.1.rootfs'
            root.mkdir()
            commands = Path(temp) / 'commands'
            stub = Path(temp) / 'fab-chroot'
            stub.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$CAPTURE"\n')
            stub.chmod(0o755)
            env = dict(os.environ, PATH=temp + ':' + os.environ['PATH'], CAPTURE=str(commands))
            result = subprocess.run([str(SCRIPT), str(root), '--no-default', 'example'],
                                    text=True, capture_output=True, env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('apt-get purge -y', commands.read_text())
            self.assertNotIn('Syntax:', result.stdout)
            for option in ('-h', '--help'):
                result = subprocess.run([str(SCRIPT), str(root), option],
                                        text=True, capture_output=True, env=env)
                self.assertEqual(result.returncode, 1)
                self.assertIn('Syntax:', result.stdout)


if __name__ == '__main__':
    unittest.main()
