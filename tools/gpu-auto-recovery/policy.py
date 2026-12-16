"""Plan one source-specific GPU connection quarantine; never guess a part."""
import re

BDF=re.compile(r'\b[0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7]\b')
SOURCE=re.compile(r'ERR_FATAL received from ([0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7])')
def boot_id(value):return str(value).replace('-','').lower()

def decide(enrollment, incident, heartbeat, now, attempt_used=False, maintenance=False):
    def result(action,reason,**extra):return {'action':action,'reason':reason,**extra}
    if maintenance:return result('wait','Another maintenance owner has control')
    if attempt_used:return result('wait','The single automatic attempt has already been used; explicit rearm required')
    if enrollment.get('host_uuid')!=incident.get('identity',{}).get('host_uuid'):
        return result('hold','Incident identity does not match enrollment')
    boot=boot_id(enrollment.get('boot'))
    if boot_id(heartbeat.get('boot'))!=boot or boot_id(incident.get('identity',{}).get('boot'))!=boot:
        return result('hold','Boot changed; topology and quarantine must be revalidated')
    if not 0<=now-heartbeat.get('updated_at',0)<=120 or heartbeat.get('journal_queue_drops',0)!=enrollment.get('journal_queue_drop_baseline',0):
        return result('hold','Telemetry is stale or has lost journal events')
    stamp=incident.get('captured_at',0)
    if stamp<enrollment.get('armed_at',0):return result('ignore','Incident predates arming')
    if not 0<=now-stamp<=180:return result('ignore','Incident is outside the fresh recovery window')
    if enrollment.get('switch_fence'):
        from switch_fence import select
        return select(enrollment, incident, now)
    events=incident.get('trigger',[])+incident.get('recent_events',[])
    events=[e for e in events if not e.get('boot') or boot_id(e['boot'])==boot]
    # Restrict historical context to this incident; an old source must not
    # identify a different new failure merely because it remains in a ring.
    def event_time(e):
        if e.get('realtime_us'):return int(e['realtime_us'])/1e6
        return e.get('time',stamp)
    events=[e for e in events if stamp-15<=event_time(e)<=stamp+5]
    sources={m.group(1).lower() for e in events for m in SOURCE.finditer(e.get('message',''))}
    severe=any('DPC: containment' in e.get('message','') or re.search(r'Xid.*:\s*79\b',e.get('message','')) for e in events)
    if not severe:return result('ignore','No fresh GPU loss or containment event; corrected errors and narrow links do not trigger recovery')
    gpu_paths=set(enrollment.get('ports',{}))|{p[k] for p in enrollment.get('ports',{}).values() for k in ('root_port','upstream','management')}
    xid79=any(re.search(r'Xid.*:\s*79\b',e.get('message','')) for e in events)
    if sources and not sources&gpu_paths and not xid79:
        return result('ignore','Containment concerns a separate non-GPU PCIe path')
    if len(sources)!=1:return result('hold','No single explicit fatal source; do not select a GPU by collateral Xid reports')
    source=next(iter(sources));port=enrollment.get('ports',{}).get(source)
    if not port:return result('hold','Fatal source is not an enrolled GPU-facing port')
    if not port.get('eligible') or port.get('baseline_link_width',0)<=0:
        return result('hold','Branch was not validated for automatic recovery; pre-existing missing ports are excluded')
    uuid=port['gpu_uuid'];gpus=enrollment['gpus']
    if uuid not in gpus or gpus[uuid]['port']!=source:return result('hold','GPU-to-port mapping is inconsistent')
    branch=port['root_port']
    peers=[u for u,g in gpus.items() if g['root_port']==branch and u!=uuid]
    if len(peers)!=1:return result('hold','Expected one independently identified surviving GPU on this branch')
    return result('isolate_recover','Quarantine the explicitly reported GPU-facing connection, then validate survivors',
                  source_port=source,quarantine_gpu_uuid=uuid,quarantine_gpu_bdf=gpus[uuid]['bdf'],
                  root_port=branch,upstream=port['upstream'],management=port['management'],
                  surviving_neighbour=peers[0],expected_survivors=sorted(set(gpus)-{uuid}),
                  attempt_limit=1,allow_automatic_reboot=False,allow_empty_link_rescan=False)

def workload_subset(containers, survivor_uuids, failed_uuid):
    """Only restart jobs with an explicit, unambiguous UUID binding."""
    restart=[];quarantine=[];unknown=[]
    for c in containers:
        if not c.get('running'):continue
        devices=c.get('gpu_uuids')
        if devices is None:unknown.append(c['id'])
        elif failed_uuid in devices:quarantine.append(c['id'])
        elif set(devices)<=set(survivor_uuids):restart.append(c['id'])
        else:unknown.append(c['id'])
    return {'restart':restart,'quarantine':quarantine,'unresolved':unknown}
