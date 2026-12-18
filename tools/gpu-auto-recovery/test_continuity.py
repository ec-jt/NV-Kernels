"""Recovery owner and refusal tests. No real device, process or service operations."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
import continuity as c
import switch_fence as sf


class Continuity(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for name, dest in [('RUN', root), ('STATE', root), ('CTL', root/'control')]:
            p = patch.object(c, name, dest)
            p.start()
            self.addCleanup(p.stop)
        self.w = Mock()
        self.w.r = {}
        jobs = {str(i):dict(bdf=str(i),pid=i+100,unit='lab-ctx-'+str(i),minor=i) for i in range(8)}
        self.w.e = dict(boot='B',host_uuid='h',gpus={u:dict(bdf=u,port=u) for u in jobs},
                        switch_fence={'idle_guard':{}})
        self.w.plan = dict(action='recover_gpu',fault='missing')
        self.manifest = dict(target='6',jobs=jobs,scope='independent',port='6',bdf='6',control='pin',bar1_peers=1,
                             p2p_before=dict(boot='B',target='6',output='PASS 64MiB peer copy\n'*2))
        for obj, method, value in [(c.rev,'selected','6'),(sf,'single_plan',dict(self.w.plan))]:
            p = patch.object(obj, method, return_value=value)
            p.start()
            self.addCleanup(p.stop)

    def test_independent(self):
        c.scope(self.w,self.manifest)
        self.assertEqual(len(c.Trial(self.manifest).survivors),7)

    def test_missing_p2p(self):
        for evidence in [dict(bar1_peers=0), dict(p2p_before={}),
                         dict(p2p_before=dict(self.manifest['p2p_before'],output='PASS 64MiB peer copy'))]:
            with self.assertRaises(ValueError):
                c.scope(self.w,dict(self.manifest,**evidence))

    def test_wrong_target_or_shared(self):
        for k,v in [('scope','shared'),('bdf','7'),('target','7'),('port','1')]:
            with self.assertRaises(ValueError):
                c.scope(self.w,dict(self.manifest,**{k:v}))

    def test_no_other_role(self):
        self.w.e['native_units'] = ['busy']
        with self.assertRaises(ValueError):
            c.scope(self.w,self.manifest)

    def test_multiple_users_of_one_gpu(self):
        for key in ['minor','pid','unit']:
            jobs = self.manifest['jobs']
            with patch.dict(jobs['7'],{key:jobs['6'][key]}),self.assertRaises(ValueError):
                c.scope(self.w,self.manifest)

    def test_unexpected_work(self):
        jobs = {'gpu':dict(pid=42)}
        c.check_apps('42, gpu',jobs)
        for bad in ['', '42, other', '42, gpu\n42, gpu', '42, gpu\n43, gpu', '41, gpu']:
            with self.assertRaises(ValueError):
                c.check_apps(bad,jobs)

    def test_target_not_quiet(self):
        self.w.r['commands'] = [dict(rc=0,out='123',err='')]
        with patch.object(c.time,'sleep'), self.assertRaises(ValueError):
            c.clean_target(self.w,self.manifest)

    def test_spread_never_uses_shared_recovery(self):
        self.w.plan['action'] = 'recover_switch'
        with patch.dict(c.os.environ,{'LAB_GPU_CONTEXT_TRIAL':'bad'}), patch.object(sf,'confirm'), \
                patch.object(sf,'check_prior'), patch.object(sf.time,'sleep'), \
                patch.object(sf,'STATE',c.RUN),patch.object(c.live,'recover') as normal:
            consume = Mock()
            with self.assertRaises(ValueError):
                sf.execute(self.w,Mock(),consume,c.RUN/'enrollment')
            normal.assert_not_called()
            consume.assert_not_called()
            self.w.unload_driver.assert_not_called()

    def test_reboot_request_blocks_action(self):
        with patch.object(c,'load_trial',return_value=self.manifest),patch.object(sf,'digest',return_value='pin'), \
                patch.object(c,'pci'),patch.object(c.live,'checked_tree'),patch.object(c.rev,'keep_driver',return_value=False):
            consume = Mock()
            with self.assertRaises(ValueError):
                c.recover(self.w,Mock(),consume,Mock(),'abc')
            consume.assert_not_called()
            self.assertFalse((c.RUN/'release-target').exists())

    def test_only_endpoint_and_one_attempt(self):
        self.manifest['jobs']['6']['pid']=2147483647
        def recovered(w, enrollment, continuity):
            self.assertEqual(len(continuity.survivors),7)
            w.r['survivors'] = self.w.gpu()
            w.r['failed_uuids'] = []
        with patch.object(c,'load_trial',return_value=self.manifest),patch.object(sf,'digest',return_value='pin'), \
                patch.object(c,'pci'),patch.object(c.live,'checked_tree'),patch.object(c.rev,'keep_driver',return_value=True), \
                patch.object(c.Trial,'check'),patch.object(c,'clean_target'),patch.object(c.rev,'recover_endpoint',side_effect=recovered) as local:
            consume = Mock()
            c.recover(self.w,Mock(),consume,Mock(),'abc')
            consume.assert_called_once_with(self.w)
            self.assertEqual(local.call_count,1)
            self.assertEqual(self.w.r['drain_scope'],['6'])
            self.assertTrue(self.w.r['passed'])
            self.w.unload_driver.assert_not_called()
            self.w.capture_and_drain.assert_not_called()

    def test_join_delayed_real_xid(self):
        import time
        at = time.time() - 10
        dpc = 'pcieport 0000:c2:00.0: DPC: containment event, status:0x0021: unmasked uncorrectable error detected'
        event = dict(kind='kernel',boot='ab',realtime_us=str(int(at*1e6)),message=dpc)
        incident = dict(captured_at=at+0.3, trigger=[event])
        m = dict(boot='ab',port='0000:c2:00.0',bdf='0000:c3:00.0',utc=at-10,expires=time.monotonic()+15)
        path = c.RUN/'active.json'
        path.write_text(json.dumps(m))
        pin = sf.digest(path)
        def journal(gpu='c3', late=1, boot='ab', extra=False):
            header = dict(_BOOT_ID=boot,_TRANSPORT='kernel')
            rows = [dict(header,MESSAGE=dpc,__REALTIME_TIMESTAMP=event['realtime_us']),
                    dict(header,MESSAGE='NVRM: Xid (PCI:0000:'+gpu+':00): 79, fallen',
                         __REALTIME_TIMESTAMP=str(int((at+late)*1e6)))]
            if extra:
                rows.append(dict(rows[0],MESSAGE=dpc.replace('c2','c0')))
            return Mock(return_value='\n'.join(map(json.dumps,rows)))
        with patch.object(c,'MANIFEST',path):
            self.assertIsNone(c.corroborate(dict(incident,captured_at=at-100),pin,journal()))
            joined = c.corroborate(incident,pin,journal())
            self.assertEqual(len(joined['recent_events']),2)
            self.assertNotIn('recent_events',incident)
            for bad in (journal('c4'),journal(late=6),journal(boot='ba'),journal(extra=True)):
                self.assertIs(c.corroborate(incident,pin,bad),incident)
            with self.assertRaises(ValueError):
                c.corroborate(incident,'changed',journal())
