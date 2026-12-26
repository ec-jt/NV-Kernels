# SPDX-License-Identifier: GPL-2.0
"""Exercise the generator and the module load decision without systemd or PCI access."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import boot_guard as bg


def h(data):
    return hashlib.sha256(data).hexdigest()


class BootGuard(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bundle = self.root / 'bundle'
        self.bundle.mkdir()
        self.mod = self.root / 'lab_branch_guard'
        self.config = self.root / 'host.json'
        self.config.write_bytes(b'config')
        names = ['controller.py', 'branch_recovery.py', 'switch_windows.py',
                 'branch_persistence.py', 'lab_branch_guard.ko']
        for name in names:
            (self.bundle / name).write_text(name)
        meta = dict(host_uuid='host', release='kernel', config=h(b'config'), kernel_sha=h(b'kernel'),
                    files={name: h(name.encode()) for name in names})
        manifest = self.bundle / 'manifest.json'
        manifest.write_text(json.dumps(meta))
        self.profile = dict(host_uuid='host', release='kernel', marker='lab.test=1',
                            package=str(self.bundle), deployment=str(self.config),
                            generator='/etc/systemd/system-generators/guard-test',
                            manifest=h(manifest.read_bytes()), build_id='00' * 20,
                            kernel_notes=h(b'notes'))
        for key, value in dict(MODULE=self.mod, HOST_CONFIG=self.config).items():
            p = patch.object(bg, key, value)
            p.start()
            self.addCleanup(p.stop)
        def mock(key, **kwargs):
            p = patch(key, **kwargs)
            self.addCleanup(p.stop)
            return p.start()
        self.selected = mock('boot_guard.selected', return_value=True)
        mock('boot_guard.checked')
        self.call = mock('boot_guard.subprocess.run', side_effect=self.populate)
        reader = Path.read_bytes
        def read(path):
            if path == Path('/sys/kernel/notes'):
                return b'notes'
            if path == Path('/boot/vmlinuz-kernel'):
                return b'kernel'
            return reader(path)
        mock('pathlib.Path.read_bytes', new=read)

    def populate(self, *a, **kw):
        (self.mod / 'parameters').mkdir(parents=True)
        (self.mod / 'initstate').write_text('live')
        (self.mod / 'notes').mkdir()
        (self.mod / 'notes/.note.gnu.build-id').write_bytes(bytes(36))
        for name in bg.PARAMETERS:
            path = self.mod / 'parameters' / name
            path.touch()
            path.chmod(0o200)

    def test_generator_only_selects_tick(self):
        source = bg.render(self.profile, Path(bg.__file__).read_text())
        compile(source, 'configured', 'exec')
        self.assertIn('PROFILE = {', source)
        bg.generate(self.profile, self.root)
        out = list(self.root.glob('*.service.d/*.conf'))
        self.assertEqual(len(out), 1)
        body = out[0].read_text()
        self.assertIn(self.profile['generator'] + ' --ensure', body)
        self.assertIn(str(self.bundle / 'controller.py') + ' tick', body)
        self.assertNotIn('boot-gate', body)
        self.call.assert_not_called()

    def test_rev4_workload_conditions(self):
        old = 'lab.rev4_eight=118-b0caf466'
        marker = 'lab.rev5=9fe920f683-228fe22092'
        current = dict(self.profile, targets=[
            f'GPU-00000000-0000-0000-0000-{i:012x}@0000:{i+2:02x}:00.0/0000:{i+1:02x}:00.0'
            for i in range(8)], scoped_parkd=True, marker=marker, rev4_workload_marker=old)
        units = self.root / 'system'
        paths = [Path(unit + '.d/99-rev4-profile.conf') for unit in
                 ('docker.socket', 'docker.service', 'sisc-node.service')]
        text = ('[Unit]\nConditionKernelCommandLine=' + old +
                '\nConditionPathExists=!/var/lib/lab-gpu-recover/HOLD\n')
        for path in paths:
            (units / path).parent.mkdir(parents=True)
            (units / path).write_text(text)
        with patch.object(bg, 'SYSTEM_UNITS', units):
            early = self.root / 'early'
            self.selected.return_value = False
            bg.generate(current, early, self.root)
            self.assertFalse(early.exists())
            self.selected.return_value = True
            bg.generate(current, early, self.root)
            for path in paths:
                self.assertEqual((units / path).read_text(), text)
                self.assertEqual((early / path).read_text(), text.replace(old, marker))
            (units / paths[-1]).write_text(text + 'ConditionPathExists=/extra\n')
            rejected = self.root / 'rejected'
            with self.assertRaisesRegex(RuntimeError, 'Changed unit conditions'):
                bg.generate(current, rejected, self.root)
            self.assertFalse(any((rejected / path).exists() for path in paths))
            for changes in (dict(marker='lab.rev5=test\n[Unit]'), dict(scoped_parkd=False),
                            dict(rev4_workload_marker='lab.rev4_eight=')):
                with self.assertRaisesRegex(RuntimeError, 'migration'):
                    bg.validate(dict(current, **changes))

    def test_pinned_recorder(self):
        script = self.bundle / 'lab-pcie-watch.py'
        script.write_bytes(b'watch')
        profile = dict(self.profile, recorder_sha256=h(b'watch'))
        bg.generate(profile, self.root)
        body = next(self.root.glob('lab-pcie-watch.service.d/*.conf')).read_text()
        self.assertIn(profile['generator'] + ' --recorder', body)
        self.assertIn(str(script), body)
        bg.verify_recorder(profile)
        script.write_bytes(b'changed')
        with self.assertRaisesRegex(RuntimeError, 'Recorder changed'):
            bg.verify_recorder(profile)
        self.selected.return_value = False
        with self.assertRaisesRegex(RuntimeError, 'Wrong boot'):
            bg.verify_recorder(profile)
        self.call.assert_not_called()

    def test_rescue_boot(self):
        self.selected.return_value = False
        bg.generate(self.profile, self.root)
        self.assertFalse(list(self.root.glob('*.service.d')))
        with self.assertRaises(RuntimeError):
            bg.ensure(self.profile)
        self.call.assert_not_called()

    def test_load_exactly_once(self):
        bg.ensure(self.profile)
        bg.ensure(self.profile)
        self.call.assert_called_once_with(
            ['/usr/sbin/insmod', str(self.bundle / 'lab_branch_guard.ko')], timeout=20, check=True)

    def test_changed_manifest_or_kernel(self):
        for key in ('manifest', 'kernel_notes'):
            with self.assertRaises(RuntimeError):
                bg.ensure(dict(self.profile, **{key: 'f' * 64}))
        self.call.assert_not_called()

    def test_changed_module_on_disk(self):
        (self.bundle / 'lab_branch_guard.ko').write_bytes(b'changed')
        with self.assertRaises(RuntimeError):
            bg.ensure(self.profile)
        self.call.assert_not_called()

    def test_wrong_config(self):
        self.config.write_bytes(b'other')
        with self.assertRaises(RuntimeError):
            bg.ensure(self.profile)
        self.call.assert_not_called()

    def test_incompatible_loaded_module_is_never_replaced(self):
        self.populate()
        with self.assertRaises(RuntimeError):
            bg.ensure(dict(self.profile, build_id='01' * 20))
        (self.mod / 'parameters/ack_empty').unlink()
        with self.assertRaises(RuntimeError):
            bg.ensure(self.profile)
        self.call.assert_not_called()

    def test_no_other_files(self):
        (self.bundle / 'controller.pyc').touch()
        with self.assertRaises(RuntimeError):
            bg.ensure(self.profile)
        self.call.assert_not_called()


if __name__ == '__main__':
    unittest.main()
