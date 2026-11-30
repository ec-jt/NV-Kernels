#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
import importlib.util
from pathlib import Path
import unittest
import json
import tempfile

spec=importlib.util.spec_from_file_location('report',Path(__file__).with_name('lab-pcie-report.py'))
r=importlib.util.module_from_spec(spec);spec.loader.exec_module(r)

class Triage(unittest.TestCase):
    def setUp(self):
        self.identity={'host_uuid':'host','hostname':'test','boot':'a-b'}
        self.inventory={'identity':self.identity,'gpus':{},'switches':{}}
        for uuid,bdf,port,physical in [('GPU-A','0000:04:00.0','0000:03:00.0',24),('GPU-B','0000:05:00.0','0000:03:01.0',32)]:
            self.inventory['gpus'][uuid]={'uuid':uuid,'bdf':bdf,'path':['0000:00:03.1','0000:02:00.0',port,bdf],
                'upstream_port':port,'switch':{'management_bdf':'0000:02:00.1','device':'switchtec0','physical_port':physical}}
        self.status={'boot':'ab','updated_at':100,'last_gpu_query_rc':0,'visible_gpus':2,'journal_queue_drops':0}

    def analyse(self,events,**kwargs):
        return r.analyse(self.inventory,self.status,[{'boot':'ab','time':90,**e} for e in events],now=101,**kwargs)

    def test_saved_config_arrays_and_objects_are_deduplicated(self):
        changes = [
            {"boot": "ab", "time": 90, "kind": "bridge_bus_numbers_changed",
             "bdf": "0000:02:00.0", "after": [0, 0, 0]},
            {"boot": "ab", "time": 91, "kind": "snapshot_change",
             "bdf": "0000:02:00.0", "after": {"bus": [0, 0, 0], "link": "down"}},
            {"boot": "ab", "time": 91, "kind": "snapshot_change",
             "bdf": "0000:02:00.0", "after": {"link": "down", "bus": [0, 0, 0]}},
            {"boot": "ab", "time": 92, "kind": "bridge_bus_numbers_changed",
             "bdf": "0000:02:00.0", "after": [2, 3, 5]},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "events.jsonl").write_text("\n".join(json.dumps(e) for e in changes + changes))
            events, warnings = r.saved_events(d, self.identity)
        self.assertEqual(len(events), 3)
        self.assertEqual(events[0]["after"], [0, 0, 0])
        self.assertEqual(events[-1]["after"], [2, 3, 5])
        self.assertEqual(warnings, [])

    def test_source_port_not_root(self):
        d=self.analyse([{'message':'pcieport 0000:00:03.1: AER: Correctable error message received from 0000:03:01.0'},
                        {'message':'pcieport 0000:03:01.0: RxErr'}])
        self.assertEqual(len(d['cases']),1)
        self.assertEqual(d['cases'][0]['gpus'],['GPU-B'])
        self.assertEqual(d['cases'][0]['kind'],'gpu_connection')
        self.assertEqual(d['cases'][0]['replacement_supported'],[])

    def test_reused_address_after_swap_is_not_attributed_to_wrong_gpu(self):
        self.inventory['gpus']['GPU-new']={**self.inventory['gpus']['GPU-B'],'uuid':'GPU-new'}
        d=self.analyse([{'message':'pcieport 0000:03:01.0: RxErr'}])
        self.assertEqual(d['cases'][0]['kind'],'unmapped')
        self.assertIn('Multiple GPU UUIDs',d['cases'][0]['mapping_warning'])

    def test_collateral_loss_not_another_defective_gpu(self):
        d=self.analyse([{'time':90,'message':'pcieport 0000:03:01.0: RxErr'},
            {'time':91,'message':'pcieport 0000:00:03.1: DPC: containment event'},
            {'time':92,'message':'NVRM: Xid (PCI:0000:04:00): 79, GPU has fallen off the bus'}])
        self.assertEqual(len(d['cases']),1)
        self.assertEqual(d['cases'][0]['key'],'gpu:GPU-B')
        self.assertIn('0000:04:00.0',d['cases'][0]['collateral_addresses'])

    def test_root_counter_is_not_uplink_evidence(self):
        d=self.analyse([{'kind':'aer_increase','bdf':'0000:00:03.1','file':'aer_rootport_total_err_cor','counter':'total','after':10}])
        self.assertEqual(d['cases'],[])

    def test_recovery_action_is_not_a_new_failed_part(self):
        d=self.analyse([{'message':'NVRM: Xid (PCI:0000:04:00): 154, GPU recovery action changed to OS Reboot'}])
        self.assertEqual(d['cases'],[])
        self.assertEqual(len(d['driver_recovery_notices']),1)

    def test_sampled_recovery_action_is_only_a_notice(self):
        d = self.analyse([{"kind": "gpu_recovery_requested", "uuid": "GPU-A",
                           "bdf": "0000:04:00.0", "after": "Reboot", "severe": True}])
        self.assertEqual(d["cases"], [])
        self.assertEqual(len(d["driver_recovery_notices"]), 1)

    def test_actual_uplink_receiver_error(self):
        d=self.analyse([{'message':'pcieport 0000:00:03.1: BadTLP'}])
        self.assertEqual(d['cases'][0]['kind'],'switch_uplink')
        self.assertIn('motherboard-to-Switchtec',d['cases'][0]['first_action'])

    def test_xid_alone_does_not_condemn_connector(self):
        d=self.analyse([{'message':'NVRM: Xid (PCI:0000:04:00): 13, Graphics Exception'}])
        self.assertEqual(d['cases'][0]['kind'],'gpu_access_unknown')
        self.assertIn('without a localized link error',d['cases'][0]['first_action'])

    def test_old_boot_cannot_be_attributed(self):
        d=self.analyse([{'boot':'old','message':'pcieport 0000:03:01.0: RxErr'}])
        self.assertEqual(d['cases'],[])

    def test_stale_telemetry_is_unknown(self):
        self.status['updated_at']=0
        d=r.analyse(self.inventory,self.status,[],now=500)
        self.assertFalse(d['telemetry']['fresh'])
        self.assertIsNone(d['telemetry']['visible_gpus'])

    def test_nic_errors_do_not_make_gpu_swap_recommendations(self):
        sample={'boot':'ab','pci':{'0000:01:00.0':{'path':['0000:00:01.1','0000:01:00.0'],'driver':'mlx5_core'}}}
        d=self.analyse([{'message':'pcieport 0000:00:01.1: BadDLLP'}],sample=sample)
        self.assertEqual(d['cases'][0]['kind'],'network_connection')

    def test_replacement_requires_controlled_evidence(self):
        event={'message':'pcieport 0000:03:01.0: RxErr'}
        test={'path_key':'gpu:GPU-B','component':'riser','asset_label':'R1','outcome':'fault_followed_component'}
        d=self.analyse([event],repair_results={'tests':[test]})
        self.assertEqual(d['cases'][0]['replacement_supported'],[])
        test.update(single_variable=True,known_good_control=True,comparable_workload=True,comparable_link_policy=True,
                    before_evidence='before.json',after_evidence='after.json',operator='operator',recorded_at_utc='2026-11-30T00:00:00Z')
        d=self.analyse([event],repair_results={'tests':[test]})
        self.assertEqual(d['cases'][0]['replacement_supported'][0]['component'],'riser')

if __name__=='__main__':unittest.main()
