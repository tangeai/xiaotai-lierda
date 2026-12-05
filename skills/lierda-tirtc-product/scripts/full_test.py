#!/usr/bin/env python3
"""Plan TiRTC coverage and summarize verified evidence. Does not operate devices."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import sys


LOCAL = ('device_monotonic', 'shared_fixture')
CROSS = ('shared_fixture', 'aligned_clocks')
AUDIO_FEATURES = {'ai_chat', 'wechat', 'wechat_video', 'device_call', 'device_call_video',
                  'group_room', 'web_live'}
ALIASES = {
    'ai': 'ai_chat', 'ai_chat': 'ai_chat', 'ai对讲': 'ai_chat', 'ai聊天': 'ai_chat',
    'wx': 'wechat', 'wechat': 'wechat', '微信': 'wechat', '微信对讲': 'wechat', '微信通话': 'wechat',
    'dev': 'device_call', 'dev_chat': 'device_call', 'device_chat': 'device_call', 'device_call': 'device_call',
    '设备互呼': 'device_call', '设备对讲': 'device_call', '设备通话': 'device_call',
    'room': 'group_room', 'group': 'group_room', 'group_room': 'group_room', 'group_intercom': 'group_room',
    '多人对讲': 'group_room', '多人房间': 'group_room',
    'binding': 'binding', '绑定': 'binding',
    'live': 'web_live', 'live_talk': 'web_live', 'web_live': 'web_live', '网页对讲': 'web_live',
    'web_video': 'video', 'video': 'video', '视频': 'video',
    '微信视频': 'wechat_video', '微信视频通话': 'wechat_video',
    '设备视频': 'device_call_video', '设备视频互呼': 'device_call_video',
    'ai半双工': 'ai_half_duplex',
    'low_power_wx': 'low_power_wx', '低功耗微信': 'low_power_wx',
    'hwdemo_ai_chat_en': 'ai_chat', 'hwdemo_wechat_en': 'wechat', 'hwdemo_dev_chat_en': 'device_call',
    'hwdemo_group_room_en': 'group_room', 'hwdemo_binding_en': 'binding', 'hwdemo_live_talk_en': 'web_live',
}
DEV_METRICS = {
    'dial_to_peer_ring': CROSS, 'answer_to_connect': LOCAL, 'answer_to_media_ready': LOCAL,
    'answer_to_first_submit_local': LOCAL, 'answer_to_first_submit_peer': CROSS,
}
VIDEO_CALL_METRICS = {'active_to_first_video_local': LOCAL, 'peer_active_to_first_video': LOCAL}
AI_METRICS = {key: LOCAL for key in (
    'intent_to_first_submit', 'intent_to_request', 'request_to_credential', 'credential_to_rtc',
    'rtc_to_session', 'session_to_first_media', 'first_media_to_first_submit', 'request_to_first_submit',
)}


def case(feature, check, fixtures=(), rounds=1, metrics=None, required_metrics=None):
    return dict(feature=feature, check=check, fixtures=list(fixtures), rounds=rounds, metrics=metrics or {},
                required_metrics=list(metrics or {}) if required_metrics is None else list(required_metrics))


CASES = {
    'startup_online': case(None, 'Check registration, PDN, time, service discovery, MQTT and device-ready callbacks that the selected firmware uses.'),
    'network_recovery': case(None, 'Interrupt the test network; verify fresh IP/subscription as appropriate, recovery and rejection of stale callbacks.', ('network_control',)),
    'rtc_lifecycle': case(None, 'Verify actual SDK option/init/start callbacks, connection and command completion, ownership, disconnect and resource release.'),
    'binding_lifecycle': case('binding', 'Verify first binding and recovery using dedicated assets, plus normal cold startup with saved credentials.', ('binding_test_account',)),
    'ai_open_cold': case('ai_chat', 'Record first AI entry after confirmed boot without combining it with warm/cached entry.', metrics=AI_METRICS, required_metrics=('intent_to_first_submit',)),
    'ai_open_warm': case('ai_chat', 'Use normal AI entry/exit; measure first valid PCM accepted, hold 5 s, then exit and wait at least 5 s at home and verify release.', rounds=20, metrics=AI_METRICS, required_metrics=('intent_to_first_submit',)),
    'ai_dialogue': case('ai_chat', 'Verify multiple turns, negotiated media, first/middle/tail continuity and normal server-ended playback.'),
    'ai_cancel_reenter': case('ai_chat', 'Cancel during connecting or waiting for media, then immediately request re-entry; verify old generation cannot affect the new session.'),
    'ai_half_duplex': case('ai_half_duplex', 'Verify zero microphone uplink during playback and its tail, natural return, explicit key interrupt, late-event isolation and a new utterance in the same session.'),
    'room_enter_current': case('group_room', 'Use the product entry (menu or long press); measure accepted join intent to current-generation join. Record initial press separately for long press.', ('room_assignment',), 20, {'press_to_joined': LOCAL, 'recognition_to_joined': LOCAL}, required_metrics=('recognition_to_joined',)),
    'room_create_join': case('group_room', 'Create a temporary room and join by number with a test peer; verify membership and leave.', ('peer_device',)),
    'room_media': case('group_room', 'Verify multi-party media, TX gating/PTT as implemented, member updates, and correct leave/rejoin behavior.', ('room_assignment', 'peer_device')),
    'room_reenter_errors': case('group_room', 'Exercise invalid room, cancellation while joining, and re-entry; verify no late notification reopens a room.', ('room_assignment',)),
    'device_call_a_to_b': case('device_call', 'Dial, ring, answer, verify first accepted playback in both directions, and release; use the declared A/B roles.', ('peer_device',), 10, DEV_METRICS),
    'device_call_b_to_a': case('device_call', 'Reverse the roles and repeat the same measurements and bidirectional media and cleanup checks.', ('peer_device',), 10, DEV_METRICS),
    'device_call_errors': case('device_call', 'Verify busy, reject, cancel, offline, and immediate redial after a failed attempt.', ('peer_device',)),
    'wx_incoming': case('wechat', 'Verify MQTT notification, accept/reject/no-answer paths, media and cleanup.', ('wx_peer',)),
    'wx_outgoing': case('wechat', 'Verify outbound request, room matching, media and cleanup.', ('wx_peer',)),
    'wx_calling_cancel': case('wechat', 'Cancel at each applicable stage, including CALLING from both sides; verify return and immediate callback availability.', ('wx_peer',)),
    'wx_video_incoming': case('wechat_video', 'Receive a real video call; verify the actual format, rendered frames and audio in both directions after answer, then release.', ('wx_peer',), metrics=VIDEO_CALL_METRICS),
    'wx_video_outgoing': case('wechat_video', 'Dial a real video call; verify rendered frames and audio in both directions, and release.', ('wx_peer',), metrics=VIDEO_CALL_METRICS),
    'device_video_a_to_b': case('device_call_video', 'Call the video-capable test peer; confirm rendered frames and audio on both boards, then release.', ('peer_device',), metrics=VIDEO_CALL_METRICS),
    'device_video_b_to_a': case('device_call_video', 'Reverse initiator and receiver; repeat rendered video and audio checks and release.', ('peer_device',), metrics=VIDEO_CALL_METRICS),
    'web_live': case('web_live', 'Verify web initiated media, documented gates, and release on remote close or disconnect.', ('web_peer',)),
    'video': case('video', 'Verify negotiated video format, first frame, expected decoding/display, and full teardown.', ('web_peer',)),
    'low_power_wx': case('low_power_wx', 'Measure current and check MQTT reachability, wake on WeChat, normal media, and re-entry to standby.', ('wx_peer', 'power_meter')),
    'audio_acoustic': case('@audio', 'With calibrated fixtures check onset/level, intelligibility, AEC and echo, clipping, gaps and tail; do not infer acoustic success from PCM submit.', ('audio_fixture',)),
    'feature_arbitration': case('@multiple_audio', 'Verify ownership when activities or call notifications overlap; no stale media, false busy, or repeated release.'),
    'resource_stress': case(None, 'Record heap/stack, tasks, queues, audio ownership and unexpected resets across repeated representative sessions.'),
}


def mapping(value, label):
    if not isinstance(value, dict):
        raise ValueError(f'{label} must be an object')
    return value


def string_list(value, label):
    if not isinstance(value, list) or any(not isinstance(x, str) or not x.strip() for x in value):
        raise ValueError(f'{label} must be an array of nonempty strings')
    return value


def feature_name(value):
    normalized = value.strip().lower().replace('-', '_').replace(' ', '_')
    return ALIASES.get(normalized, normalized)


def positive_rounds(value):
    return type(value) is int and 0 < value <= 1000


def nonnegative(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def sha256(path):
    with path.open('rb') as stream:
        digest = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
        return digest.hexdigest()


def read_json(path):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f'Duplicate JSON key: {key}')
            result[key] = value
        return result
    data = mapping(json.loads(path.read_text(encoding='utf-8-sig'), object_pairs_hook=unique), str(path))
    if type(data.get('schema_version')) is not int or data['schema_version'] != 1:
        raise ValueError(f'{path}: schema_version must be 1')
    return data


def build_plan(profile):
    product = mapping(profile.get('product'), 'product')
    board_id = profile.get('board_id')
    if not isinstance(board_id, str) or not board_id.strip():
        raise ValueError('board_id must identify the target board')
    confirmed = set(map(feature_name, string_list(product.get('confirmed_features', []), 'confirmed_features')))
    unsupported = set(map(feature_name, string_list(product.get('unsupported_features', []), 'unsupported_features')))
    requested = set(map(feature_name, string_list(product.get('requested_features', []), 'requested_features')))
    if confirmed & unsupported:
        raise ValueError(f'Both confirmed and unsupported: {sorted(confirmed & unsupported)}')
    config = mapping(product.get('test_automation', {}), 'test_automation')
    fixtures = set(string_list(config.get('available_fixtures', []), 'available_fixtures'))
    auto = mapping(config.get('automatic_cases', {}), 'automatic_cases')
    rounds = mapping(config.get('rounds', {}), 'rounds')
    limits = mapping(config.get('latency_limits_ms', {}), 'latency_limits_ms')
    catalog = dict(CASES)
    for cid, entry in mapping(config.get('extra_cases', {}), 'extra_cases').items():
        if cid in catalog or not cid or not cid.isascii() or not cid.replace('_', '').isalnum():
            raise ValueError(f'Invalid or duplicate extra case: {cid!r}')
        entry = mapping(entry, cid)
        feature = entry.get('feature')
        check = entry.get('check')
        metric_rules = mapping(entry.get('metrics', {}), f'{cid}.metrics')
        for metric, clocks in metric_rules.items():
            if not metric or not string_list(clocks, metric) or not set(clocks).issubset(set(LOCAL + CROSS + ('acoustic_fixture',))):
                raise ValueError(f'{cid}.{metric}: invalid clock policy')
        if not isinstance(feature, str) or not feature.strip() or not isinstance(check, str) or not check.strip():
            raise ValueError(f'{cid}: extra cases require named feature and check')
        required_metrics = string_list(entry.get('required_metrics', list(metric_rules)), 'required_metrics')
        if set(required_metrics) - set(metric_rules):
            raise ValueError(f'{cid}: required metrics must have a clock policy')
        catalog[cid] = case(feature_name(feature), check, string_list(entry.get('fixtures', []), 'fixtures'),
                            entry.get('rounds', 1), metric_rules, required_metrics)
    known_features = {entry['feature'] for entry in catalog.values()}
    unplanned = sorted(confirmed - known_features)
    if (set(auto) | set(rounds) | set(limits)) - set(catalog):
        raise ValueError('profile overrides reference unknown case IDs')

    result = {}
    for cid, entry in catalog.items():
        feature = entry['feature']
        required = rounds.get(cid, entry['rounds'])
        if not positive_rounds(required):
            raise ValueError(f'{cid}: rounds must be an integer between 1 and 1000')
        adapter = auto.get(cid)
        if cid in auto and (not isinstance(adapter, str) or not adapter.strip()):
            raise ValueError(f'{cid}: automatic adapter must be named')
        thresholds = mapping(limits.get(cid, {}), f'{cid}.latency_limits_ms')
        for metric, bounds in thresholds.items():
            if metric not in entry['metrics']:
                raise ValueError(f'{cid}: unknown threshold metric {metric}')
            bounds = mapping(bounds, f'{cid}.{metric}')
            if not bounds or any(k not in {'p50_max', 'p95_max', 'maximum'} or not nonnegative(v) for k, v in bounds.items()):
                raise ValueError(f'{cid}.{metric}: expected nonnegative p50_max/p95_max/maximum bounds')
        reason = None
        if feature in {'@audio', '@multiple_audio'}:
            n = 1 if feature == '@audio' else 2
            can_apply = len(confirmed & AUDIO_FEATURES) >= n
            can_exclude = len(AUDIO_FEATURES - unsupported) < n
        else:
            can_apply = feature is None or feature in confirmed
            can_exclude = feature is not None and feature in unsupported
        if can_exclude:
            mode, reason = 'not_applicable', 'feature explicitly unsupported'
        elif not can_apply:
            mode, reason = 'blocked', 'feature capability not confirmed'
        elif missing := sorted(set(entry['fixtures']) - fixtures):
            mode, reason = 'blocked', 'missing fixtures: ' + ', '.join(missing)
        else:
            mode = 'automatic' if adapter else 'manual_or_harness'
        result[cid] = {**entry, 'rounds': required, 'mode': mode, 'adapter': adapter, 'reason': reason, 'latency_limits_ms': thresholds}
    expected_fw = config.get('firmware_sha256')
    if expected_fw is not None and (not isinstance(expected_fw, str) or len(expected_fw) != 64 or
                                   any(c not in '0123456789abcdef' for c in expected_fw)):
        raise ValueError('firmware_sha256 must use 64 lowercase hexadecimal digits')
    return {'schema_version': 1, 'kind': 'plan', 'board_id': board_id, 'board_revision': profile.get('board_revision'),
            'environment': product.get('environment'), 'firmware_sha256': expected_fw,
            'unplanned_confirmed_features': unplanned,
            'missing_requested_features': sorted(requested - confirmed), 'cases': result}


def source_info(item, base, cache):
    item = mapping(item, 'source')
    name = item.get('path')
    if not isinstance(name, str) or not name.strip():
        raise ValueError('source.path must be a nonempty string')
    path = (base / name).resolve()
    first, last = item.get('first_line'), item.get('last_line', item.get('first_line'))
    line_ref = 'first_line' in item or 'last_line' in item
    if line_ref and (type(first) is not int or type(last) is not int or not 1 <= first <= last):
        raise ValueError('source line range must be positive first_line <= last_line')
    if path not in cache:
        try:
            count, final = 0, b''
            digest = hashlib.sha256()
            with path.open('rb') as stream:
                while block := stream.read(1024 * 1024):
                    digest.update(block)
                    count += block.count(b'\n')
                    final = block[-1:]
            cache[path] = (digest.hexdigest(), count + int(final not in {b'', b'\n'})) if final else None
        except OSError:
            cache[path] = None
    verified = cache[path]
    if not verified or (line_ref and last > verified[1]) or (item.get('sha256') is not None and item['sha256'] != verified[0]):
        return None
    return {'path': str(path), 'sha256': verified[0], 'first_line': first, 'last_line': last}


def metric_summary(samples):
    values = sorted(samples)
    n = len(values)
    return {'count': n, 'min': values[0], 'mean': sum(values) / n, 'p50': values[math.ceil(.50 * n) - 1],
            'p95': values[math.ceil(.95 * n) - 1], 'max': values[-1]}


def summarize(plan, submitted, plan_digest, base):
    if plan.get('kind') != 'plan' or submitted.get('plan_sha256') != plan_digest:
        raise ValueError('Evidence plan_sha256 must match the supplied plan file')
    expected_fw = plan.get('firmware_sha256')
    if expected_fw and submitted.get('firmware_sha256') != expected_fw:
        raise ValueError('Evidence firmware_sha256 must match the plan firmware identity')
    cases = mapping(submitted.get('cases'), 'evidence.cases')
    if set(cases) - set(plan['cases']):
        raise ValueError('Evidence references unknown case IDs')
    count_by_status, result, source_cache = {}, {}, {}
    for cid, entry in plan['cases'].items():
        supplied = mapping(cases.get(cid, {}), cid)
        raw_attempts = supplied.get('attempts', [])
        reason = supplied.get('reason')
        if reason is not None and (not isinstance(reason, str) or not reason.strip()):
            raise ValueError(f'{cid}: reason must be nonempty text')
        if not isinstance(raw_attempts, list):
            raise ValueError(f'{cid}: attempts must be an array')
        mode = entry['mode']
        if raw_attempts and mode in {'not_applicable', 'blocked'}:
            raise ValueError(f'{cid}: update plan before reporting attempts for {mode} case')
        attempts, seen, samples = [], set(), {}
        counts = {'pass': 0, 'fail': 0, 'inconclusive': 0}
        for raw in raw_attempts:
            raw = mapping(raw, 'attempt')
            aid, outcome = raw.get('id'), raw.get('outcome')
            if not isinstance(aid, str) or not aid.strip() or aid in seen or not isinstance(outcome, str) or outcome not in counts:
                raise ValueError(f'{cid}: attempts need unique string IDs and pass/fail/inconclusive outcomes')
            seen.add(aid)
            sources = raw.get('sources', [])
            if not isinstance(sources, list):
                raise ValueError(f'{cid}/{aid}: sources must be an array')
            verified = [source_info(item, base, source_cache) for item in sources]
            issues = []
            if not verified or any(item is None for item in verified):
                outcome = 'inconclusive'
                issues.append('missing, empty, out-of-range or hash-mismatched evidence source')
            measurements = {}
            for metric, value in mapping(raw.get('measurements_ms', {}), 'measurements_ms').items():
                value = mapping(value, metric)
                clock, ms = value.get('clock'), value.get('ms')
                accuracy = value.get('alignment_error_ms')
                if metric not in entry['metrics'] or clock not in entry['metrics'][metric] or not nonnegative(ms) or (clock == 'aligned_clocks' and not nonnegative(accuracy)):
                    issues.append(f'invalid clock, duration or alignment for {metric}')
                    continue
                measurements[metric] = {'ms': ms, 'clock': clock}
                if clock == 'aligned_clocks':
                    measurements[metric]['alignment_error_ms'] = accuracy
            counts[outcome] += 1
            attempts.append({'id': aid, 'outcome': outcome, 'reported_outcome': raw['outcome'], 'reason': raw.get('reason'),
                             'sources': [item for item in verified if item], 'measurements_ms': measurements, 'issues': issues})
            if outcome == 'pass':
                for metric, value in measurements.items():
                    samples.setdefault(metric, {}).setdefault(value['clock'], []).append(value)
        summary = {}
        for metric, clocks in samples.items():
            for clock, values in clocks.items():
                stats = metric_summary([item['ms'] for item in values])
                if clock == 'aligned_clocks':
                    stats['alignment_error_max_ms'] = max(item['alignment_error_ms'] for item in values)
                    stats['upper_bound_ms'] = metric_summary([item['ms'] + item['alignment_error_ms'] for item in values])
                summary.setdefault(metric, {})[clock] = stats
        limit_fails, missing_samples = [], []
        for metric in dict.fromkeys(entry['required_metrics'] + list(entry['latency_limits_ms'])):
            groups = summary.get(metric, {})
            qualified = [stats for stats in groups.values() if stats['count'] >= entry['rounds']]
            if not qualified:
                missing_samples.append(metric)
                continue
            fields = {'p50_max': 'p50', 'p95_max': 'p95', 'maximum': 'max'}
            for bound, threshold in entry['latency_limits_ms'].get(metric, {}).items():
                if any(stats.get('upper_bound_ms', stats)[fields[bound]] > threshold for stats in qualified):
                    limit_fails.append(f'{metric}.{bound}')
        if mode == 'not_applicable':
            status = 'NOT_APPLICABLE'
        elif mode == 'blocked' or (not attempts and reason):
            status = 'BLOCKED'
        elif counts['fail'] or limit_fails:
            status = 'FAIL'
        elif counts['pass'] < entry['rounds'] or counts['inconclusive'] or missing_samples:
            status = 'NOT_TESTED'
        else:
            status = 'PASS'
        count_by_status[status] = count_by_status.get(status, 0) + 1
        result[cid] = {'status': status, 'reason': reason or entry['reason'], 'attempt_count': len(attempts),
                       'attempt_counts': counts, 'observed_pass_ratio': counts['pass'] / len(attempts) if attempts else None,
                       'attempts': attempts, 'required_rounds': entry['rounds'],
                       'latency_ms': summary, 'missing_metrics': missing_samples, 'threshold_failures': limit_fails,
                       'timing_verdict': ('FAIL' if limit_fails else 'NOT_TESTED' if missing_samples else
                                          'LIMITS_MET' if entry['latency_limits_ms'] else 'OBSERVED' if summary else 'NO_TIMING_METRIC')}
    missing_requested = plan.get('missing_requested_features', [])
    verdict = ('FAIL' if count_by_status.get('FAIL') else 'INCOMPLETE' if count_by_status.get('BLOCKED') or
               count_by_status.get('NOT_TESTED') or plan['unplanned_confirmed_features'] or missing_requested
               else 'PASS')
    return {'schema_version': 1, 'kind': 'report', 'verdict': verdict, 'board_id': plan['board_id'],
            'board_revision': plan.get('board_revision'), 'environment': plan.get('environment'),
            'firmware_sha256': expected_fw, 'profile_sha256': plan.get('profile_sha256'),
            'plan_sha256': plan_digest, 'case_counts': count_by_status, 'cases': result,
            'unplanned_confirmed_features': plan['unplanned_confirmed_features'],
            'missing_requested_features': missing_requested}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    plan_parser = commands.add_parser('plan', help='generate a board-specific coverage plan')
    plan_parser.add_argument('--profile', required=True, type=Path)
    report_parser = commands.add_parser('report', help='summarize a plan and its observed evidence')
    report_parser.add_argument('--plan', required=True, type=Path)
    report_parser.add_argument('--evidence', required=True, type=Path)
    for command in (plan_parser, report_parser):
        command.add_argument('--output', required=True, type=Path, help='new JSON file (will not overwrite)')
    args = parser.parse_args(argv)
    try:
        if args.command == 'plan':
            profile = read_json(args.profile)
            result = build_plan(profile)
            result['profile_sha256'] = sha256(args.profile)
        else:
            result = summarize(read_json(args.plan), read_json(args.evidence), sha256(args.plan), args.evidence.resolve().parent)
        serialized = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)
        with args.output.open('x', encoding='utf-8') as handle:
            handle.write(serialized + '\n')
    except (OSError, ValueError, KeyError, TypeError, OverflowError) as exc:
        print(f'full_test: {exc}', file=sys.stderr)
        return 2
    if args.command == 'report':
        return {'PASS': 0, 'FAIL': 1, 'INCOMPLETE': 2}[result['verdict']]
    return 0


if __name__ == '__main__':
    sys.exit(main())
