"""Stage a confirmed failed connection for a manual next boot; never reboot.

The enrolled default entry and tested kernel digest must still match. Existing
entries and PCIe flags are retained. A failed GRUB update restores prior files.
"""
import hashlib,json,os,re,shlex,subprocess,time
from pathlib import Path

HOST_UUID=Path('/sys/class/dmi/id/product_uuid')
BOOT_ID=Path('/proc/sys/kernel/random/boot_id')
GRUB=Path('/boot/grub/grub.cfg')
SCRIPTS=Path('/etc/grub.d')
DEFAULT=Path('/etc/default/grub.d/zzzzzzzzzzzzzzzzzzzzzz-lab-gpu-recovery.cfg')
BDF=re.compile(r'[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]')

def digest(value):return hashlib.sha256(value).hexdigest()
def command(args):
    p=subprocess.run(args,capture_output=True,text=True,timeout=120)
    assert p.returncode==0,'GRUB command failed: '+args[0]
    return p.stdout.strip()
def default_entry(text):
    defaults={v for v in re.findall(r'^\s*set default="([^"]+)"',text,re.M) if '$' not in v}
    assert len(defaults)==1,'GRUB default is not one explicit entry'
    ident=next(iter(defaults));entries=[]
    for entry in re.findall(r'(?m)^menuentry [^\n]*\{\n.*?^\}',text,re.S):
        m=re.search(r"--id\s+(['\"])([^'\"]+)\1",entry.splitlines()[0])
        if m and m[2]==ident:entries.append(entry)
    assert len(entries)==1,'Default must be a unique supported top-level entry'
    return ident,entries[0]
def kernel_line(entry):
    lines=re.findall(r'^\s*linux\s+(.+)$',entry,re.M);assert len(lines)==1
    words=shlex.split(lines[0]);assert words and words[0].startswith('/boot/')
    assert len(re.findall(r'^\s*initrd\s+',entry,re.M))==1
    return Path(words[0])
def snapshot(config):
    expected=config.get('isolation_kernel_sha256');assert re.fullmatch('[0-9a-f]{64}',expected or ''),'Boot isolation needs a validated kernel digest'
    ident,entry=default_entry(GRUB.read_text());kernel=kernel_line(entry)
    assert kernel.is_file() and digest(kernel.read_bytes())==expected,'Default kernel differs from the isolation-capable release'
    assert digest(Path('/boot/vmlinuz-'+os.uname().release).read_bytes())==expected,'Running kernel differs from reviewed default'
    env=command(['grub-editenv','list']);assert not dict(l.split('=',1) for l in env.splitlines() if '=' in l).get('next_entry'),'One-time boot already pending'
    return {'entry_id':ident,'entry_sha256':digest(entry.encode()),'kernel_sha256':expected,'default_fragment_sha256':digest(DEFAULT.read_bytes()) if DEFAULT.exists() else None}
def source_port(enrollment,plan):
    assert plan['action']=='isolate_recover' and plan.get('attempt_limit')==1 and plan.get('allow_automatic_reboot') is False
    port=plan['source_port'];assert BDF.fullmatch(port)
    registered=enrollment['ports'][port];uuid=plan['quarantine_gpu_uuid'];gpu=enrollment['gpus'][uuid]
    assert registered['eligible'] and registered['gpu_uuid']==uuid and gpu['port']==port
    assert gpu['bdf']==plan['quarantine_gpu_bdf'] and registered['root_port']==plan['root_port']
    saved=enrollment['pci'][port];assert saved['vendor']=='0x11f8' and saved['device']=='0x4052' and saved['class']=='0x060400'
    assert saved['path'].endswith('/'+plan['upstream']+'/'+port)
    return port

def add_port(entry,port,ident):
    assert BDF.fullmatch(port) and re.fullmatch(r'lab-gpu-recovery-[0-9]+',ident)
    kernel_line(entry);lines=entry.splitlines();result=[];ports=None
    for line in lines:
        if re.match(r'^\s*linux\s+',line):
            values=re.findall(r'(?:^|\s)lab_gpu_isolate=([^\s]+)',line);assert len(values)<=1,'Duplicate isolation parameters'
            assert line.count('lab_gpu_isolate')==len(values),'Unsupported quoted isolation parameter'
            previous=values[0].split(',') if values else [];assert len(previous)==len(set(previous)) and all(BDF.fullmatch(p) for p in previous)
            ports=sorted(set(previous)|{port});value='lab_gpu_isolate='+','.join(ports)
            line=re.sub(r'lab_gpu_isolate=[^\s]+',value,line) if values else line+' '+value
        result.append(line)
    assert ports is not None
    result[0]=re.sub(r"--id\s+(['\"])[^'\"]+\1","--id '"+ident+"'",result[0],count=1)
    result[0]=re.sub(r"^menuentry\s+(['\"])[^'\"]+\1","menuentry 'GPU recovery with failed connection isolated'",result[0],count=1)
    return '\n'.join(result),ports

