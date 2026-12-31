import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import controller_pin as pin


class TestControllerPin(unittest.TestCase):
    def setUp(self):
        td = TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.config = self.root / 'config'
        self.config.write_text('{}')
        self.p = dict(host_uuid='board', release='rev5', marker='trial', generator='/etc/runtime',
                      commit='reviewed', installed='/etc/generator')
        self.runtime = dict(self.p, deployment=str(self.config), manifest='base')
        self.entry = dict(deployment=str(self.config), package=str(self.root / 'pkg'), sha256='a'*64)
        self.p['packages'] = {'base': self.entry}

    def select(self):
        return pin.select(self.p, 'PROFILE = ' + repr(self.runtime))

    def test_select_and_preserve_original_checks(self):
        output = pin.unit(self.p, self.select())
        self.assertIn(' --check ' + self.entry['sha256'] + '\n', output)
        self.assertNotIn('ExecStartPre=\n', output)
        self.assertEqual(output.count('controller.py tick'), 1)
        self.assertNotIn('parkd', output)

    def test_mixed_profiles(self):
        for key in ('host_uuid', 'release', 'generator', 'marker', 'deployment', 'manifest'):
            with patch.dict(self.runtime, {key: 'other'}), self.assertRaises((RuntimeError, KeyError)):
                self.select()
        for name in ('/tmp/../other', '/pkg\nExecStart=other', 'relative'):
            with patch.dict(self.entry, package=name), self.assertRaises(RuntimeError):
                self.select()

    def test_check_every_file_and_binding(self):
        root = self.root / 'pkg'
        root.mkdir()
        with patch.object(pin, 'CONFIG', self.config), patch.object(pin, 'checked', Path.read_bytes):
            files = {}
            for name in ('controller.py', 'reversible.py', 'downstream.py', 'endpoint_recovery.py'):
                (root / name).write_text(name)
                files[name] = pin.digest(root / name)
            meta = dict(files=files, host_uuid='board', release='rev5',
                        controller_commit='reviewed', config=pin.digest(self.config))
            f = root / 'manifest.json'
            f.write_text(json.dumps(meta))
            self.entry['sha256'] = pin.digest(f)
            pin.verify(self.p, self.entry)
            for path in (root / 'extra', root / 'downstream.py', self.config, f):
                old = path.read_bytes() if path.exists() else None
                path.write_text('bad')
                with self.assertRaises(RuntimeError):
                    pin.verify(self.p, self.entry)
                if old is None:
                    path.unlink()
                else:
                    path.write_bytes(old)
