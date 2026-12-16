"""Explicit host enrollment and durable single-attempt guards."""
import re

def validate_config(config,host_uuid):
    assert config['version']==1
    assert re.fullmatch(r'[0-9a-f-]{36}',host_uuid) and config['host_uuid']==host_uuid
    assert config.get('allow_managed_gpu_pause') is True
    uuids=config['expected_gpu_uuids']
    assert isinstance(uuids,list) and len(uuids)>=2 and len(uuids)==len(set(uuids))
    assert all(re.fullmatch(r'GPU-[0-9a-f-]{36}',u) for u in uuids)
    assert config['peer_check'].startswith('/') and re.fullmatch('[0-9a-f]{64}',config['peer_sha256'])
    return set(uuids)

def active_config(config, boot):
    """A manually validated sibling can join for just this boot.

    Keep the durable two-device boot fence as the default. The added UUID
    must already belong to that pair and its partner must be isolated.
    """
    spec = config.get('switch_fence') or {}
    extra = spec.get('runtime_sibling')
    if not extra or extra['boot'] != boot:
        return config
    pair = spec['retained']
    devices = {item['uuid'] for item in pair.values()}
    isolation = extra['isolation']
    assert spec.get('live_first') is True and not config.get('isolated_connections')
    assert len(pair) == len(devices) == 2 and len({g['root'] for g in pair.values()}) == 1
    assert devices == {extra['gpu_uuid'], isolation['gpu_uuid']}
    assert not devices.intersection(config['expected_gpu_uuids'])
    offline = next(item for item in pair.values() if item['uuid'] == isolation['gpu_uuid'])
    assert isolation['path'] == offline['path'].rsplit('/', 1)[0]
    assert isolation['port'] == isolation['path'].rsplit('/', 1)[1]
    return dict(config, switch_fence=dict(spec, retained={}),
                expected_gpu_uuids=config['expected_gpu_uuids'] + [extra['gpu_uuid']],
                isolated_connections=[isolation])

def prepare_allowed(control,new_attempt=False):
    if control is None:return
    assert not control.get('armed'),'Disarm before preparing enrollment'
    assert control.get('state')!='attempt_started','An unfinished attempt requires investigation'
    assert not control.get('attempt_used') or new_attempt,'One attempt already used; explicit --new-attempt required'

def metadata_complete(ids,running,containers):
    found={c['Id'] for c in containers}
    assert found<=set(ids) and len(found)==len(containers)
    assert set(running)<=found,'Running container metadata is missing'
    assert {c['Id'] for c in containers if c['State']['Running']}==set(running),'Container state changed during snapshot'
    return sorted(set(ids)-found)
