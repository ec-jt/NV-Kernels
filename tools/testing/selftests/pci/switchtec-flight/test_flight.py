import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import flight

BDF = '0000:c2:00.0'
MGMT = '0000:c1:00.1'
LABELS = 'device="switchtec3",bdf="'+MGMT+'"'


class Recorder(unittest.TestCase):
    def test_telemetry(self):
        sample = '\n'.join('switchtec_'+s.replace('@',LABELS) for s in [
            'die_temp_celsius{@} 56', 'temp_read_success{@} 1',
            'port_link_gen{@,pport="24"} 4', 'port_ltssm_info{@,pport="24",state="L0"} 1',
            'stack_event_counter{@,stack="3",port_mask="0",counter="4",event="SURPRISE_DOWN_ERR"} 8'])
        row = flight.decode(sample)[MGMT]
        self.assertEqual(row['ports']['24'], dict(link_gen=4, ltssm='L0'))
        self.assertEqual(row['stacks']['3/0/4/SURPRISE_DOWN_ERR'],8)
        self.assertEqual(row['die_temp_celsius'],56)
        self.assertIsNone(flight.decode(sample.replace('success{'+LABELS+'} 1',
                                                      'success{'+LABELS+'} 0'))[MGMT]['die_temp_celsius'])

    def test_missing_export(self):
        with self.assertRaises(ValueError):
            flight.decode('node_other 1')

    def test_trace(self):
        for name in ('aer_event', 'pcie_link_event'):
            self.assertEqual(flight.LINK.search(f' task [002] ... 12.01: {name}: {BDF} test')[1], BDF)

    def test_readonly(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)/BDF
            p.mkdir()
            for file, value in [('vendor','0x11f8'),('device','0x4052'),('class','0x060400')]:
                (p/file).write_text(value)
            cfg = bytearray(4096)
            for offset, value in [(0,0x405211f8),(0x100,0x18010002),(0x180,1),(0x184,32),
                                   (0x18c,32),(0x198,0x105)]:
                cfg[offset:offset+4] = value.to_bytes(4, 'little')
            (p/'config').write_bytes(cfg)
            reg = flight.snapshot(BDF,p.parent)
            self.assertEqual((reg['ue_status'],reg['ue_severity'],reg['first_error_pointer']), (32,32,5))
            self.assertEqual((p/'config').read_bytes(), cfg)
            (p/'config').write_bytes(b'\xff'*4096)
            with self.assertRaises(OSError):
                flight.snapshot(BDF,p.parent)
            (p/'vendor').write_text('0x10de')
            self.assertEqual(flight.snapshot(BDF,p.parent), {})
            self.assertEqual(flight.snapshot('../outside',p.parent), {})


if __name__ == '__main__':
    unittest.main()
