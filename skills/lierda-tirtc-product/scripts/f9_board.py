#!/usr/bin/env python3
"""Prepare OpenKit firmware and deploy a reviewed application for HM Pro or PM."""
import argparse
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from urllib.request import urlopen

import auto_enter_flash as entry
import flash_windows as flash
from f9_log_summary import summarize
from log_privacy import redact

ROOT = Path(__file__).resolve().parents[1]
LAYOUT = ROOT / 'assets/flash-layouts/f9d_d-sdk-1.7.0.json'
REFERENCE = '2026_12_04_15_45_09_hm_pro.binpkg'
DIGEST = '1b36f5f03dcc4dcfcec7d6e548673b760de8238fab9e110292bf225e767c27d4'
REFERENCE_BYTES = 4_652_952
FIRMWARE_ROOT = ('https://raw.githubusercontent.com/tangeai/xiaotai-lierda/'
                 '9ddeec328c6fc3eb23ee4c1d8435511429525881/examples/NT26FxDx_OpenKit/firmware/')
RELEASES = {
    'hm-pro': (REFERENCE, REFERENCE_BYTES, DIGEST),
    'lite': ('2026_11_21_16_05_10_lite.binpkg', 3_449_160,
             '41cfc6373f03c0d3bf4d480dfabec0c527bfc03b5fbdd4849e984715c266f98e'),
    'pro': ('2026_11_26_19_35_17_pro.binpkg', 7_874_088,
            'ea76fe7dd380c64f14a48e6ed0f29d29efddb28fa27cee5ce973a5fd3dede5a3'),
}


def new_workspace(path):
    path = path.resolve()
    if path == ROOT or ROOT in path.parents:
        raise ValueError('Use a new task directory outside the installed skill.')
    path.mkdir(parents=True, exist_ok=False)
    return path


def fetch(work, local_package=None, product='hm-pro'):
    filename, size, digest = RELEASES[product]
    target = work / filename
    with tempfile.TemporaryDirectory(dir=work) as tmp:
        pending = Path(tmp) / 'download'
        source = local_package.open('rb') if local_package else urlopen(FIRMWARE_ROOT + product + '/' + filename, timeout=45)
        with source as response, pending.open('xb') as dest:
            while chunk := response.read(65536):
                if dest.tell() + len(chunk) > size:
                    raise ValueError('Unexpected reference firmware size.')
                dest.write(chunk)
        if pending.stat().st_size != size or flash.file_hash(pending) != digest:
            raise ValueError('Reference firmware differs from the pinned release.')
        flash.boardctl.inspect_package(pending)
        pending.rename(target)
    return {'status': 'firmware_verified', 'file': target.name, 'sha256': digest}


def acquire_tools(work, archive=None):
    manifest = flash.boardctl.read_json(ROOT / 'assets/vendor/manifest-f9-4.1.23.json')
    distribution = manifest['distribution']
    with tempfile.TemporaryDirectory(dir=work) as tmp:
        if archive is None:
            archive = Path(tmp) / 'distribution.zip'
            with urlopen(distribution['url'], timeout=60) as response, archive.open('xb') as dest:
                while chunk := response.read(1024 * 1024):
                    if dest.tell() + len(chunk) > distribution['bytes']:
                        raise ValueError('Vendor distribution exceeds the supported download limit.')
                    dest.write(chunk)
        if archive.stat().st_size != distribution['bytes'] or flash.file_hash(archive) != distribution['sha256']:
            raise ValueError('Vendor archive differs from the pinned distribution. Use the matching original ZIP or a verified tool directory.')
        staging = Path(tmp) / 'cli'
        staging.mkdir()
        with zipfile.ZipFile(archive) as source:
            for item in flash.runtime_records(manifest):
                member = distribution['member_directory'] + '/' + item['path']
                try:
                    info = source.getinfo(member)
                except KeyError:
                    raise ValueError('Official archive has a different CLI release; supply a verified tool directory.') from None
                if info.file_size != item['bytes']:
                    raise ValueError('Official CLI file does not match the pinned size.')
                destination = flash.confined(staging, item['path'])
                destination.parent.mkdir(parents=True, exist_ok=True)
                with source.open(info) as src, destination.open('xb') as dest:
                    shutil.copyfileobj(src, dest)
        flash.verify_vendor_files(manifest, staging)
        staging.rename(work / 'cli')
    return {'status': 'vendor_files_verified', 'directory': 'cli',
            'version': manifest['vendor_tool']['version']}


def runtime_location(selected):
    ports = flash.list_ports()
    found = [p for p in ports if p.get('usb_vid') == entry.RUNTIME_VID
             and 'lierda at port' in (p.get('description') or '').lower()
             and (selected is None or p.get('usb_location') == selected)]
    if len(found) != 1 or not found[0].get('usb_location'):
        raise ValueError('Select one running board by USB location; check driver and cable.')
    return found[0]['usb_location']