def atomic_file(path,data,mode):
    tmp=path.with_suffix(path.suffix+'.new');assert not tmp.exists()
    with tmp.open('wb') as f:os.fchmod(f.fileno(),mode);f.write(data);f.flush();os.fsync(f.fileno())
    os.replace(tmp,path)
    fd=os.open(path.parent,os.O_RDONLY)
    try:os.fsync(fd)
    finally:os.close(fd)

def stage(enrollment,plan,state,evidence):
    state=Path(state);evidence=Path(evidence);assert (state/'HOLD').exists()
    assert HOST_UUID.read_text().strip()==enrollment['host_uuid']
    assert BOOT_ID.read_text().strip()==enrollment['boot']
    control=json.loads((state/'control.json').read_text());assert control['attempt_used'] and not control['armed']
    assert not (state/'pending-boot-isolation.json').exists(),'A prior boot isolation plan needs review'
    port=source_port(enrollment,plan);baseline=enrollment['boot_isolation']
    current=snapshot({'isolation_kernel_sha256':baseline['kernel_sha256']});assert current==baseline,'Boot configuration changed since enrollment'
    old_cfg=GRUB.read_bytes();_,original=default_entry(old_cfg.decode());stamp=str(time.time_ns());ident='lab-gpu-recovery-'+stamp
    entry,ports=add_port(original,port,ident);script=SCRIPTS/('09_lab_gpu_recovery_'+stamp);assert not script.exists()
    old_default=DEFAULT.read_bytes() if DEFAULT.exists() else None;old_mode=DEFAULT.stat().st_mode&0o777 if DEFAULT.exists() else 0o644
    backup=evidence/'boot-isolation-before';backup.mkdir(mode=0o700)
    (backup/'grub.cfg').write_bytes(old_cfg)
    if old_default is not None:(backup/'default-fragment').write_bytes(old_default)
    result={'state':'staging','host_uuid':enrollment['host_uuid'],'boot':enrollment['boot'],'source_port':port,'gpu_uuid':plan['quarantine_gpu_uuid'],'gpu_bdf':plan['quarantine_gpu_bdf'],'next_boot_isolations':ports,'entry_id':ident,'previous_entry':baseline['entry_id'],'script':str(script),'manual_reboot_required':True,'survivor_revalidation_required':True,'automatic_attempt_spent':True,'created_at':time.time()}
    record=evidence/'boot-isolation.json';atomic_file(record,(json.dumps(result,indent=2)+'\n').encode(),0o600)
    try:
        atomic_file(script,('#!/bin/sh\nexec tail -n +3 $0\n'+entry+'\n').encode(),0o755)
        atomic_file(DEFAULT,("GRUB_DEFAULT='"+ident+"'\n").encode(),0o644)
        command(['update-grub']);command(['grub-script-check',str(GRUB)])
        new_ident,new_entry=default_entry(GRUB.read_text());assert new_ident==ident and new_entry==entry
        assert original in GRUB.read_text(),'Prior default entry was not retained'
        result.update(state='staged_for_manual_boot',finished=time.time(),grub_cfg_sha256=digest(GRUB.read_bytes()))
        atomic_file(state/'pending-boot-isolation.json',(json.dumps(result,indent=2)+'\n').encode(),0o600)
    except Exception as exc:
        script.unlink(missing_ok=True)
        if old_default is None:DEFAULT.unlink(missing_ok=True)
        else:atomic_file(DEFAULT,old_default,old_mode)
        try:
            command(['update-grub']);command(['grub-script-check',str(GRUB)])
            assert default_entry(GRUB.read_text())==default_entry(old_cfg.decode())
        except Exception:
            atomic_file(GRUB,old_cfg,0o644);command(['grub-script-check',str(GRUB)])
        result.update(state='staging_failed_rolled_back',failure_kind=type(exc).__name__,finished=time.time())
        atomic_file(record,(json.dumps(result,indent=2)+'\n').encode(),0o600);raise
    atomic_file(record,(json.dumps(result,indent=2)+'\n').encode(),0o600)
    return result
