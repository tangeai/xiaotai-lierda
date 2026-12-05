"""Offline adapter-runner integration tests. No board, serial port, or network."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import run_full_test as runner

ADDR = 'test-target-not-a-real-port'
FW = 'd' * 64
ADAPTER = """import argparse, hashlib, json, time
from pathlib import Path
p = argparse.ArgumentParser(allow_abbrev=False)
p.add_argument('--plan', type=Path, required=True)
p.add_argument('--output', type=Path, required=True)
p.add_argument('--case', required=True)
p.add_argument('--target-identity', required=True)
p.add_argument('--mode', default='normal')
a = p.parse_args()
if a.mode == 'nonzero':
    raise SystemExit(7)
if a.mode == 'slow':
    time.sleep(5)
plan = a.plan.read_bytes()
result = dict(schema_version=1, case_id=a.case,
              plan_sha256=hashlib.sha256(plan).hexdigest(),
              firmware_sha256=json.loads(plan)['firmware_sha256'],
              target_identity=a.target_identity,
              attempts=[])
if a.mode == 'wrong_identity':
    result['target_identity'] += 'different'
if a.mode == 'stop':
    result.update(stop_run=True, reason='fixture must be checked after reset')
evidence = a.output.parent / 'record.log'
evidence.write_text('first-submit', encoding='utf-8')
ref = '../untrusted.txt' if a.mode == 'escape' else evidence.name
result['attempts'].append(dict(id='trial', outcome='pass', sources=[dict(path=ref)],
    measurements_ms={'intent_to_first_submit':dict(ms=1500,clock='device_monotonic')}
    if a.case == 'ai_open_warm' else {}))
