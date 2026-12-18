import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import live_switch
import storage_guard as storage
from executor import Executor
from switch_fence import digest

BDF = '0000:45:00.0'
ROOT = '0000:40:03.1'
OTHER_ROOT = '0000:40:01.1'
DEVICE_ERRORS = [
    'I/O error, dev nvme1n1, sector 4003347076 op 0x1:(WRITE) flags 0x5800 phys_seg 1 prio class 2',
    'nvme1n1: I/O Cmd(0x1) @ LBA 4003348100, 1024 blocks, I/O Error (sct 0x0 / sc 0x6)',
    'XFS (nvme1n1p1): log recovery write I/O error at daddr 0x270e54 len 4096 error -5',
]


class Admission(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        controller = base / ROOT / BDF
        device = controller / 'nvme/nvme1/nvme1n1'
        (device / 'nvme1n1p1').mkdir(parents=True)
        block = base / 'block'
        block.mkdir()
        for p in [device, device / 'nvme1n1p1']:
            (block / p.name).symlink_to(p)
        (block / 'nvme0n1').symlink_to(base)
        change = patch.object(storage, 'BLOCK', block)
        change.start()
        self.addCleanup(change.stop)
        w = self.w = Executor.__new__(Executor)
        w.e = dict(pci={BDF: {'path': str(controller), 'class': '0x010802'}},
                   gpus={'gpu': {'root_port': OTHER_ROOT}})
        w.r = {'commands': [dict(rc=0, err='')]}
        w.save = Mock()
        w.run = Mock(return_value='-- cursor: s=abc')
        w.start_kernel_log_window(admission_nvme=BDF)
        w.run.return_value = '\n'.join(DEVICE_ERRORS)

    def test_admission_keeps_storage_evidence(self):
        self.w.check_kernel_log_window()
        self.assertEqual(self.w.r['separate_storage_errors'],
                         dict(controller=BDF, messages=DEVICE_ERRORS))
        self.assertIn('cat', self.w.run.call_args.args[0])

    def test_normal_window_never_inherits_admission_policy(self):
        self.w.run.return_value = '-- cursor: s=new'
        self.w.start_kernel_log_window()
        self.w.run.return_value = DEVICE_ERRORS[0]
        with self.assertRaises(AssertionError):
            self.w.check_kernel_log_window()

    def test_unknown_mixed_or_gpu_fault_is_fatal(self):
        for error in ('DPC: containment', 'NVRM: Xid', 'Uncorrected', 'BUG: pci',
                      'I/O error', 'WARNING: CPU: 7', 'RmInitAdapter failed',
                      'device recovery failed', 'Oops:', 'UBSAN:',
                      DEVICE_ERRORS[0] + ' I/O error', DEVICE_ERRORS[0].replace('nvme1', 'nvme0'),
                      DEVICE_ERRORS[0].replace('nvme1', 'nvme9')):
            with self.subTest(error=error), self.assertRaises(AssertionError):
                self.w.run.return_value = DEVICE_ERRORS[0] + '\n' + error
                self.w.check_kernel_log_window()

    def test_shared_branch_or_wrong_device_refused(self):
        with patch.dict(self.w.e['gpus']['gpu'], root_port=ROOT), self.assertRaises(AssertionError):
            self.w.check_kernel_log_window()
        with patch.dict(self.w.e['pci'][BDF], {'class': '0x030000'}), self.assertRaises(AssertionError):
            self.w.check_kernel_log_window()

    def test_storage_enrollment_rechecks_hold_on_io_error(self):
        self.w.admission_nvme = None
        self.w.e['switch_fence'] = dict(idle_guard=dict(offline_mount='/mnt/nvme0', nvme_bdf=BDF))
        with patch.object(live_switch, 'verify_idle') as verify:
            self.w.check_kernel_log_window()
            verify.assert_called_once_with(self.w)
            verify.side_effect = ValueError('Lost guard')
            with self.assertRaises(ValueError):
                self.w.check_kernel_log_window()


class StorageHold(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.units = Path(temp.name)
        self.marker = self.units / 'marker'
        self.marker.write_text('host /mnt/nvme0 ' + BDF)
        pins = {str(self.marker): digest(self.marker)}
        self.props = {}
        for unit in ('mnt-nvme0.mount', 'docker.socket'):
            (self.units / unit).symlink_to('/dev/null')
            self.props[unit] = dict(LoadState='masked', Job='',
                                    ActiveState='failed' if unit.endswith('.mount') else 'inactive')
        for unit in storage.SERVICES:
            drop = self.units / (unit + '.d') / storage.DROP_IN
            drop.parent.mkdir()
            drop.write_text('[Unit]\nConditionPathExists=!' + str(self.marker) + '\n')
            pins[str(drop)] = digest(drop)
            self.props[unit] = dict(LoadState='loaded', Job='', MainPID='0',
                                    ActiveState='inactive', DropInPaths=str(drop))
        self.spec = dict(idle_guard=dict(offline_mount='/mnt/nvme0', nvme_bdf=BDF), pinned_files=pins,
                         per_gpu=True, live_first=True, auto_rearm=True)
        self.w = Mock(e=dict(host_uuid='host', switch_fence=self.spec))
        self.w.run.side_effect = self.run_command
        self.jobs = ''
        self.mounts = '0 0 8:1 / / rw'
        original = storage.read
        for change in (patch.object(storage, 'SYSTEM', self.units),
                       patch.object(storage, 'MARKER', self.marker),
                       patch.object(storage, 'read', side_effect=lambda p:
                                    self.mounts if p == '/proc/self/mountinfo' else original(p))):
            change.start()
            self.addCleanup(change.stop)

    def run_command(self, args, *unused):
        if args[0] == 'nvidia-smi':
            return self.jobs
        self.assertEqual(args[:2], ['systemctl', 'show'])
        return '\n'.join(k + '=' + v for k, v in self.props[args[2]].items())

    def test_idle_with_installed_sisc_only_under_hold(self):
        live_switch.verify_idle(self.w)
        self.w.identity.assert_called_once()
        self.jobs = '50'
        with self.assertRaises(ValueError):
            live_switch.verify_idle(self.w)

    def test_active_queued_unmasked_or_unguarded_refused(self):
        for name, override in [('sisc-node.service', dict(Job='42')),
                               ('docker.service', dict(ActiveState='active')),
                               ('docker.socket', dict(LoadState='loaded')),
                               ('containerd.service', dict(MainPID='12')),
                               ('containerd.service', dict(DropInPaths='')),
                               ('mnt-nvme0.mount', dict(LoadState='loaded'))]:
            with self.subTest(name=name), patch.dict(self.props[name], override), self.assertRaises(ValueError):
                live_switch.verify_idle(self.w)

    def test_missing_mask_or_modified_pin_refused(self):
        with patch.dict(self.spec['pinned_files'], {str(self.marker): 'changed'}), self.assertRaises(ValueError):
            live_switch.verify_idle(self.w)
        (self.units / 'docker.socket').unlink()
        with self.assertRaises(ValueError):
            live_switch.verify_idle(self.w)

    def test_mounted_or_managed_host_is_ineligible(self):
        with patch.dict(self.w.e, native_units=[{}]), self.assertRaises(ValueError):
            live_switch.verify_idle(self.w)
        self.mounts += '\n0 0 8:2 / /mnt/nvme0 rw'
        with self.assertRaises(ValueError):
            live_switch.verify_idle(self.w)
