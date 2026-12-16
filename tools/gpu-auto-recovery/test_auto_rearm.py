import copy
import unittest
from unittest.mock import Mock, patch

import auto_rearm as ar
import controller as c
import executor
import live_switch as live
import switch_fence as sf
import test_gpu_recovery as fixtures
import test_live_switch as switch_fixtures


class RearmTests(unittest.TestCase):
    device = fixtures.IndividualGPU.device
    plan = fixtures.IndividualGPU.plan
    write = fixtures.IndividualGPU.write
    run_command = fixtures.IndividualGPU.run_command
    endpoint = fixtures.IndividualGPU.endpoint
    select = fixtures.IndividualGPU.select

    def setUp(self):
        fixtures.IndividualGPU.setUp(self)
        self.e['switch_fence']['auto_rearm'] = True
        self.e['journal_queue_drop_baseline'] = 0
        self.path = self.state / 'control.json'
        self.clock = 1000
        self.stamp = [800, 900]
        self.attempt = self.state / 'attempt-1'
        self.attempt.mkdir()
        self.config = self.state / 'host.json'
        self.config.write_text('{}')
        self.e['switch_fence']['config_sha256'] = sf.digest(self.config)
        executor.atomic(self.file, self.e)
        self.final = Mock(return_value='validation')
        self.sample = Mock(side_effect=lambda *a: self.stamp[:])
        for p in (patch.object(ar, 'ROOT', self.root), patch.object(c, 'CONFIG', self.config),
                  patch.object(c, 'WATCH', self.state),
                  patch.object(c, 'maintenance_lock', side_effect=lambda: (self.tmp / 'lock').open('a+')),
                  patch.object(ar.time, 'time', side_effect=lambda: self.clock),
                  patch.object(ar.time, 'monotonic', side_effect=lambda: self.clock),
                  patch.object(ar, 'read', side_effect=self.read),
                  patch.object(c, 'read', side_effect=self.read),
                  patch.object(ar, 'final_check', self.final), patch.object(ar, 'sample', self.sample)):
            p.start()
            self.addCleanup(p.stop)

    def read(self, path):
        if str(path) == '/proc/sys/kernel/random/boot_id':
            return self.e['boot']
        if str(path) == '/sys/class/dmi/id/product_uuid':
            return 'host'
        return executor.read(path)

    def complete(self, failed=(), phase=None, e=None, control=None, **extra):
        e = e or self.e
        control = control or {'budget_id': 'initial'}
        offline = sorted(set(e.get('offline', {})) | set(failed))
        survivors = {u: g for u, g in self.full.items() if u not in offline}
        if offline:
            executor.atomic(self.marker, ar.marker(self.e, self.file, offline))
        phase = phase or ('gpu_isolation_validated' if failed else 'switch_recovered_validated')
        result = dict(passed=True, phase=phase, plan=self.p, survivors=survivors,
                      survivor_admission_opened=True, failed_uuids=sorted(failed),
                      expected_after_recovery=sorted(survivors), managed_after=[], vllm_after=[])
        result.update(extra)
        executor.atomic(self.attempt / 'result.json', result)
        control.update(state=phase, started=self.clock-50, finished=self.clock-5,
                       attempt=str(self.attempt), plan=self.p, armed=False, attempt_used=True,
                       active_uuids=sorted(survivors), isolated_uuids=sorted(failed))
        ar.schedule(control, e, self.file, result)
        executor.atomic(self.path, control)
        return control

    def tick(self, delta=0):
        self.clock += delta
        c.tick()
        return c.load(self.path)

    def stable(self):
        self.tick()
        for _ in range(19):
            self.assertTrue(self.tick(15)['attempt_used'])
        return self.tick(15)

    def test_full_recovery_waits_then_arms_once_and_rejects_old_incident(self):
        self.complete()
        renewed = self.stable()
        self.assertTrue(renewed['armed'], renewed)
        self.assertFalse(renewed['attempt_used'])
        self.assertEqual(renewed['previous_budget_id'], 'initial')
        self.assertTrue(c.load(self.attempt / 'spent-control.json')['attempt_used'])
        self.assertEqual(c.current_enrollment(renewed)['armed_at'], self.clock)
        executor.atomic(self.state / 'latest-incident.json', {'captured_at': self.clock-1})
        self.assertEqual(self.tick(15), renewed)
        self.final.assert_called_once()

    def test_partial_return_retains_survivor_and_can_plan_next_fault(self):
        self.complete(['gpu0'])
        renewed = self.stable()
        self.assertEqual(renewed['isolated_uuids'], ['gpu0'])
        e = c.current_enrollment(renewed)
        self.assertEqual(len(e['gpus']), 7)
        self.assertEqual(e['isolated_connections'][0]['port'], '0000:02:00.0')
        self.assertEqual(len(sf.single_plan(e, 'gpu1', 'missing')['expected_survivors']), 6)
        self.assertEqual(len(sf.branch(e, '0000:10:03.1')['expected_survivors']), 5)
        self.assertEqual(c.load(self.file), self.e)

    def test_native_rearm_retains_hold_and_passes_it_to_next_recovery(self):
        self.e['switch_fence']['native_rearm'] = True
        executor.atomic(self.file, self.e)
        (self.root / self.e['gpus']['gpu0']['bdf']).unlink()
        record = {'hold':[1,2,3,'digest']}
        self.complete(['gpu0'], native_hold=record, native_workloads='held_for_binding_review')
        renewed = self.stable()
        self.assertTrue(renewed['armed'], renewed)
        self.assertEqual(renewed['native_hold'], record)
        self.assertEqual(renewed['native_workloads'], 'held_for_binding_review')
        current = c.current_enrollment(renewed)
        self.assertEqual(len(current['gpus']), 7)
        plan = sf.single_plan(current, 'gpu2', 'missing')
        w = Mock(w=self.attempt, r={})
        with patch.object(c, 'Executor', return_value=w), patch.object(c, 'print'), \
             patch.object(c, 'open', return_value=(self.tmp/'lock').open('a+')), \
             patch.object(c, 'decide', return_value=plan), \
             patch.object(sf, 'execute', side_effect=ValueError('preflight stop')) as execute:
            executor.atomic(self.state/'status.json', self.h)
            executor.atomic(self.state/'latest-incident.json', self.i)
            c.perform_switch(current, plan, self.i)
        execute.assert_called_once()
        self.assertEqual(w.native_hold, record)

    def test_native_rearm_rejects_changed_or_missing_hold_evidence(self):
        self.e['switch_fence']['native_rearm'] = True
        executor.atomic(self.file, self.e)
        with self.assertRaisesRegex(ValueError, 'Missing native'):
            self.complete()
        self.complete(native_hold={'hold':[1,2,3,'digest']}, native_workloads='held_for_binding_review')
        path = self.attempt/'result.json'
        executor.atomic(path, dict(c.load(path), native_hold={'hold':'replacement'}))
        r = self.tick(15)
        self.assertTrue(r['attempt_used'])
        self.assertIn('Changed native', r['rearm_reason'])
        self.sample.assert_not_called()

    def test_dead_switch_retains_both_and_boot_gate(self):
        self.complete(['gpu0', 'gpu1'])
        renewed = self.stable()
        e = c.current_enrollment(renewed)
        self.assertEqual(set(e['gpus']), set(self.survivors))
        self.assertNotIn('gpu0', sf.branch(e, '0000:10:03.1')['expected_survivors'])
        with patch('switch_fence.read', side_effect=['host', 'new-boot']), \
             patch('switch_fence.subprocess.check_output', return_value='inactive'), \
             patch('switch_fence.apply_pair') as apply:
            sf.boot_gate(self.file)
            self.assertEqual([k.kwargs['targets'][0] for k in apply.call_args_list],
                             self.p['quarantine_gpu_bdfs'])

    def test_unhealthy_or_slow_sample_restarts_stability(self):
        self.complete()
        self.tick()
        self.assertEqual(self.tick(60)['rearm_pending']['since'], self.clock)
        self.sample.side_effect = ValueError('worker missing')
        paused = self.tick(15)
        self.assertEqual(paused['rearm_reason'], 'worker missing')
        self.assertNotIn('since', paused['rearm_pending'])
        self.sample.side_effect = lambda *a: self.stamp[:]
        self.assertEqual(self.tick(15)['rearm_pending']['since'], self.clock)
        self.stamp[1] = self.clock
        self.assertEqual(self.tick(15)['rearm_pending']['since'], self.clock)
        self.final.assert_not_called()

    def test_rate_limit_expires_without_operator_action(self):
        self.complete(control=dict(budget_id='second', recovery_times=[500]))
        value = self.stable()
        self.assertEqual(value['rearm_reason'], 'Recovery rate limit')
        self.final.assert_not_called()
        self.clock = 3850
        self.assertTrue(self.stable()['armed'])
        self.final.assert_called_once()

    def test_deployment_without_opt_in_does_not_authorize(self):
        self.e['switch_fence'].pop('auto_rearm')
        before = self.complete()
        self.assertNotIn('rearm_pending', before)
        self.assertEqual(self.tick(600), before)

    def test_incomplete_attempt_or_disarm_never_rearms(self):
        for state in ('operator_disarmed', 'switch_recovery_held', 'switch_restore_review_required',
                      'attempt_started', 'switch_fence_refused', 'prepared'):
            control = self.complete()
            control['state'] = state
            executor.atomic(self.path, control)
            self.assertEqual(self.tick(600), control)
        self.sample.assert_not_called()

    def test_reboot_and_maintenance_lock_prevent_rearm(self):
        control = self.complete()
        with patch.object(ar, 'read', return_value='new-boot'):
            self.assertEqual(self.tick(600), control)
        with patch.object(c.fcntl, 'flock', side_effect=BlockingIOError):
            self.assertEqual(self.tick(600), control)
        self.sample.assert_not_called()

    def test_holds_and_changed_registration_block_rearm(self):
        self.complete()
        for guard in ('HOLD', 'QUARANTINE', 'pending-boot-isolation.json', 'switch-fence.json'):
            (self.state / guard).touch()
            self.assertTrue(self.tick(15)['attempt_used'])
            (self.state / guard).unlink()
        self.config.write_text('changed')
        self.assertIn('settings changed', self.tick(15)['rearm_reason'])
        self.sample.assert_not_called()

    def test_missing_or_tampered_marker_is_not_forgotten(self):
        self.complete(['gpu0'])
        self.marker.unlink()
        self.assertTrue(self.tick()['attempt_used'])
        executor.atomic(self.marker, ar.marker(self.e, self.file, ['gpu1']))
        self.assertIn('changed cumulative fence', self.tick()['rearm_reason'])
        self.sample.assert_not_called()


    def test_multiple_losses_persist_and_cannot_shrink_prior_fence(self):
        self.endpoint('0')
        self.w.gpu.return_value = {u: g for u, g in self.full.items() if u != 'gpu0'}
        live.recover_hardware(self.w, self.file)
        self.assertEqual(c.load(self.marker)['targets'], ['0000:03:00.0'])
        new = ar.project(self.e, ['gpu0'], 350)
        sf.check_prior(new, self.file)
        second = Mock(e=new, r={}, plan=sf.branch(new, '0000:10:03.1'))
        target = new['gpus']['gpu2']['bdf']
        sf.persist_pair(second, self.file, drained=True, targets=[target])
        self.assertEqual(c.load(self.marker)['targets'], ['0000:03:00.0', target])
        sf.persist_pair(second, self.file, drained=True, targets=second.plan['quarantine_gpu_bdfs'])
        self.assertEqual(c.load(self.marker)['targets'],
                         ['0000:03:00.0', *second.plan['quarantine_gpu_bdfs']])
        with self.assertRaises(ValueError):
            sf.persist_pair(second, self.file, drained=True, targets=[target])
        with self.assertRaises(ValueError):
            sf.persist_pair(second, self.file, drained=True, targets=[new['gpus']['gpu4']['bdf']])
        next_view = ar.project(self.e, ['gpu0', 'gpu2', 'gpu3'], 600)
        sf.check_prior(next_view, self.file)
        (self.root / target / 'driver_override').write_text('')
        with self.assertRaisesRegex(ValueError, 'lost its fence'):
            sf.check_prior(next_view, self.file)

    def test_repeated_known_absence_is_not_new_fault_evidence(self):
        e = ar.project(self.e, ['gpu2', 'gpu3'], 140)
        inc = copy.deepcopy(self.i)
        for u in ('gpu2', 'gpu3'):
            g = inc['gpu_after']['gpus'].pop(u)
            inc['trigger'].append(dict(kind='gpu_missing_from_nvml', uuid=u, bdf=g['bdf'],
                                       boot='abcd', time=196))
        self.assertEqual(c.decide(e, inc, self.h, 205)['action'], 'recover_switch')
        inc['trigger'][-1]['bdf'] = '0000:09:00.0'
        self.assertEqual(c.decide(e, inc, self.h, 205)['action'], 'ignore')

    def test_last_pair_can_handle_one_loss_but_not_reset_both(self):
        e = ar.project(self.e, sorted(self.survivors), 200)
        self.assertEqual(sf.single_plan(e, 'gpu0', 'missing')['expected_survivors'], ['gpu1'])
        with self.assertRaisesRegex(ValueError, 'no survivors'):
            sf.branch(e, '0000:00:03.1')

    def test_unrelated_boot_fence_and_changed_baseline_are_refused(self):
        self.complete(['gpu0'])
        renewed = self.stable()
        record = c.load(self.marker)
        record['targets'].append('0000:ff:00.0')
        with self.assertRaisesRegex(ValueError, 'Invalid saved'):
            ar.boot_gate(self.e, self.file, record)
        executor.atomic(self.file, dict(self.e, armed_at=88))
        with self.assertRaisesRegex(ValueError, 'Original enrollment changed'):
            c.current_enrollment(renewed)

    def test_disarm_during_final_validation_wins(self):
        self.complete()
        def disarm(*args):
            executor.atomic(self.path, dict(state='operator_disarmed', armed=False, attempt_used=True))
        self.final.side_effect = disarm
        self.assertEqual(self.stable()['state'], 'operator_disarmed')

    def test_failed_cuda_validation_keeps_spent_budget(self):
        self.complete()
        self.final.side_effect = ValueError('CUDA check failed')
        r = self.stable()
        self.assertFalse(r['armed'])
        self.assertTrue(r['attempt_used'])
        self.assertEqual(r['budget_id'], 'initial')
        self.assertNotIn('since', r['rearm_pending'])

    def test_incident_during_final_check_prevents_rearm(self):
        self.complete()
        self.final.side_effect = lambda *args: self.stamp.append(123)
        self.assertTrue(self.stable()['attempt_used'])

    def test_rearm_requires_intact_success_record(self):
        self.complete()
        path = self.attempt / 'result.json'
        result = c.load(path)
        for field, value in [('passed', False), ('survivor_admission_opened', False),
                             ('phase', 'switch_restore_review_required'), ('survivors', {})]:
            executor.atomic(path, dict(result, **{field:value}))
            self.assertTrue(self.tick(15)['attempt_used'])
        self.sample.assert_not_called()

    def test_recorder_errors_and_stale_samples_block(self):
        h = dict(state='recording', boot=self.e['boot'], journal_queue_drops=0,
                 last_gpu_query_rc=0, visible_gpus=8, updated_at=998, last_sample_at=990,
                 started_at=700)
        executor.atomic(self.state / 'latest-incident.json', dict(captured_at=840))
        for k, v in [('state','starting'), ('boot','old'), ('journal_queue_drops',1),
                     ('last_gpu_query_rc',1), ('visible_gpus',7), ('updated_at',875),
                     ('last_sample_at',850), ('updated_at',1001)]:
            executor.atomic(self.state / 'status.json',dict(h, **{k:v}))
            with self.assertRaisesRegex(ValueError, 'Recorder stale'):
                ar.telemetry(c, self.e)
        executor.atomic(self.state / 'status.json', h)
        self.assertEqual(ar.telemetry(c, self.e), [700,840])


    def test_stopped_jobs_for_retired_devices_must_be_inert(self):
        job = switch_fixtures.LiveTests.job(self, 2)
        with self.assertRaises(ValueError):
            live.managed_devices([job], ['GPU-1'], ['GPU-2'])
        job['State']['Running'] = False
        self.assertEqual(live.managed_devices([job], ['GPU-1'], ['GPU-2']), set())
        job['HostConfig']['RestartPolicy']['Name'] = 'always'
        with self.assertRaises(ValueError):
            live.managed_devices([job], ['GPU-1'], ['GPU-2'])

    def test_controller_success_to_second_incident(self):
        self.clock = 205
        self.stamp = [100, 200]
        executor.atomic(self.path, dict(armed=True, state='armed', attempt_used=False, budget_id='start'))
        executor.atomic(self.state / 'status.json', self.h)
        executor.atomic(self.state / 'latest-incident.json', dict(captured_at=200))
        w = self.w
        w.w = self.attempt
        w.r['plan'] = self.p
        w.save.side_effect = lambda: executor.atomic(w.w / 'result.json', w.r)
        w.phase.side_effect = lambda phase: w.r.update(phase=phase)
        def execute(worker, recheck, consume, enrollment):
            recheck()
            consume(worker)
            self.assertTrue(c.load(self.path)['attempt_used'])
            offline = ['gpu0', 'gpu1']
            executor.atomic(self.marker, ar.marker(self.e, enrollment, offline))
            worker.r.update(passed=True, phase='gpu_isolation_validated', drain_started=True,
                            survivor_admission_opened=True, survivors=self.survivors, live_recovered=False,
                            expected_after_recovery=sorted(self.survivors), failed_uuids=offline,
                            managed_after=[], vllm_after=[])
        with patch.object(c, 'Executor', return_value=w), patch.object(c, 'print'), \
             patch.object(c, 'open', return_value=(self.tmp / 'lock').open('a+')), \
             patch.object(sf, 'execute', side_effect=execute):
            c.perform_switch(self.e, self.p, self.i)
        self.assertTrue(ar.pending(c.load(self.path)))
        renewed = self.stable()
        self.assertTrue(renewed['armed'], renewed)
        inc = copy.deepcopy(self.i)
        inc['captured_at'] = self.clock + 1
        inc['trigger'] = []
        for u in ['gpu2', 'gpu3']:
            row = inc['gpu_after']['gpus'].pop(u)
            inc['trigger'].append(dict(kind='gpu_missing_from_nvml', uuid=u, bdf=row['bdf'],
                                       boot='abcd', time=self.clock+1))
        file = self.state / 'incidents' / 'next.json'
        executor.atomic(file, inc)
        executor.atomic(self.state / 'latest-incident.json', dict(captured_at=self.clock+1, path=str(file)))
        executor.atomic(self.state / 'status.json', dict(self.h, updated_at=self.clock+1))
        with patch.object(c, 'perform_switch') as perform:
            self.tick(15)
            perform.assert_called_once()
            e, plan, _ = perform.call_args.args
            self.assertEqual(set(e['gpus']), set(self.survivors))
            self.assertEqual(plan['quarantine_gpu_uuids'], ['gpu2', 'gpu3'])
            self.assertEqual(len(plan['expected_survivors']), 4)


if __name__ == '__main__':
    unittest.main()
