import json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
import boot_isolation as b

ENTRY="""menuentry 'Validated kernel' --id 'original' {
 linux /boot/vmlinuz-any-name root=UUID=test pci=realloc=on lab_switchtec_gen3=0000:41:00.0 lab_gpu_gen3=0000:42:00.0 lab_gpu_isolate=0000:c2:00.0
 initrd /boot/initrd.img-any-name
}"""
class EntryTests(unittest.TestCase):
 def test_append_preserves_prior_isolation_and_gen3(self):
  new,ports=b.add_port(ENTRY,'0000:42:01.0','lab-gpu-recovery-1')
  self.assertEqual(ports,['0000:42:01.0','0000:c2:00.0']);self.assertEqual(new.count('lab_gpu_isolate='),1)
  for s in ['lab_switchtec_gen3=0000:41:00.0','lab_gpu_gen3=0000:42:00.0','vmlinuz-any-name','pci=realloc=on']:self.assertIn(s,new)
 def test_duplicate_parameter_is_refused(self):
  with self.assertRaises(AssertionError):b.add_port(ENTRY.replace(' root=',' lab_gpu_isolate=0000:42:01.0 root='),'0000:42:01.0','lab-gpu-recovery-1')
 def test_gpu_endpoint_not_in_port_registry_is_refused(self):
  with self.assertRaises((KeyError,AssertionError)):b.source_port({'ports':{}},{'action':'isolate_recover','source_port':'0000:43:00.0','attempt_limit':1,'allow_automatic_reboot':False})
 def test_ambiguous_fault_cannot_stage(self):
  with self.assertRaises(AssertionError):b.source_port({}, {'action':'hold'})
 def test_existing_port_not_duplicated(self):
  new,ports=b.add_port(ENTRY,'0000:c2:00.0','lab-gpu-recovery-2');self.assertEqual(ports,['0000:c2:00.0'])
 def test_non_explicit_default_refused(self):
  with self.assertRaises(AssertionError):b.default_entry('set default="${saved_entry}"\n'+ENTRY)

class TransactionTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.state=self.root/'state';self.state.mkdir();self.ev=self.root/'evidence';self.ev.mkdir();self.scripts=self.root/'scripts';self.scripts.mkdir();self.grub=self.root/'grub.cfg';self.grub.write_text('set default="original"\n'+ENTRY+'\n');self.default=self.root/'default.cfg'
  (self.root/'uuid').write_text('host');(self.root/'boot').write_text('boot');(self.state/'HOLD').write_text('held');(self.state/'control.json').write_text(json.dumps({'attempt_used':True,'armed':False,'budget_id':'unchanged'}))
  self.base={'entry_id':'original','entry_sha256':b.digest(ENTRY.encode()),'kernel_sha256':'a'*64,'default_fragment_sha256':None}
  port='0000:42:01.0';uuid='gpu';self.e={'host_uuid':'host','boot':'boot','boot_isolation':self.base,'ports':{port:{'eligible':True,'gpu_uuid':uuid,'root_port':'0000:40:01.1'}},'gpus':{uuid:{'port':port,'bdf':'0000:44:00.0'}},'pci':{port:{'vendor':'0x11f8','device':'0x4052','class':'0x060400','path':'/pci/0000:41:00.0/'+port}}};self.plan={'action':'isolate_recover','attempt_limit':1,'allow_automatic_reboot':False,'source_port':port,'quarantine_gpu_uuid':uuid,'quarantine_gpu_bdf':'0000:44:00.0','root_port':'0000:40:01.1','upstream':'0000:41:00.0'}
  self.patches=[patch.object(b,'HOST_UUID',self.root/'uuid'),patch.object(b,'BOOT_ID',self.root/'boot'),patch.object(b,'GRUB',self.grub),patch.object(b,'SCRIPTS',self.scripts),patch.object(b,'DEFAULT',self.default),patch.object(b,'snapshot',return_value=self.base)]
  for p in self.patches:p.start()
 def tearDown(self):
  for p in reversed(self.patches):p.stop()
  self.tmp.cleanup()
 def render(self,args):
  self.assertIn(args[0],['update-grub','grub-script-check'])
  if args[0]=='update-grub':
   ident=self.default.read_text().split("'")[1] if self.default.exists() else 'original'
   entries=[p.read_text().split('\n',2)[2].rstrip() for p in self.scripts.iterdir()]
   self.grub.write_text('set default="'+ident+'"\n'+ENTRY+'\n'+'\n'.join(entries)+'\n')
  return ''
 def test_stages_manual_boot_keeps_budget_and_prior_entry(self):
  old=(self.state/'control.json').read_bytes()
  with patch.object(b,'command',side_effect=self.render):r=b.stage(self.e,self.plan,self.state,self.ev)
  self.assertEqual(r['state'],'staged_for_manual_boot');self.assertIn(ENTRY,self.grub.read_text());self.assertEqual(old,(self.state/'control.json').read_bytes());self.assertTrue((self.state/'HOLD').exists());self.assertTrue((self.state/'pending-boot-isolation.json').exists())
 def test_update_failure_restores_default_and_cfg(self):
  old=self.grub.read_bytes();calls=[]
  def fail_once(args):
   calls.append(args)
   if len(calls)==1:raise AssertionError('simulated update failure')
   return self.render(args)
  with patch.object(b,'command',side_effect=fail_once),self.assertRaises(AssertionError):b.stage(self.e,self.plan,self.state,self.ev)
  self.assertEqual(b.default_entry(old.decode()),b.default_entry(self.grub.read_text()));self.assertFalse(self.default.exists());self.assertEqual(list(self.scripts.iterdir()),[]);self.assertFalse((self.state/'pending-boot-isolation.json').exists())
 def test_changed_grub_since_enrollment_writes_nothing(self):
  with patch.object(b,'snapshot',return_value={**self.base,'entry_id':'changed'}),self.assertRaises(AssertionError):b.stage(self.e,self.plan,self.state,self.ev)
  self.assertFalse(self.default.exists());self.assertEqual(list(self.scripts.iterdir()),[])

if __name__=='__main__':unittest.main()
