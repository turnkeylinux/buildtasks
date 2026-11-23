"""Release image guards must reject both current and legacy Hub identities."""
import importlib.machinery
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = (
    'patches/library-19.0.3/conf/post-overlay',
    'patches/library-19.0.4/conf/post-overlay',
    'patches/library-19.0-hotfix/conf/post-overlay',
)
IDENTITIES = (
    'turnkey-mail/state.json',
    'turnkey-mail/registration.json',
    'turnkey-hub/state.json',
    'turnkey-hub/registration.json',
)


class HubIdentityGuardTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for name, content in (
                ('etc/os-release', 'ID=debian\nVERSION_ID=13\n'),
                ('etc/turnkey_version', 'turnkey-lamp-19.0-trixie-amd64\n'),
                ('etc/default/inithooks', 'RUN_FIRSTBOOT=true\n')):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)

    def assert_guards_identities(self, check):
        check()
        for name in IDENTITIES:
            with self.subTest(identity=name):
                identity = self.root / 'var/lib' / name
                identity.parent.mkdir(parents=True, exist_ok=True)
                identity.write_text('{}')
                try:
                    with self.assertRaisesRegex(ValueError, 'initialized service state'):
                        check()
                finally:
                    identity.unlink()

    def test_ec2_hotfix_factory_guard(self):
        loader = importlib.machinery.SourceFileLoader('test_ec2_hotfix_guard', str(ROOT / 'bin/ec2-hotfix.py'))
        module = loader.load_module()
        self.assert_guards_identities(lambda: module.factory(self.root))

    def test_overlay_pristine_guards(self):
        for number, path in enumerate(SCRIPTS):
            with self.subTest(script=path):
                loader = importlib.machinery.SourceFileLoader('test_overlay_guard_%d' % number, str(ROOT / path))
                module = loader.load_module()
                with patch.object(module, 'ROOT', self.root), patch.object(module, 'run', return_value='amd64'):
                    self.assert_guards_identities(module.pristine)


if __name__ == '__main__':
    unittest.main()
