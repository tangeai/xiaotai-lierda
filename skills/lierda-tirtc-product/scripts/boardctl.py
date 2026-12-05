#!/usr/bin/env python3
"""Read-only evidence tools and opt-in, bounded build/flash command execution.

Authorization records document the user's actual scope; creating a JSON file
does not itself authorize an action. See references/03-build-flash.md.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import struct
import subprocess
import sys
import time

from log_privacy import display_argv, redact


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def save_json(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def utc_now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def inspect_package(path: Path):
    if path.stat().st_size > 64 * 1024 * 1024:
        raise ValueError('Package exceeds this inspector\'s 64 MiB bound; use the matching vendor parser.')
    data = path.read_bytes()
    if len(data) < 52 or data[:12] != b'111\x00\x00\x00\x00\x00bpkg':
        raise ValueError('Unsupported container: expected the verified Lierda binpkg signature.')
    count = struct.unpack_from('<I', data, 16)[0]
    if not 1 <= count <= 32 or data[20:26] != b'SHA256':
        raise ValueError('Unsupported image count or checksum format.')
    pos = 52 + struct.unpack_from('<H', data, 30)[0]
    images = []
    for index in range(count):
        if pos + 364 > len(data):
            raise ValueError(f'Truncated image header {index}.')
        addr, cap, recorded_pos, length = struct.unpack_from('<IIII', data, pos + 64)
        if recorded_pos != pos or length == 0 or length > cap or addr + cap > 2**32:
            raise ValueError(f'Invalid image position, size, or capacity at {index}.')
        end = pos + 364 + length
        if end > len(data):
            raise ValueError(f'Truncated image payload {index}.')
        expected = data[pos+80:pos+144].decode('ascii').lower()
        actual = hashlib.sha256(data[pos+364:end]).hexdigest()
        if not re.fullmatch(r'[0-9a-f]{64}', expected) or actual != expected:
            raise ValueError(f'Image SHA256 mismatch at {index}.')
        images.append({'index': index, 'address': addr, 'capacity': cap,
                       'bytes': length, 'sha256': actual})
        pos = end
    if pos != len(data):
        raise ValueError('Unexpected trailing data; this format requires exact container consumption.')
    return {'path': str(path.resolve()), 'bytes': len(data), 'sha256': digest(path),
            'images': images, 'status': 'container_valid_target_compatibility_not_yet_verified'}


def git_text(root: Path, *args):
    try:
        return subprocess.check_output(['git', *args], cwd=root, timeout=30,
                                       stderr=subprocess.STDOUT).decode('utf-8', errors='replace').strip()
    except (OSError, subprocess.SubprocessError):
        return None


def verify_layout(package, expected):
    if not expected or len(expected) != len(package['images']):
        raise ValueError('Set flash.expected_images from the target partition table before flashing.')
    for actual, spec in zip(package['images'], expected):
        for key in ('address', 'capacity'):
            wanted = spec.get(key)
            if isinstance(wanted, str):
                wanted = int(wanted, 0)
            if actual[key] != wanted:
                raise ValueError(f'Target layout mismatch for image {actual["index"]}: {key}')
        if spec.get('sha256') and actual['sha256'] != spec['sha256'].lower():
            raise ValueError('Unexpected image content hash.')


def require_file(path, label):
    if not path or not Path(path).is_file():
        raise ValueError(f'{label} must name an existing evidence file.')


def verify_usb_target(port, expected):
    """Enumerate only: do not open/reset the port to check its identity."""
    if not isinstance(expected, dict) or not (expected.get('usb_serial_number') or expected.get('usb_location')):
        raise ValueError('A USB serial number or physical USB location is required to distinguish the target.')
    try:
        from serial.tools import list_ports
    except ImportError as exc:
        raise ValueError('pyserial is required for flash identity enumeration; no port has been opened.') from exc
    matches = [p for p in list_ports.comports() if p.device.casefold() == port.casefold()]
    if len(matches) != 1:
        raise ValueError('Expected flash port is not uniquely present; re-enumerate download-mode ports.')
    found = matches[0]
    for key, attr in [('usb_serial_number', 'serial_number'), ('usb_location', 'location'),
                      ('usb_vid', 'vid'), ('usb_pid', 'pid')]:
        value = expected.get(key)
        if value is None:
            continue
        if key in ('usb_vid', 'usb_pid') and isinstance(value, str):
            value = int(value, 0)
        if getattr(found, attr, None) != value:
            raise ValueError(f'Target identity mismatch: {key}. No flashing started.')


def expand_command(section):
    raw = section.get('argv')
    if not isinstance(raw, list) or not raw or not all(isinstance(v, str) and v for v in raw):
        raise ValueError('argv must be a reviewed nonempty string array; no guessed command is supplied.')
    values = {'package': section.get('package_path', ''), 'port': section.get('port', '')}
    argv = [v.format_map(values) for v in raw]
    if any('\x00' in v or '\n' in v or '\r' in v for v in argv):
        raise ValueError('Command arguments cannot contain NUL or line breaks.')
    if Path(argv[0]).suffix.casefold() in ('.bat', '.cmd', '.ps1'):
        raise ValueError('Use an explicit reviewed interpreter argv, or the native make/tool executable.')
    name = Path(argv[0]).name.casefold()
    if name in ('cmd', 'cmd.exe'):
        if any(re.search(r'[&|<>%^!]', v) for v in argv[1:]):
            raise ValueError('cmd arguments contain shell expansion/control characters; use a native executable.')
    if name in ('powershell', 'powershell.exe', 'pwsh', 'pwsh.exe'):
        if not any(v.casefold() == '-file' for v in argv[1:]):
            raise ValueError('PowerShell runner accepts reviewed -File invocations, not command strings.')
    return argv


def command_hash(argv):
    return hashlib.sha256(json.dumps(argv, ensure_ascii=False, separators=(',', ':')).encode('utf-8')).hexdigest()


def prepare_run(profile, operation):
    section = profile.get(operation, {})
    cwd = Path(section.get('cwd') or '').resolve()
    if not section.get('cwd') or not cwd.is_dir():
        raise ValueError(f'{operation}.cwd must be an existing, explicit directory.')
    timeout = section.get('timeout_s')
    if not isinstance(timeout, (int, float)) or not 1 <= timeout <= 7200:
        raise ValueError('Set a bounded timeout_s between 1 and 7200 seconds.')
    pattern = section.get('success_regex')
    if pattern is not None:
        if not isinstance(pattern, str):
            raise ValueError('success_regex must be a string or null.')
        try:
            re.compile(pattern, re.MULTILINE)
        except re.error as exc:
            raise ValueError(f'Invalid success_regex: {exc}') from exc
    argv = expand_command(section)
    plan = {'operation': operation, 'board_id': profile.get('board_id'), 'cwd': str(cwd),
            'argv': argv, 'command_sha256': command_hash(argv), 'timeout_s': timeout}
    if operation == 'flash':
        if not profile.get('board_id') or not pattern:
            raise ValueError('Flashing requires board_id and a verified success_regex before execution.')
        if section.get('mode') not in ('application', 'full', 'resource'):
            raise ValueError('Select application/full/resource using verified tool documentation.')
        require_file(section.get('tool_path'), 'flash.tool_path')
        require_file(section.get('tool_help_evidence'), 'flash.tool_help_evidence')
        require_file(section.get('identity_evidence'), 'flash.identity_evidence')
        require_file(section.get('package_path'), 'flash.package_path')
        if digest(Path(section['tool_path'])) != str(section.get('tool_sha256', '')).lower():
            raise ValueError('Flash tool hash mismatch.')
        package = inspect_package(Path(section['package_path']))
        if package['sha256'] != str(section.get('package_sha256', '')).lower():
            raise ValueError('Flash package hash mismatch.')
        if Path(argv[0]).resolve() != Path(section['tool_path']).resolve():
            raise ValueError('Flash executable must equal flash.tool_path; review helper wrappers separately.')
        verify_layout(package, section.get('expected_images'))
        if not isinstance(section.get('erases_user_data'), bool):
            raise ValueError('Declare the verified erase behavior; unknown does not mean preserved.')
        if not section.get('port') or not section.get('target_identity'):
            raise ValueError('Flash port and target_identity are required.')
        plan.update({k: section[k] for k in ('port','target_identity','mode','erases_user_data','tool_sha256','package_sha256')})
        plan['package'] = package
    return plan, section


def execute(profile, operation, output, run=False, authorization=None):
    plan, section = prepare_run(profile, operation)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    save_json(output/'plan.json', {**plan, 'argv': display_argv(plan['argv'])})
    if not run:
        return {'status': 'planned_only', 'plan': str(output/'plan.json'), 'command_sha256': plan['command_sha256']}
    if operation == 'flash':
        if not authorization:
            raise ValueError('Execution requires an authorization record tied to this reviewed plan and user request.')
        auth = read_json(authorization)
        for key in ('operation','board_id','command_sha256','port','target_identity','mode','tool_sha256','package_sha256'):
            if auth.get(key) != plan.get(key):
                raise ValueError(f'Authorization record does not match plan: {key}')
        if not auth.get('user_request'):
            raise ValueError('Authorization record must cite the actual user instruction, not self-approval.')
        if plan['erases_user_data'] and auth.get('data_erasure_authorized') is not True:
            raise ValueError('This plan erases user data; that scope is not authorized in the record.')
        verify_usb_target(plan['port'], plan['target_identity'])
    env = os.environ.copy()
    prefix = section.get('path_prefix', [])
    if prefix:
        if not isinstance(prefix, list) or not all(Path(p).is_dir() for p in prefix):
            raise ValueError('path_prefix entries must be existing directories.')
        env['PATH'] = os.pathsep.join(prefix + [env.get('PATH', '')])
    start = time.monotonic()
    status, code = 'execution_failed', None
    try:
        proc = subprocess.Popen(plan['argv'], cwd=plan['cwd'], env=env, shell=False,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT,
                                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == 'nt' else 0,
                                start_new_session=os.name != 'nt')
        try:
            raw, _ = proc.communicate(timeout=plan['timeout_s'])
        except subprocess.TimeoutExpired:
            # Only terminate the process tree owned by this invocation. Device
            # state after a timed-out flash is unknown, not a successful rollback.
            try:
                if os.name == 'nt':
                    subprocess.run(['taskkill', '/PID', str(proc.pid), '/T', '/F'],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
                else:
                    os.killpg(proc.pid, signal.SIGKILL)
            except (OSError, subprocess.TimeoutExpired):
                # A missing/blocked tree-kill utility must not skip the owned
                # parent fallback. Descendants still require an external check.
                pass
            if proc.poll() is None:
                try:
                    proc.kill()
                except OSError:
                    pass
            try:
                proc.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                except OSError:
                    pass
            raise
        code = proc.returncode
        text = raw.decode('utf-8', errors='replace').replace('\r\n', '\n').replace('\r', '\n')
        ok = code == 0
        if section.get('success_regex'):
            ok = ok and re.search(section['success_regex'], text, re.MULTILINE) is not None
        elif operation == 'flash':
            ok = False  # no invented vendor-specific completion message
        if ok:
            status = 'built_not_validated' if operation == 'build' else 'flashed_not_verified'
    except subprocess.TimeoutExpired as exc:
        text = (exc.stdout or b'').decode('utf-8', errors='replace')
        status = 'timeout_requires_process_and_port_check'
    except OSError as exc:
        text = str(exc)
    (output/'tool.log').write_text(redact(text).replace('\r\n','\n').replace('\r','\n'), encoding='utf-8', newline='\n')
    result = {'status': status, 'exit_code': code, 'elapsed_s': time.monotonic()-start,
              'finished_utc': utc_now(), 'command_sha256': plan['command_sha256'],
              'log': str(output/'tool.log'), 'post_flash_boot_and_feature_validation': 'not_tested'}
    save_json(output/'result.json', result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    inspect = commands.add_parser('inspect-package')
    inspect.add_argument('package', type=Path)
    inspect.add_argument('--output', type=Path)
    snap = commands.add_parser('snapshot')
    snap.add_argument('--profile', required=True, type=Path)
    snap.add_argument('--output', required=True, type=Path)
    run = commands.add_parser('run')
    run.add_argument('operation', choices=('build','flash'))
    run.add_argument('--profile', required=True, type=Path)
    run.add_argument('--output', required=True, type=Path)
    run.add_argument('--execute', action='store_true')
    run.add_argument('--authorization', type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == 'inspect-package':
            result = inspect_package(args.package)
            if args.output:
                save_json(args.output, result)
        elif args.command == 'snapshot':
            profile = read_json(args.profile)
            root = Path(profile.get('project_root') or '').resolve()
            if not profile.get('project_root') or not root.is_dir():
                raise ValueError('Set project_root before taking a snapshot.')
            result = {'recorded_utc':utc_now(), 'profile_sha256':digest(args.profile),
                      'board_id':profile.get('board_id'), 'git_commit':git_text(root,'rev-parse','HEAD'),
                      'git_status':git_text(root,'status','--porcelain=v1'), 'files':[]}
            for name in profile.get('artifacts', []):
                p = Path(name)
                result['files'].append({'path':str(p), 'sha256':digest(p) if p.is_file() else None})
            save_json(args.output, result)
            result = {'status': 'snapshot_saved', 'artifacts': len(result['files']),
                      'git_status_available': result['git_status'] is not None}
        else:
            result = execute(read_json(args.profile), args.operation, args.output,
                             args.execute, args.authorization)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.command == 'run' and args.execute and result['status'] not in ('built_not_validated','flashed_not_verified'):
            return 1
        return 0
    except (ValueError, OSError, KeyError, struct.error, UnicodeError, json.JSONDecodeError) as exc:
        print(json.dumps({'status':'blocked','reason':str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