a.output.write_text(json.dumps(result), encoding='utf-8')
"""


def digest(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()


class RunFullTestTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.profile = self.root / 'profile.json'
        self.plan = self.root / 'selected-plan.json'
        self.config_path = self.root / 'adapters.json'
        self.out = self.root / 'test-output'
        self.adapter = self.root / 'test_adapter.py'
        self.adapter.write_text(ADAPTER, encoding='utf-8')
        self.profile.write_text(json.dumps({'schema_version': 1, 'board_id': 'test',
           'product': {'environment': 'local-lab', 'confirmed_features': ['ai_chat'], 'test_automation': {
               'firmware_sha256': FW, 'rounds': {'ai_open_warm': 1},
               'automatic_cases': {'ai_open_warm': 'stub', 'rtc_lifecycle': 'stub'}}}}), encoding='utf-8')
        planned = self.invoke('full_test.py', 'plan', '--profile', self.profile, '--output', self.plan)
        self.assertEqual(planned.returncode, 0, planned.stderr)
        self.config = {'schema_version': 1, 'plan_sha256': digest(self.plan), 'firmware_sha256': FW,
                       'board_id': 'test', 'environment': 'local-lab', 'target_identity': ADDR,
                       'adapters': {'stub': {'script': str(self.adapter), 'sha256': digest(self.adapter),
                                             'timeout_s': 10, 'args': []}}}

    def invoke(self, script, *args):
        return subprocess.run([sys.executable, '-B', str(SCRIPTS / script), *map(str, args)],
                              capture_output=True, text=True, timeout=30)

    def run_adapter(self, *args, mode=None):
        if mode is not None:
            self.config['adapters']['stub']['args'] = ['--mode', mode]
        self.config_path.write_text(json.dumps(self.config), encoding='utf-8')
        return self.invoke('run_full_test.py', '--plan', self.plan, '--config', self.config_path,
                           '--output', self.out, *args)

    def saved(self, filename):
        return json.loads((self.out / filename).read_text(encoding='utf-8'))

    def test_dry_run_checks_plan_without_execution_or_artifacts(self):
        result = self.run_adapter(mode='nonzero')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(json.loads(result.stdout)['cases']), 2)
        self.assertFalse(self.out.exists())

    def test_executes_two_cases_and_commits_evidence_for_main_report(self):
        result = self.run_adapter('--execute')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.saved('run.json')['state'], 'completed')
        evidence = self.saved('evidence.json')
        expected = self.out / 'ai_open_warm' / 'record.log'
        case = evidence['cases']['ai_open_warm']
        source = case['attempts'][0]['sources'][0]
        self.assertEqual(self.out / source['path'], expected)
        self.assertEqual(source['sha256'], digest(expected))
        report_path = self.out / 'report.json'
        report = self.invoke('full_test.py', 'report', '--plan', self.out / 'plan.json',
                             '--evidence', self.out / 'evidence.json', '--output', report_path)
        self.assertEqual(report.returncode, 2, report.stderr)  # other cases intentionally not supplied
        summary = self.saved('report.json')['cases']
        self.assertEqual(summary['ai_open_warm']['status'], 'PASS')
        self.assertEqual(summary['rtc_lifecycle']['status'], 'PASS')

    def test_rejects_modified_adapter_or_wrong_plan_before_launch(self):
        self.adapter.write_text('raise AssertionError', encoding='utf-8')
        result = self.run_adapter('--execute')
        self.assertIn('adapter hash mismatch', result.stderr)
        self.assertFalse(self.out.exists())
        self.config['plan_sha256'] = '0' * 64
        result = self.run_adapter('--execute')
        self.assertIn('exact plan_sha256', result.stderr)
        self.assertFalse(self.out.exists())

    def test_bad_identity_or_evidence_escape_stops_batch(self):
        for mode, expected in [('wrong_identity', 'identity'), ('escape', 'within its case directory'),
                               ('nonzero', 'exited 7')]:
            with self.subTest(mode=mode):
                self.out = self.root / mode
                result = self.run_adapter('--execute', mode=mode)
                self.assertEqual(result.returncode, 2, result.stderr)
                run = self.saved('run.json')
                self.assertEqual(run['state'], 'stopped', result.stderr)
                self.assertIn(expected, run['cases']['rtc_lifecycle']['reason'])
                self.assertEqual(run['cases']['ai_open_warm']['state'], 'pending')
                self.assertFalse((self.out / 'ai_open_warm').exists())
                self.assertEqual(self.saved('evidence.json')['cases'], {})

    def test_atomic_stop_snapshot_survives_transient_windows_reader(self):
        self.config['adapters']['stub']['args'] = ['--mode', 'wrong_identity']
        blob = self.plan.read_bytes()
        plan = json.loads(blob)
        plan_hash = digest(self.plan)
        schedule, target = runner.load_schedule(plan, self.config, plan_hash)
        original = Path.replace
        seen = []

        def replace(source, destination):
            if destination.name == 'run.json':
                snapshot = json.loads(source.read_text(encoding='utf-8'))
                seen.append((snapshot['state'], snapshot['cases']['rtc_lifecycle']['state']))
                if snapshot['state'] == 'stopped' and seen.count(seen[-1]) == 1:
                    self.assertEqual(self.saved('run.json')['state'], 'running')
                    error = PermissionError('simulated transient open reader')
                    error.winerror = 5
                    raise error
            return original(source, destination)

        with patch.object(Path, 'replace', replace):
            self.assertEqual(runner.execute(plan, schedule, target, blob, plan_hash, self.out, 30), 2)
        self.assertNotIn(('running', 'error'), seen)
        self.assertEqual(seen.count(('stopped', 'error')), 2)
        self.assertEqual(self.saved('run.json')['state'], 'stopped')
        self.assertFalse((self.out / 'ai_open_warm').exists())

    def test_persistent_replace_failure_leaves_prior_valid_json(self):
        destination = self.root / 'run.json'
        runner.write_json(destination, {'state': 'running'})
        error = PermissionError('simulated persistent open reader')
        error.winerror = 32
        with patch.object(Path, 'replace', side_effect=error) as replace, patch.object(runner.time, 'sleep'):
            with self.assertRaises(PermissionError):
                runner.write_json(destination, {'state': 'stopped'})
        self.assertEqual(replace.call_count, 6)
        self.assertEqual(json.loads(destination.read_text(encoding='utf-8')), {'state': 'running'})
        self.assertEqual(json.loads(destination.with_suffix('.tmp').read_text(encoding='utf-8')), {'state': 'stopped'})

    def test_explicit_stop_preserves_partial_evidence(self):
        result = self.run_adapter('--execute', '--case', 'ai_open_warm', '--case', 'rtc_lifecycle', mode='stop')
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(self.saved('run.json')['cases']['rtc_lifecycle']['state'], 'pending')
        self.assertIn('ai_open_warm', self.saved('evidence.json')['cases'])

    def test_deadline_stops_adapter_without_creating_false_evidence(self):
        result = self.run_adapter('--execute', '--deadline-s', '1', mode='slow')
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn('timeout', self.saved('run.json')['cases']['rtc_lifecycle']['reason'])
        self.assertEqual(self.saved('evidence.json')['cases'], {})


if __name__ == '__main__':
    unittest.main()
