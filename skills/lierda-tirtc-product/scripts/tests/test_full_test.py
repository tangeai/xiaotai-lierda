"""Offline regression tests for board scope, verified evidence, and timing gates."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location('full_test', Path(__file__).resolve().parents[1] / 'full_test.py')
full_test = importlib.util.module_from_spec(spec)
spec.loader.exec_module(full_test)


class FullTestTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.log = self.directory / '板卡.log'
        self.log.write_text('start\nfirst\nreleased', encoding='utf-8')
        self.profile = {'schema_version': 1, 'board_id': 'test-board', 'product': {
            'confirmed_features': ['AI', '设备互呼', '多人房间'], 'unsupported_features': ['video'],
            'test_automation': {'available_fixtures': ['peer_device'], 'automatic_cases': {'ai_open_warm': 'verified-ai-adapter'},
                                'rounds': {'ai_open_warm': 2, 'device_call_a_to_b': 1}}}}
        self.digest = 'test-plan'

    def attempt(self, aid, outcome='pass', sources=None, **measurements):
        return {'id': aid, 'outcome': outcome, 'sources': sources if sources is not None else [
            {'path': self.log.name, 'first_line': 1, 'last_line': 3}], 'measurements_ms': measurements}

    def report(self, cases):
        return full_test.summarize(full_test.build_plan(self.profile), {'plan_sha256': self.digest, 'cases': cases},
                                   self.digest, self.directory)

    def test_plan_uses_capability_and_actual_fixtures(self):
        cases = full_test.build_plan(self.profile)['cases']
        self.assertEqual(cases['ai_open_warm']['mode'], 'automatic')
        self.assertEqual(cases['ai_open_warm']['rounds'], 2)
        self.assertEqual(cases['room_enter_current']['mode'], 'blocked')
        self.assertIn('room_assignment', cases['room_enter_current']['reason'])
        self.assertEqual(cases['wx_outgoing']['mode'], 'blocked')
        self.assertEqual(cases['video']['mode'], 'not_applicable')
        self.assertEqual(cases['device_call_b_to_a']['mode'], 'manual_or_harness')

    def test_video_calls_need_distinct_peer_evidence_and_room_allows_menu(self):
        product = self.profile['product']
        product['confirmed_features'].extend(['微信视频', '设备视频互呼'])
        product['test_automation']['available_fixtures'].extend(['wx_peer', 'room_assignment'])
        product['test_automation']['rounds']['room_enter_current'] = 1
        plan = full_test.build_plan(self.profile)
        self.assertEqual(plan['cases']['video']['mode'], 'not_applicable')
        for case_id in ('wx_video_incoming', 'wx_video_outgoing', 'device_video_a_to_b', 'device_video_b_to_a'):
            self.assertEqual(plan['cases'][case_id]['mode'], 'manual_or_harness')
        report = self.report({
            'wx_video_incoming': {'attempts': [self.attempt('1')]},
            'room_enter_current': {'attempts': [self.attempt('1', recognition_to_joined={
                'ms': 70, 'clock': 'device_monotonic'})]},
        })
        self.assertEqual(report['cases']['wx_video_incoming']['status'], 'NOT_TESTED')
        self.assertEqual(set(report['cases']['wx_video_incoming']['missing_metrics']),
                         set(full_test.VIDEO_CALL_METRICS))
        self.assertEqual(report['cases']['room_enter_current']['status'], 'PASS')

    def test_requested_but_missing_function_prevents_a_full_pass(self):
        self.profile['product']['requested_features'] = ['设备视频互呼']
        plan = full_test.build_plan(self.profile)
        plan['cases'] = {}
        report = full_test.summarize(plan, {'plan_sha256': self.digest, 'cases': {}}, self.digest, self.directory)
        self.assertEqual(report['missing_requested_features'], ['device_call_video'])
        self.assertEqual(report['verdict'], 'INCOMPLETE')

    def test_new_interfaces_are_not_silently_dropped(self):
        product = self.profile['product']
        product['confirmed_features'].append('vendor_service_request')
        self.assertEqual(full_test.build_plan(self.profile)['unplanned_confirmed_features'], ['vendor_service_request'])
        product['test_automation']['extra_cases'] = {'service_request': {
            'feature': 'vendor_service_request', 'check': 'Send, await correlated result, then release fixture.'}}
        plan = full_test.build_plan(self.profile)
        self.assertEqual(plan['unplanned_confirmed_features'], [])
        self.assertIn('service_request', plan['cases'])

    def test_reports_samples_and_unconfigured_threshold_as_observed(self):
        def measured(aid, ms):
            return self.attempt(aid, intent_to_first_submit={'ms': ms, 'clock': 'device_monotonic'})
        row = self.report({'ai_open_warm': {'attempts': [measured('1', 1600), measured('2', 2400)]}})['cases']['ai_open_warm']
        self.assertEqual(row['status'], 'PASS')
        self.assertEqual(row['timing_verdict'], 'OBSERVED')
        self.assertEqual(row['latency_ms']['intent_to_first_submit']['device_monotonic'], {
            'count': 2, 'min': 1600, 'mean': 2000, 'p50': 1600, 'p95': 2400, 'max': 2400})
        self.assertEqual(row['attempts'][0]['sources'][0]['sha256'], full_test.sha256(self.log))

    def test_failure_and_unverifiable_attempts_stay_in_denominator(self):
        row = self.report({'ai_open_warm': {'attempts': [self.attempt('1', outcome='fail'),
            self.attempt('2', sources=[{'path': self.log.name, 'first_line': 4}]),
            self.attempt('3', sources=[{'path': self.log.name, 'sha256': 'unexpected'}])]}})['cases']['ai_open_warm']
        self.assertEqual(row['status'], 'FAIL')
        self.assertEqual(row['attempt_count'], 3)
        self.assertEqual(row['attempt_counts'], {'pass': 0, 'fail': 1, 'inconclusive': 2})

    def test_device_cross_clock_needs_alignment_or_common_source(self):
        config = self.profile['product']['test_automation']
        config['latency_limits_ms'] = {'device_call_a_to_b': {'dial_to_peer_ring': {'p95_max': 200}}}
        measured = {metric: {'ms': 100, 'clock': clocks[0]} for metric, clocks in full_test.DEV_METRICS.items()}
        measured['dial_to_peer_ring']['clock'] = 'device_monotonic'
        measured['answer_to_first_submit_peer']['clock'] = 'aligned_clocks'
        row = self.report({'device_call_a_to_b': {'attempts': [self.attempt('1', **measured)]}})['cases']['device_call_a_to_b']
        self.assertEqual(row['status'], 'NOT_TESTED')
        self.assertEqual(set(row['missing_metrics']), {'dial_to_peer_ring', 'answer_to_first_submit_peer'})
        measured['answer_to_first_submit_peer']['alignment_error_ms'] = 5
        measured['dial_to_peer_ring'] = {'ms': 195, 'clock': 'aligned_clocks', 'alignment_error_ms': 10}
        row = self.report({'device_call_a_to_b': {'attempts': [self.attempt('1', **measured)]}})['cases']['device_call_a_to_b']
        self.assertEqual(row['status'], 'FAIL')
        self.assertEqual(row['threshold_failures'], ['dial_to_peer_ring.p95_max'])
        self.assertEqual(row['latency_ms']['dial_to_peer_ring']['aligned_clocks']['upper_bound_ms']['p95'], 205)

    def test_clock_groups_are_not_pooled_to_satisfy_sample_count(self):
        row = self.report({'ai_open_warm': {'attempts': [self.attempt('1', intent_to_first_submit={'ms': 1600, 'clock': 'device_monotonic'}),
            self.attempt('2', intent_to_first_submit={'ms': 1610, 'clock': 'shared_fixture'})]}})['cases']['ai_open_warm']
        self.assertEqual(row['status'], 'NOT_TESTED')
        self.assertEqual(row['missing_metrics'], ['intent_to_first_submit'])

    def test_cli_verifies_experiment_identity_and_protects_existing_files(self):
        profile_path, plan_path, evidence_path, out = [self.directory / name for name in ('profile.json', 'plan.json', 'observed.json', 'result.json')]
        profile_path.write_text(json.dumps(self.profile), encoding='utf-8')
        self.assertEqual(full_test.main(['plan', '--profile', str(profile_path), '--output', str(plan_path)]), 0)
        evidence_path.write_text(json.dumps({'schema_version': 1, 'plan_sha256': 'wrong', 'cases': {}}), encoding='utf-8')
        argv = ['report', '--plan', str(plan_path), '--evidence', str(evidence_path), '--output', str(out)]
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(full_test.main(argv), 2)
        self.assertFalse(out.exists())
        evidence_path.write_text(json.dumps({'schema_version': 1, 'plan_sha256': full_test.sha256(plan_path), 'cases': {}}), encoding='utf-8')
        self.assertEqual(full_test.main(argv), 2)
        self.assertEqual(json.loads(out.read_text(encoding='utf-8'))['verdict'], 'INCOMPLETE')
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(full_test.main(['plan', '--profile', str(profile_path), '--output', str(out)]), 2)
        self.assertEqual(json.loads(out.read_text(encoding='utf-8'))['kind'], 'report')


if __name__ == '__main__':
    unittest.main()