def make_profile(package, download=None, layout_path=LAYOUT):
    layout = flash.boardctl.read_json(layout_path)
    identity = {k: download[k] for k in ('usb_vid', 'usb_pid', 'usb_location')} if download else None
    return {'board_id': 'openkit-target', 'target': dict(layout['target'], partition_evidence=layout_path.name),
            'sdk': layout['sdk'], 'flash': {'mode': 'application', 'erases_user_data': False,
            'expected_images': layout['expected_images'], 'application': layout['application'],
            'package_sha256': flash.file_hash(package), 'port': download['port'] if download else None,
            'target_identity': identity, 'identity_evidence': 'unique observed USB transition' if download else None}}


def prepare(work, package, tool, download=None, layout_path=LAYOUT):
    profile = work / ('observed-board.json' if download else 'offline-board.json')
    flash.boardctl.save_json(profile, make_profile(package, download, layout_path))
    dest = work / ('target-plan' if download else 'offline-plan')
    flash.prepare(package, profile, dest, tool_dir=tool)
    plan = flash.boardctl.read_json(dest / 'plan.json')
    flash.validate_plan(plan)
    return dest / 'plan.json', plan


def release_suffix(package, *, pro=False):
    info = flash.boardctl.inspect_package(package)
    size = info['images'][-1]['bytes']
    with package.open('rb') as f:
        f.seek(-size, 2)
        app = f.read()
    if pro and b'[assets14] installer starting' in app:
        raise ValueError('This package boots the PM Pro resource installer. Use the official paired installation workflow.')
    versions = set(re.findall(rb'V(1\.7\.0_appV[-A-Za-z0-9._+]{1,128})\x00', app))
    if len(versions) != 1:
        raise ValueError('APP needs one unambiguous version string for post-reset verification.')
    return versions.pop().decode('ascii')


def verify_boot(location, suffix, timeout=45, *, pm=False):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        try:
            version = (entry.read_version(flash, location, entry.F6_NATIVE_VERSION) if pm
                       else entry.read_f9_version(flash, location))
        except (ValueError, OSError):
            time.sleep(.5)
            continue
        if version.partition('-')[2].removeprefix('V') != suffix:
            raise ValueError('Running APP version differs from the prepared image.')
        return version
    raise ValueError('Runtime AT version did not return at the selected USB location.')


def capture(work, location, channel, seconds, *, pm=False):
    selector = {'at': 'lierda at port', 'uart': 'lierda uart port', 'log': 'lierda log port'}[channel]
    ports = [p for p in entry.scoped_ports(flash.list_ports(), location)
             if p.get('usb_vid') == entry.RUNTIME_VID and selector in (p.get('description') or '').lower()]
    if len(ports) != 1:
        raise ValueError('Expected one selected log interface at the original USB location.')
    flash.check_target(ports[0]['port'], {'usb_vid': entry.RUNTIME_VID, 'usb_location': location})
    output = work / 'capture'
    proc = subprocess.run([sys.executable, '-B', str(ROOT / 'scripts/serial_capture.py'),
                          '--port', 'board=' + ports[0]['port'], '--duration', str(seconds),
                          '--output', str(output)], capture_output=True, timeout=seconds+15)
    if proc.returncode:
        raise ValueError('No confirmed serial data; check capture/capture.json and the configured application log route.')
    flash.boardctl.save_json(output / 'summary.json', summarize(output / 'board.log', pm=pm))
    return 'capture/board.log'


def deploy(args, work, state):
    if args.execute and (not args.user_request or not args.user_request.strip()):
        raise ValueError('--execute requires the actual user instruction authorizing this application update.')
    if args.execute and os.name != 'nt':
        raise ValueError('Vendor flashing is Windows-only.')
    product = args.product
    pm = product != 'hm-pro'
    profile_options = {}
    if pm:
        stem = 'f6d_d-pro' if product == 'pro' else 'f6d_d'
        profile_options['layout_path'] = LAYOUT.with_name(stem + '-sdk-1.7.0.json')
    package = args.package.resolve(strict=True)
    if product == 'pro' and len(flash.boardctl.inspect_package(package)['images']) != 4:
        raise ValueError('Use the official PM Pro web flasher for the complete Pro package; deploy needs the four-image APP package.')
    _, initial = prepare(work, package, args.tool_dir, **profile_options)
    package = Path(initial['package_path'])
    suffix = release_suffix(package, pro=True) if product == "pro" else release_suffix(package)
    state.update(status='offline_plan_verified', package_sha256=initial['package_sha256'],
                 image_version=suffix, application=initial['application'], device_accessed=False)
    if not args.execute:
        return
    location = runtime_location(args.usb_location)
    record = {}
    state.update(phase='enter_download', device_accessed=True)
    try:
        if pm:
            target = entry.enter_download(flash, None, location, record,
                                          version_pattern=entry.F6_NATIVE_VERSION)
        else:
            target = entry.enter_f9_download(flash, location, record)
    finally:
        flash.boardctl.save_json(work / 'entry.json', record)
    state['phase'] = 'prepare_observed_target'
    plan_path, bound = prepare(work, package, Path(initial['tool_dir']), target, **profile_options)
    if bound['package_sha256'] != initial['package_sha256']:
        raise ValueError('Package changed after offline review.')
    auth = {k: bound[k] for k in ('operation','plan_sha256','board_id','port','target_identity')}
    auth['user_request'] = args.user_request
    auth_path = work / 'authorization.json'
    flash.boardctl.save_json(auth_path, auth)
    state['phase'] = 'application_download'
    result = flash.run_plan(plan_path, auth_path, execute=True)
    state['download_status'] = result['status']
    if result['status'] != 'flashed_not_verified':
        raise ValueError('Application update did not complete; inspect target-plan/execution/result.json before retrying.')
    state['phase'] = 'runtime_version'
    capture_options = {'pm': True} if pm else {}
    state['running_version'] = verify_boot(location, suffix, **capture_options)
    state['phase'] = 'capture'
    state['log'] = capture(work, location, args.channel, args.seconds, **capture_options)
    if product == 'pro':
        observed = flash.boardctl.read_json(work / 'capture' / 'summary.json')['event_message_counts']
        if observed.get('resource_load_failed') or observed.get('resource_install_failed'):
            state['resources'] = 'failure_observed'
        elif observed.get('resources_loaded'):
            state['resources'] = 'load_observed'
        else:
            state['resources'] = 'load_not_observed'
    if state.get('resources') == 'failure_observed':
        state['phase'] = 'resource_load'
        raise ValueError('PM Pro reported a UI resource failure. Check capture/summary.json.')
    state.update(status='running_version_verified_logs_captured', phase='complete')


