"""Registered native job drains; private launch state stays on the source host.

Native launchers remain held after partial recovery. This module never resets
hardware and never reconstructs an unreviewed native workload on fewer GPUs.
"""
import hashlib,json,os,re,signal,subprocess,time
from pathlib import Path

MARKER=Path('/etc/lab-gpu-recover-native/HOLD')

def digest(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def process(pid,private=False):
    p=Path('/proc')/str(pid);s=(p/'stat').read_text().rsplit(')',1)[1].split()
    r={'pid':int(pid),'state':s[0],'tick':int(s[19]),'ppid':int(s[1]),'uid':p.stat().st_uid,
       'exe':str((p/'exe').resolve()),'cwd':str((p/'cwd').resolve()),
       'argv':(p/'cmdline').read_bytes().decode().rstrip('\0').split('\0')}
    if private:r['env']=dict(x.split('=',1) for x in (p/'environ').read_bytes().decode().rstrip('\0').split('\0') if '=' in x)
    return r

def alive(row):
    try:
        current=process(row['pid']);return current['tick']==row['tick'] and current.get('state') not in ('Z','X')
    except (FileNotFoundError,ProcessLookupError):return False

def send(row,sig):
    try:
        fd=os.pidfd_open(row['pid'])
        try:
            assert process(row['pid'])['tick']==row['tick'],'Native PID was reused'
            signal.pidfd_send_signal(fd,sig)
        finally:os.close(fd)
    except ProcessLookupError:pass

class NativeJobs:
    def __init__(self,config,evidence):self.config=config;self.evidence=Path(evidence);self.rows={}
    def verify(self):
        assert MARKER.parent.is_dir() and MARKER.parent.stat().st_uid==0 and not MARKER.parent.stat().st_mode&0o022
        assert not MARKER.exists(),'Native launchers remain held for review'
        for item in self.config:
            assert item['kind'] in ('brigid','brigid_drafter','prefill') and item['uid']==1000
            for p,h in item['hashes'].items():assert Path(p).is_absolute() and digest(p)==h,'Native launcher or executable changed'
            if item['kind'] in ('brigid','brigid_drafter'):
                assert str(MARKER) in Path(item['launch_module']).read_text(),'Native admission hook missing'
            else:
                assert not Path(item['stop_marker']).exists(),'Prefill keeper is already held'
                assert 'pp-server.stop' in Path(item['keeper_script']).read_text()
    def match(self,pid):
        row=process(pid,private=True);chain=[row]
        for _ in range(12):
            if chain[-1]['ppid']<=1:break
            try:chain.append(process(chain[-1]['ppid']))
            except (FileNotFoundError,ProcessLookupError):break
        matches=[]
        for item in self.config:
            if row['uid']!=item['uid'] or row['exe'] not in item['executables']:continue
            if item['kind']=='brigid':
                # The registered release's ops.process entry owns this binary.
                parents=[p for p in chain[1:] if p['uid']==item['uid'] and p['cwd']==item['release_dir'] and any('ops.process' in a for a in p['argv'])]
                if parents:matches.append((item,row,parents[0]))
            elif item['kind']=='brigid_drafter':
                owners=[p for p in chain if p['uid']==item['uid'] and p['cwd']==item['release_dir'] and p['argv']==item['supervisor_argv']]
                if len(owners)==1:matches.append((item,owners[0],owners[0]))
            else:
                servers=[p for p in chain if p['uid']==item['uid'] and p['cwd']==item['server_cwd'] and len(p['argv'])>1 and p['argv'][1]==item['server_arg']]
                for server in servers:
                    keepers=[p for p in chain if p['pid']==server['ppid'] and p['uid']==item['uid'] and p['cwd']==item['root'] and p['argv']==item['keeper_argv']]
                    if keepers:matches.append((item,server,keepers[0]))
        assert len(matches)==1,'Native GPU job lacks one registered launch path'
        item,target,parent=matches[0]
        for p in (row,target,parent):assert p['uid']==item['uid']
        record={'job':row,'target':process(target['pid'],private=True),'parent':process(parent['pid'],private=True),'kind':item['kind'],'stop_marker':item.get('stop_marker')}
        self.rows[str(pid)]=record;self.save();return True
    def inspect_all(self,pids=None):
        # A lost GPU may omit its still-running job from NVML. Find every owned
        # process through the registered executable and launch ancestry as well.
        allowed={exe for item in self.config for exe in item['executables']}
        if pids is None:pids=[int(p.name) for p in Path('/proc').iterdir() if p.name.isdigit()]
        for pid in pids:
            try:
                if process(pid)['exe'] in allowed:self.match(pid)
            except (OSError,ProcessLookupError,AssertionError):continue
    def save(self):
        p=self.evidence/'native-launches.private.json';p.write_text(json.dumps(self.rows,indent=2)+'\n');p.chmod(0o600)
    def hold(self):
        self.verify();MARKER.write_text('One GPU recovery attempt; native launches require manual survivor review.\n');MARKER.chmod(0o644)
        for item in self.config:
            if item['kind']=='prefill':
                p=Path(item['stop_marker']);assert not p.exists();p.write_text('GPU recovery maintenance; retain until native job review.\n')
    def drain(self):
        targets={r['target']['pid']:r for r in self.rows.values()}
        for r in targets.values():
            if r['kind']=='brigid_drafter':
                target=r['target'];assert alive(target);args=target['argv'][:];assert args[3]=='supervise';args[3]='down'
                def demote():os.initgroups('ubuntu',1000);os.setgid(1000);os.setuid(1000)
                q=subprocess.run(args,cwd=target['cwd'],env=target['env'],preexec_fn=demote,capture_output=True,text=True,timeout=150)
                p=self.evidence/'drafter-down.private.json';p.write_text(json.dumps({'rc':q.returncode,'out':q.stdout,'err':q.stderr}));p.chmod(0o600)
                assert q.returncode==0,'Drafter stop interface failed'
            else:send(r['target'],signal.SIGINT if r['kind']=='prefill' else signal.SIGTERM)
        deadline=time.monotonic()+240
        watched=[r['target'] for r in targets.values()]+[r['parent'] for r in targets.values() if r['kind']=='prefill']
        while any(alive(r) for r in watched):
            assert time.monotonic()<deadline,'Registered native jobs did not stop cleanly';time.sleep(1)
        # Launch hashes must still match after the drain. Markers intentionally remain.
        for item in self.config:
            for p,h in item['hashes'].items():assert digest(p)==h,'Native launch policy changed during drain'

    def pause_dashboard_readers(self,pids):
        if not any(i['kind']=='brigid' for i in self.config):return
        expected=['nvidia-smi','--query-gpu=index,power.draw,power.limit,utilization.gpu,memory.used,memory.total','--format=csv,noheader,nounits','--loop=10']
        checked=[]
        for pid in sorted(set(pids)):
            try:child=process(pid);parent=process(child['ppid'])
            except (FileNotFoundError,ProcessLookupError):continue
            assert child['argv']==expected and child['exe']=='/usr/bin/nvidia-smi' and child['uid']==1000,'Unregistered GPU reader remains'
            a=parent['argv']
            assert parent['uid']==1000 and a[:4]==['python3','-B','-u','-c'] and len(a)==5 and re.fullmatch(r"import sys; exec\(compile\(sys.stdin.buffer.read\(\d+\), 'loom-brigid-dashboard', 'exec'\)\)",a[4]),'GPU reader owner is not the registered dashboard'
            checked.append({'parent':parent,'child':child})
        self.paused_readers=[]
        for row in checked:
            self.paused_readers.append(row);self.save_readers()
            send(row['parent'],signal.SIGSTOP)
            send(row['child'],signal.SIGTERM)
        deadline=time.monotonic()+15
        while any(alive(r['child']) for r in checked):
            assert time.monotonic()<deadline,'Dashboard GPU reader did not exit';time.sleep(0.5)
    def save_readers(self):
        p=self.evidence/'dashboard-readers.private.json';p.write_text(json.dumps(self.paused_readers,indent=2)+'\n');p.chmod(0o600)
    def resume_dashboard_readers(self):
        for row in getattr(self,'paused_readers',[]):
            try:
                if alive(row['parent']):send(row['parent'],signal.SIGCONT)
                row['resumed_at']=time.time()
            except (OSError,AssertionError) as exc:row['resume_error']=type(exc).__name__
        if getattr(self,'paused_readers',[]):self.save_readers()
