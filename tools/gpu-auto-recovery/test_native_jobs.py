import hashlib,tempfile,unittest,signal
from pathlib import Path
from unittest.mock import patch
import native_jobs as n

class NativeJobTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.marker=self.root/'HOLD';self.mod=self.root/'process.py';self.mod.write_text(str(self.marker));self.exe=self.root/'endpoint';self.exe.write_text('fixture')
        self.item={'kind':'brigid','uid':1000,'hashes':{str(self.mod):n.digest(self.mod),str(self.exe):n.digest(self.exe)},'launch_module':str(self.mod),'executables':[str(self.exe)],'release_dir':'/release'}
        self.worker=n.NativeJobs([self.item],self.root)
    def tearDown(self):self.tmp.cleanup()
    def proc(self,pid,private=False):
        rows={10:{'pid':10,'tick':1,'ppid':11,'uid':1000,'exe':str(self.exe),'cwd':'/run','argv':[str(self.exe)]},11:{'pid':11,'tick':2,'ppid':1,'uid':1000,'exe':'/bin/sh','cwd':'/release','argv':['sh','-c','python3 -m ops.process exec spec']}}
        return rows[pid]
    def test_only_registered_executable_and_launch_ancestry_admitted(self):
        with patch.object(n,'process',side_effect=self.proc):self.assertTrue(self.worker.match(10))
        self.item['release_dir']='/another-release'
        with patch.object(n,'process',side_effect=self.proc),self.assertRaises(AssertionError):self.worker.match(10)
    def test_owned_job_captured_even_without_nvml_listing(self):
        with patch.object(n,'process',side_effect=self.proc):self.worker.inspect_all([10,11])
        self.assertEqual(set(self.worker.rows),{'10'})
    def test_private_launch_state_saved_locally(self):
        with patch.object(n,'process',side_effect=self.proc):self.worker.match(10)
        p=self.root/'native-launches.private.json';self.assertEqual(p.stat().st_mode&0o777,0o600)
    def test_pid_reuse_is_never_signalled(self):
        with patch.object(n.os,'pidfd_open',return_value=55,create=True),patch.object(n.os,'close'),patch.object(n,'process',return_value={'tick':99}),patch.object(n.signal,'pidfd_send_signal',create=True) as send:
            with self.assertRaises(AssertionError):n.send({'pid':10,'tick':1},signal.SIGTERM)
            send.assert_not_called()
    def test_duplicate_registration_rejected(self):
        self.worker.config.append(dict(self.item))
        with patch.object(n,'process',side_effect=self.proc),self.assertRaises(AssertionError):self.worker.match(10)
    def test_drain_keeps_launch_hold_and_sends_once(self):
        with patch.object(n,'process',side_effect=self.proc):self.worker.match(10)
        self.marker.write_text('held')
        with patch.object(n,'send') as send,patch.object(n,'alive',return_value=False):self.worker.drain()
        send.assert_called_once();self.assertTrue(self.marker.exists())
    def test_changed_executable_after_drain_rejected(self):
        with patch.object(n,'process',side_effect=self.proc):self.worker.match(10)
        self.exe.write_text('changed')
        with patch.object(n,'send'),patch.object(n,'alive',return_value=False),self.assertRaises(AssertionError):self.worker.drain()

if __name__=='__main__':unittest.main()

class DashboardReaderTests(unittest.TestCase):
    def test_zombie_reader_is_not_waited_on(self):
        with patch.object(n,'process',return_value={'tick':3,'state':'Z'}):self.assertFalse(n.alive({'pid':10,'tick':3}))
    def test_unregistered_reader_not_signalled(self):
        with tempfile.TemporaryDirectory() as d:
            w=n.NativeJobs([{'kind':'brigid'}],d)
            with patch.object(n,'process',return_value={'pid':10,'ppid':11,'argv':['python3','training.py'],'exe':'/usr/bin/python3','uid':1000}),patch.object(n,'send') as send:
                with self.assertRaises(AssertionError):w.pause_dashboard_readers([10])
                send.assert_not_called()
    def test_only_reader_killed_parent_resumed(self):
        child={'pid':10,'ppid':11,'tick':1,'uid':1000,'exe':'/usr/bin/nvidia-smi','argv':['nvidia-smi','--query-gpu=index,power.draw,power.limit,utilization.gpu,memory.used,memory.total','--format=csv,noheader,nounits','--loop=10']}
        parent={'pid':11,'ppid':1,'tick':2,'uid':1000,'argv':['python3','-B','-u','-c',"import sys; exec(compile(sys.stdin.buffer.read(10), 'loom-brigid-dashboard', 'exec'))"]}
        with tempfile.TemporaryDirectory() as d:
            w=n.NativeJobs([{'kind':'brigid'}],d)
            with patch.object(n,'process',side_effect=lambda p:child if p==10 else parent),patch.object(n,'send') as send,patch.object(n,'alive',side_effect=lambda r:r['pid']==11):
                w.pause_dashboard_readers([10,10]);w.resume_dashboard_readers()
                self.assertEqual(send.call_args_list[0].args,(parent,signal.SIGSTOP));self.assertEqual(send.call_args_list[1].args,(child,signal.SIGTERM));self.assertEqual(send.call_args_list[2].args,(parent,signal.SIGCONT))
