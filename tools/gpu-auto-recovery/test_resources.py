import tempfile,unittest
from pathlib import Path
from unittest.mock import Mock,patch
from executor import Executor

def resources(bar0,bar1):
 return '\n'.join(' '.join(hex(x) for x in r) for r in [bar0,bar1])+'\n'

class ResourceValidation(unittest.TestCase):
 def fixture(self,root,second=False,shrunk=False):
  bus=root/'devices'/'0000:00:01.1';bus.mkdir(parents=True)
  zero='0x0 0x0 0x0\n'
  (bus/'resource').write_text(zero*7+resources((0x10000000,0x1fffffff,0x200),(0x100000000,0x8ffffffff,0x2200)))
  sysfs=root/'pci';sysfs.mkdir()
  original=resources((0x11000000,0x11ffffff,0x200),(0x200000000,0x2ffffffff,0x2200))
  moved=resources((0x12000000,0x12ffffff,0x200),(0x300000000,0x37fffffff if shrunk else 0x3ffffffff,0x2200))
  worker=Executor.__new__(Executor);worker.e={'pci':{}};worker.config_valid=Mock(return_value=True);gpus={}
  for i in range(2 if second else 1):
   bdf=f'0000:03:0{i}.0';p=bus/bdf;p.mkdir();(p/'resource').write_text(moved);(sysfs/bdf).symlink_to(p,target_is_directory=True)
   worker.e['pci'][bdf]={'resource':original};gpus[str(i)]={'bdf':bdf}
  return worker,sysfs,gpus
 def test_reallocated_bar_with_preserved_capacity_passes(self):
  with tempfile.TemporaryDirectory() as d:
   worker,root,gpus=self.fixture(Path(d))
   with patch('executor.ROOT',root):worker.resource_check(gpus)
 def test_shrunken_bar_refuses_survivor_admission(self):
  with tempfile.TemporaryDirectory() as d:
   worker,root,gpus=self.fixture(Path(d),shrunk=True)
   with patch('executor.ROOT',root),self.assertRaisesRegex(AssertionError,'capacity shrank'):worker.resource_check(gpus)
 def test_overlapping_gpu_allocations_refuse_admission(self):
  with tempfile.TemporaryDirectory() as d:
   worker,root,gpus=self.fixture(Path(d),second=True)
   with patch('executor.ROOT',root),self.assertRaisesRegex(AssertionError,'overlap'):worker.resource_check(gpus)

if __name__=='__main__':unittest.main()
