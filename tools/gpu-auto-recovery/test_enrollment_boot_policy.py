import json,tempfile,unittest,time,hashlib
from pathlib import Path
from unittest.mock import patch,MagicMock
import controller

class CombinedBootPolicies(unittest.TestCase):
 def test_revalidation_with_boot_isolation_preserves_resources_and_budget(self):
  with tempfile.TemporaryDirectory() as td:
   root=Path(td);state=root/'state';state.mkdir();watch=root/'watch';watch.mkdir();pci=root/'pci';pci.mkdir();cfg=root/'host.json';peer=root/'peer';peer.write_text('verified')
   bars='0x1000 0x1fff 0x200\n0x4000 0x7fff 0x2200\n';snapshot={};gpus={};inventory={}
   for index,u in enumerate(['GPU-a','GPU-b']):
    gpu=f'0000:0{4+index}:00.0';port=f'0000:03:0{index}.0';path=['0000:00:01.1','0000:02:00.0',port,gpu];p=pci/gpu;p.mkdir()
    snapshot[gpu]={'path':str(p.resolve()),'resource':bars,'vendor':'0x10de'};snapshot[port]={'vendor':'0x11f8','device':'0x4052','path':str(pci/port),'resource':bars}
    gpus[u]={'bdf':gpu,'width':16,'port':port,'root_port':path[0]};inventory[u]={'path':path,'switch':{'management_bdf':'0000:02:00.1','physical_port':24+index*8}}
   config={'revalidate_after_boot':True,'persist_failed_isolation':True,'peer_check':str(peer),'peer_sha256':hashlib.sha256(peer.read_bytes()).hexdigest()};cfg.write_text(json.dumps(config))
   (state/'control.json').write_text(json.dumps({'armed':True,'attempt_used':False,'budget_id':'keep-this-budget'}));(state/'enrollment.json').write_text(json.dumps({'boot':'old','gpus':gpus,'pci':snapshot}));(watch/'inventory.json').write_text(json.dumps({'identity':{'host_uuid':'host','boot':'new'},'gpus':inventory}));(watch/'status.json').write_text(json.dumps({'boot':'new','updated_at':time.time(),'journal_queue_drops':0}))
   evidence=root/'evidence';evidence.mkdir();(evidence/'containers.private.json').write_text('[]');probe=MagicMock();probe.w=evidence;probe.gpu.return_value={u:{'bdf':g['bdf'],'action':'None','width':16} for u,g in gpus.items()}
   def command(args,timeout=40):return '\n'.join(f'{u}, {g["bdf"]}, None, 16' for u,g in gpus.items()) if args[0]=='nvidia-smi' else '{}'
   def read(path):return 'host' if str(path).endswith('product_uuid') else 'new'
   original_stat=Path.stat
   def checked_stat(p,*args,**kwargs):
    value=original_stat(p,*args,**kwargs)
    if p==cfg:
     mocked=MagicMock(wraps=value);mocked.st_uid=0;mocked.st_mode=value.st_mode;return mocked
    return value
   with patch.object(controller,'STATE',state),patch.object(controller,'WATCH',watch),patch.object(controller,'CONFIG',cfg),patch.object(controller,'ROOT',pci),patch.object(controller,'read',side_effect=read),patch.object(controller.os,'geteuid',return_value=0),patch.object(controller,'validate_config',return_value=set(gpus)),patch.object(controller,'pci',return_value=snapshot),patch.object(controller,'Executor',return_value=probe),patch.object(controller,'command',side_effect=command),patch('boot_isolation.snapshot',return_value={'entry_id':'reviewed'}) as boot_snapshot,patch.object(Path,'stat',checked_stat):
    controller.enrollment(after_boot=True);boot_snapshot.assert_called_once_with(config)
   control=json.loads((state/'control.json').read_text());self.assertEqual(control['budget_id'],'keep-this-budget');self.assertTrue(control['armed']);self.assertFalse(control['attempt_used']);self.assertEqual(json.loads((state/'enrollment.json').read_text())['pci'],snapshot)

if __name__=='__main__':unittest.main()
