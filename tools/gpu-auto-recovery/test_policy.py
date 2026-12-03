import copy,unittest
from policy import decide,workload_subset

class PolicyTests(unittest.TestCase):
 def setUp(self):
  self.e={'host_uuid':'host','boot':'ab-cd','armed_at':100,'gpus':{'bad':{'bdf':'0000:c3:00.0','port':'0000:c2:00.0','root_port':'0000:c0:01.1'},'good':{'bdf':'0000:c4:00.0','port':'0000:c2:01.0','root_port':'0000:c0:01.1'},'other':{'bdf':'0000:04:00.0','port':'0000:03:00.0','root_port':'0000:00:03.1'}},'ports':{'0000:c2:00.0':{'gpu_uuid':'bad','eligible':True,'baseline_link_width':16,'root_port':'0000:c0:01.1','upstream':'0000:c1:00.0','management':'0000:c1:00.1'}}}
  self.h={'boot':'abcd','updated_at':200,'journal_queue_drops':0}
  self.i={'identity':{'host_uuid':'host','boot':'abcd'},'captured_at':200,'trigger':[{'boot':'abcd','realtime_us':'200000000','message':'pcieport 0000:c0:01.1: DPC: containment event, ERR_FATAL received from 0000:c2:00.0'},{'message':'NVRM: Xid (PCI:0000:c3:00): 79, GPU has fallen off the bus.'},{'message':'NVRM: Xid (PCI:0000:c4:00): 79, GPU has fallen off the bus.'}]}
 def plan(self,**kw):return decide(self.e,self.i,self.h,205,**kw)
 def test_source_not_collateral(self):
  p=self.plan();self.assertEqual(p['action'],'isolate_recover');self.assertEqual(p['quarantine_gpu_uuid'],'bad');self.assertEqual(p['surviving_neighbour'],'good');self.assertEqual(p['expected_survivors'],['good','other'])
 def test_single_attempt(self):self.assertEqual(self.plan(attempt_used=True)['action'],'wait')
 def test_maintenance(self):self.assertEqual(self.plan(maintenance=True)['action'],'wait')
 def test_identity(self):self.i['identity']['host_uuid']='other';self.assertEqual(self.plan()['action'],'hold')
 def test_boot(self):self.h['boot']='new';self.assertEqual(self.plan()['action'],'hold')
 def test_stale_heartbeat(self):self.h['updated_at']=0;self.assertEqual(self.plan()['action'],'hold')
 def test_historical_loss_is_only_accepted_at_validated_baseline(self):
  self.e['journal_queue_drop_baseline']=50;self.h['journal_queue_drops']=50
  self.assertNotEqual(self.plan().get('reason'),'Telemetry is stale or has lost journal events')
  for count in [49,51]:
   self.h['journal_queue_drops']=count
   self.assertEqual(self.plan()['reason'],'Telemetry is stale or has lost journal events')
 def test_queue_loss(self):self.h['journal_queue_drops']=1;self.assertEqual(self.plan()['action'],'hold')
 def test_old_incident(self):self.i['captured_at']=99;self.assertEqual(self.plan()['action'],'ignore')
 def test_ambiguous_source(self):self.i['trigger'].append({'message':'DPC: containment ERR_FATAL received from 0000:c2:01.0'});self.assertEqual(self.plan()['action'],'hold')
 def test_root_source_not_gpu(self):self.i['trigger'][0]['message']=self.i['trigger'][0]['message'].replace('received from 0000:c2:00.0','received from 0000:c1:00.0');self.assertEqual(self.plan()['action'],'hold')
 def test_corrected_only(self):self.i['trigger']=[{'message':'RxErr BadTLP'}];self.assertEqual(self.plan()['action'],'ignore')
 def test_unrelated_network_fault(self):self.i['trigger']=[{'message':'DPC: containment ERR_FATAL received from 0000:01:00.0'}];self.assertEqual(self.plan()['action'],'ignore')
 def test_xid_alone_no_source(self):self.i['trigger']=self.i['trigger'][1:];self.assertEqual(self.plan()['action'],'hold')
 def test_preexisting_absent(self):self.e['ports']['0000:c2:00.0']['baseline_link_width']=0;self.assertEqual(self.plan()['action'],'hold')
 def test_old_context_not_source(self):self.i['trigger']=self.i['trigger'][1:];self.i['recent_events']=[{'realtime_us':'150000000','message':'DPC: containment ERR_FATAL received from 0000:c2:00.0'}];self.assertEqual(self.plan()['action'],'hold')
 def test_workloads(self):
  result=workload_subset([{'id':'badjob','running':True,'gpu_uuids':['bad']},{'id':'goodjob','running':True,'gpu_uuids':['good']},{'id':'cpu','running':True,'gpu_uuids':[]},{'id':'ambiguous','running':True,'gpu_uuids':None},{'id':'stopped','running':False,'gpu_uuids':['good']}],['good','other'],'bad')
  self.assertEqual(result,{'restart':['goodjob','cpu'],'quarantine':['badjob'],'unresolved':['ambiguous']})
if __name__=='__main__':unittest.main()