def main(argv=None, *, pm=False):
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest='command', required=True)
    get = subs.add_parser('fetch', help='Verify a pinned public OpenKit image in the task directory.')
    source = get.add_mutually_exclusive_group()
    source.add_argument('--download', action='store_true', help='Fetch from the public release (default).')
    source.add_argument('--from-package', type=Path, help='Verify an offline copy of the same pinned image.')
    tools = subs.add_parser('tools', help='Fetch and verify the supported CLI from the official vendor archive.')
    tools.add_argument('--archive', type=Path, help='Use a local copy of the original vendor distribution ZIP.')
    send = subs.add_parser('deploy', help='Offline plan by default; update only with --execute.')
    logs = subs.add_parser('logs', help='Read a bounded log from a running board without rebooting.')
    identify = subs.add_parser('identify', help='Read the runtime base version without rebooting.')
    identify.add_argument('--usb-location')
    for sub in (get, tools, send, logs, identify):
        sub.add_argument('--work-dir', type=Path, required=True, help='New directory outside the installed skill.')
    for sub in (send, logs):
        sub.add_argument('--usb-location')
        sub.add_argument('--channel', choices=('at','uart','log'), default='at')
        sub.add_argument('--seconds', type=int, default=30)
    send.add_argument('--tool-dir', type=Path, required=True)
    send.add_argument('--package', type=Path, required=True)
    send.add_argument('--execute', action='store_true')
    send.add_argument('--user-request', help='Existing authorization for this board and APP-only operation.')
    for sub in (get, send):
        if pm:
            sub.add_argument('--product', choices=('lite', 'pro'), required=True)
        else:
            sub.set_defaults(product='hm-pro')
    args = parser.parse_args(argv)
    if args.command in ('deploy', 'logs') and not 1 <= args.seconds <= 86400:
        parser.error('--seconds must be between 1 and 86400')
    state = {'status':'started'}
    work = None
    try:
        work = new_workspace(args.work_dir)
        if args.command == 'deploy':
            deploy(args, work, state)
        elif args.command == 'identify':
            location = runtime_location(args.usb_location)
            if pm:
                entry.read_version(flash, location, entry.F6_NATIVE_VERSION)
                state.update(status='verified_f6_170', modem='NT26F6D0', base='F6D_D', sdk='1.7.0')
            else:
                entry.read_f9_version(flash, location)
                state.update(status='verified_f9_170', modem='NT26F9D0', base='F9D_D', sdk='1.7.0')
        elif args.command == 'logs':
            state['log'] = capture(work, runtime_location(args.usb_location), args.channel, args.seconds, pm=pm)
            state['status'] = 'logs_captured'
        elif args.command == 'tools':
            state.update(acquire_tools(work, args.archive))
        else:
            state.update(fetch(work, local_package=args.from_package, product=args.product))
    except (OSError, ValueError, RuntimeError, HTTPException, zipfile.BadZipFile, subprocess.SubprocessError, KeyboardInterrupt) as exc:
        state.update(status='stopped', reason=redact(str(exc)) or 'interrupted')
    if 'log' in state:
        state['diagnostics'] = 'capture/summary.json'
    if work is not None:
        flash.boardctl.save_json(work / 'result.json', state)
    print(json.dumps(state, ensure_ascii=True, indent=2))
    return 1 if state['status'] == 'stopped' else 0


if __name__ == '__main__':
    raise SystemExit(main())
