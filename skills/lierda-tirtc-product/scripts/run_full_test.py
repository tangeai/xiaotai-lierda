"""Run explicitly registered local test adapters against a pinned full-test plan."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import sys
import time

from full_test import mapping, read_json, sha256, summarize

SHA256 = re.compile(r'[0-9a-f]{64}', re.ASCII)
CASE_ID = re.compile(r'[A-Za-z0-9_]{1,64}', re.ASCII)
WINDOWS_RESERVED = {'CON', 'PRN', 'AUX', 'NUL', *(f'COM{i}' for i in range(10)), *(f'LPT{i}' for i in range(10))}
RESERVED = {'--plan', '--case', '--output', '--target-identity', '--'}


def allowed_arg(arg):
    if not isinstance(arg, str) or '\0' in arg:
        return False
    key = arg.split('=', 1)[0]
    return not key.startswith('--') or not any(flag.startswith(key) for flag in RESERVED)


def load_schedule(plan, config, plan_digest, selected=()):
    if (plan.get('schema_version'), plan.get('kind'), config.get('schema_version')) != (1, 'plan', 1):
        raise ValueError('expected a v1 full-test plan and v1 local adapter config')
    if config.get('plan_sha256') != plan_digest:
        raise ValueError('local adapter config must pin the exact plan_sha256')
    for field in ('board_id', 'environment', 'firmware_sha256'):
        expected = plan.get(field)
        if not isinstance(expected, str) or not expected.strip() or config.get(field) != expected:
            raise ValueError(f'{field} must be resolved and equal in plan and local config')
    if not SHA256.fullmatch(plan['firmware_sha256']):
        raise ValueError('invalid plan firmware_sha256')
    target = config.get('target_identity')
    if not isinstance(target, str) or not target.strip() or len(target) > 256 or any(ord(c) < 32 for c in target):
        raise ValueError('target_identity must identify this local test target without secrets')
    cases = mapping(plan['cases'], 'plan cases')
    registrations = mapping(config.get('adapters'), 'local adapters')
    selected = list(selected) if selected else [cid for cid, c in cases.items() if c['mode'] == 'automatic']
    if len({cid.casefold() for cid in selected}) != len(selected):
        raise ValueError('select each case only once')
    schedule = []
    for cid in selected:
        if (not CASE_ID.fullmatch(cid) or cid.upper() in WINDOWS_RESERVED or
                cid not in cases or cases[cid]['mode'] != 'automatic'):
            raise ValueError(f'{cid}: selected case must be a valid automatic case in the plan')
        adapter_id = cases[cid].get('adapter')
        registered = mapping(registrations.get(adapter_id), f'{cid} adapter {adapter_id!r}')
        path_text = registered.get('script')
        digest = registered.get('sha256')
        timeout = registered.get('timeout_s')
        args = registered.get('args', [])
        path = Path(path_text) if isinstance(path_text, str) else Path()
        if not path.is_absolute() or path.suffix.lower() != '.py' or not path.is_file():
            raise ValueError(f'{cid}: script must be an absolute path to a local existing Python file')
        path = path.resolve(strict=True)
        if not isinstance(digest, str) or not SHA256.fullmatch(digest) or sha256(path) != digest:
            raise ValueError(f'{cid}: registered adapter hash mismatch')
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not math.isfinite(timeout) or not 1 <= timeout <= 3600:
            raise ValueError(f'{cid}: adapter timeout_s must be in [1, 3600]')
        if not isinstance(args, list) or not all(map(allowed_arg, args)):
            raise ValueError(f'{cid}: adapter args must be strings and may not override runner flags')
        schedule.append({'case_id': cid, 'adapter': adapter_id, 'script': str(path), 'sha256': digest,
                         'timeout_s': timeout, 'args': args})
    return schedule, target


def case_evidence(path, cid, plan_digest, firmware, target, run_dir):
    """Accept one case record; confine source references to its private output."""
    result = read_json(path)
    expected = {'case_id': cid, 'plan_sha256': plan_digest,
                'firmware_sha256': firmware, 'target_identity': target}
    if any(result.get(field) != value for field, value in expected.items()):
        raise ValueError('adapter result identity does not match this run')
    attempts = result.get('attempts')
    reason = result.get('reason')
    stop = result.get('stop_run', False)
    if not isinstance(attempts, list) or not isinstance(stop, bool):
        raise ValueError('adapter result must contain attempts[] and boolean stop_run when present')
    if (not attempts or stop) and (not isinstance(reason, str) or not reason.strip()):
        raise ValueError('an empty or stopped case must give its reason')
    case_dir = path.parent.resolve()
    for attempt in attempts:
        sources = mapping(attempt, 'adapter attempt').get('sources', [])
        if not isinstance(sources, list):
            raise ValueError('adapter sources must be a list')
        for source in sources:
            source = mapping(source, 'adapter source')
            ref = source.get('path')
            if not isinstance(ref, str) or not ref.strip():
                raise ValueError('adapter source must name a file')
            file = (case_dir / ref).resolve()
            if not file.is_relative_to(case_dir) or file == path.resolve():
                raise ValueError('adapter source must be within its case directory and not the result itself')
            if file.is_file() and 'sha256' not in source:
                source['sha256'] = sha256(file)
            source['path'] = str(file.relative_to(run_dir))
    return {'reason': reason, 'attempts': attempts}, stop


def write_json(path, data):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    # A Windows reader without delete sharing can briefly block atomic publication.
    for attempt in range(6):
        try:
            temporary.replace(path)
            return
        except OSError as error:
            if getattr(error, 'winerror', None) not in (5, 32, 33) or attempt == 5:
                raise
            time.sleep(0.02 * (2 ** attempt))


def execute(plan, schedule, target, plan_blob, plan_digest, run_dir, deadline_s):
    started = time.monotonic()
    run_dir.mkdir()
    pinned_plan = run_dir / 'plan.json'
    pinned_plan.write_bytes(plan_blob)
    run = {'schema_version': 1, 'plan_sha256': plan_digest, 'target_identity': target,
           'state': 'running', 'started_utc': datetime.now(timezone.utc).isoformat(), 'deadline_s': deadline_s,
           'cases': {task['case_id']: {'state': 'pending', 'adapter': task['adapter'],
                                                           'adapter_sha256': task['sha256']} for task in schedule}}
    evidence = {'schema_version': 1, 'plan_sha256': plan_digest,
                'firmware_sha256': plan['firmware_sha256'], 'cases': {}}
    run_path, evidence_path = run_dir / 'run.json', run_dir / 'evidence.json'
    write_json(run_path, run)
    write_json(evidence_path, evidence)
    for task in schedule:
        cid = task['case_id']
        state = run['cases'][cid]
        case_started = time.monotonic()
        state['state'] = 'running'
        write_json(run_path, run)
        stop = False
        case_dir = run_dir / cid
        output = case_dir / 'result.json'
        try:
            case_dir.mkdir()
            if sha256(Path(task['script'])) != task['sha256'] or sha256(pinned_plan) != plan_digest:
                raise ValueError('pinned adapter or plan changed before case launch')
            remaining = started + deadline_s - time.monotonic()
            if remaining <= 0:
                raise ValueError('run deadline reached before case launch')
            command = [sys.executable, '-E', '-s', '-B', task['script'], '--plan', str(pinned_plan),
                       '--case', cid, '--output', str(output), '--target-identity', target, *task['args']]
            # Trusted adapter must own and release resources in one bounded foreground process.
            result = subprocess.run(command, cwd=case_dir, shell=False, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    timeout=min(task['timeout_s'], remaining))
            if result.returncode:
                raise ValueError(f'adapter exited {result.returncode} before its result was accepted')
            if sha256(Path(task['script'])) != task['sha256'] or sha256(pinned_plan) != plan_digest:
                raise ValueError('pinned adapter or plan changed during the case')
            if not output.is_file() or output.is_symlink() or output.stat().st_size > 16 * 1024 * 1024:
                raise ValueError('adapter must emit a local result.json no larger than 16 MiB')
            record, stop = case_evidence(output, cid, plan_digest, plan['firmware_sha256'], target, run_dir)
            candidate = {**evidence, 'cases': {**evidence['cases'], cid: record}}
            # Use the common parser for shape/clock/status checks; it alone issues verdicts.
            summarize(plan, {**evidence, 'cases': {cid: record}}, plan_digest, run_dir)
            write_json(evidence_path, candidate)
            evidence = candidate
            state['state'] = 'stopped' if stop else 'completed'
            if stop:
                state['reason'] = record['reason']
        except subprocess.TimeoutExpired:
            state.update(state='error', reason='adapter exceeded its timeout; inspect target state before rerunning')
            stop = True
        except KeyboardInterrupt:
            state.update(state='error', reason='run interrupted; inspect target state before rerunning')
            stop = True
        except (OSError, ValueError, KeyError, TypeError, OverflowError) as error:
            state.update(state='error', reason=str(error))
            stop = True
        state['host_elapsed_s'] = round(time.monotonic() - case_started, 3)
        if stop:
            run['state'] = 'stopped'
            run['ended_utc'] = datetime.now(timezone.utc).isoformat()
        write_json(run_path, run)
        if stop:
            return 2
    run['state'] = 'completed'
    run['ended_utc'] = datetime.now(timezone.utc).isoformat()
    write_json(run_path, run)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--config', type=Path, required=True, help='operator-reviewed local adapter registry')
    parser.add_argument('--output', type=Path, required=True, help='new run directory for --execute')
    parser.add_argument('--case', action='append', default=[], help='restrict to an automatic case; repeat to select more')
    parser.add_argument('--deadline-s', type=int, default=3600, help='overall adapter deadline in seconds (default: 3600)')
    parser.add_argument('--execute', action='store_true', help='dispatch registered foreground scripts; default is dry-run')
    args = parser.parse_args(argv)
    try:
        if not 1 <= args.deadline_s <= 14400:
            raise ValueError('deadline-s must be in [1, 14400]')
        plan_file = args.plan.resolve(strict=True)
        plan_blob = plan_file.read_bytes()
        plan = read_json(plan_file)
        plan_digest = hashlib.sha256(plan_blob).hexdigest()
        if sha256(plan_file) != plan_digest:
            raise ValueError('plan changed while reading it')
        config = mapping(read_json(args.config), 'local config')
        schedule, target = load_schedule(plan, config, plan_digest, args.case)
        if not schedule:
            raise ValueError('no automatic cases are available')
        out = args.output.resolve()
        if not args.execute:
            preview = {'plan_sha256': plan_digest, 'target_identity': target, 'output': str(out),
                       'deadline_s': args.deadline_s,
                       'cases': [{k: v for k, v in task.items() if k != 'args'} for task in schedule]}
            print(json.dumps(preview, ensure_ascii=False, indent=2))
            return 0
        return execute(plan, schedule, target, plan_blob, plan_digest, out, args.deadline_s)
    except (OSError, ValueError, KeyError, TypeError, OverflowError) as error:
        print(f'run_full_test: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
