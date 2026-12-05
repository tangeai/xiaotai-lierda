"""One fixed vendor AT boot entry followed by an already reviewed APP-only plan.

Default is validation/dry-run: no serial port is opened and no AT is sent.
Logs go beside the validated plan workspace, outside the SDK and skill.
"""
from __future__ import annotations
import argparse
from datetime import datetime, timezone
import importlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

sys.dont_write_bytecode = True
AT_COMMAND = 'AT+ECRST=delay,599'
AT_WIRE = AT_COMMAND.encode('ascii') + b'\r\n'
VERSION_WIRE = b'AT+CGMR\r\n'
# The runtime base prefix and the application's reported SDK version are
# preliminary checks. The download helper verifies the installed base bytes.
F9_NATIVE_VERSION = re.compile(r'F9D_D_V0101-V?1\.7\.0(?:_appV[-A-Za-z0-9._+]{1,128})?')
F6_NATIVE_VERSION = re.compile(r'F6D_D_V0101-V?1\.7\.0(?:_appV[-A-Za-z0-9._+]{1,128})?')
RUNTIME_VID = 0x3505
DOWNLOAD_VID, DOWNLOAD_PID = 0x17D1, 0x0001
SKILL_ROOT = Path(__file__).resolve().parents[1]

def stamp():
    return datetime.now(timezone.utc).isoformat()

def load_helper(skill_root):
    scripts = skill_root.resolve() / 'scripts'
    expected = scripts / 'flash_windows.py'
    if not expected.is_file():
        raise ValueError('Skill flash_windows.py not found')
    sys.path.insert(0, str(scripts))
    helper = importlib.import_module('flash_windows')
    if Path(helper.__file__).resolve() != expected:
        raise ValueError('Unexpected flash helper import path')
    return helper

def mode_guard(plan, number=int):
    identity = plan.get('target_identity') or {}
    location = identity.get('usb_location')
    if not isinstance(location, str) or not location.strip():
        raise ValueError('Auto entry requires the reviewed physical USB location')
    if number(identity.get('usb_vid', -1)) != DOWNLOAD_VID or number(identity.get('usb_pid', -1)) != DOWNLOAD_PID:
        raise ValueError('Plan must bind the verified QDLoader VID17D1/PID0001, not runtime USB')
    if not re.fullmatch(r'COM[1-9][0-9]{0,3}', plan.get('port', ''), re.I):
        raise ValueError('Plan has no explicit download COM port')
    return location

def output_guard(plan, profile, skill_root, output_dir):
    """Use only the validated workspace's task parent; never its prepared inputs."""
    work = Path(plan['work_dir']).resolve()
    output = Path(output_dir).resolve()
    task = work.parent
    if task not in output.parents:
        raise ValueError('Output must be a new directory below the validated plan task parent')
    if output == work or work in output.parents:
        raise ValueError('Output cannot change the prepared plan workspace or vendor files')
    protected = [Path(skill_root).resolve(), Path(plan['tool_dir']).resolve()]
    for value in (profile.get('project_root'), (profile.get('sdk') or {}).get('root')):
        if value:
            protected.append(Path(value).resolve())
    for root in protected:
        if output == root or root in output.parents or work == root or root in work.parents:
            raise ValueError('Plan workspace and output must stay outside skill, SDK and vendor directories')
    return task

def scoped_ports(ports, location):
    return [p for p in ports if p.get('usb_location') == location]

def runtime_at(ports, location):
    found = [p for p in scoped_ports(ports, location)
             if p.get('usb_vid') == RUNTIME_VID
             and 'lierda at port' in (p.get('description') or '').casefold()]
    if len(found) != 1:
        raise ValueError('Expected one runtime Lierda AT interface at the reviewed USB location')
    return found[0]

def observed_download(ports, plan, location):
    found = [p for p in scoped_ports(ports, location)
             if p.get('usb_vid') == DOWNLOAD_VID and p.get('usb_pid') == DOWNLOAD_PID]
    if not found:
        return None
    if len(found) != 1:
        raise ValueError('Ambiguous QDLoader interfaces at the reviewed USB location')
    port = found[0]
    if not re.fullmatch(r'COM[1-9][0-9]{0,3}', port.get('port') or '', re.I):
        raise ValueError('Observed download interface has no valid Windows COM name')
    if plan is not None and port['port'].casefold() != plan['port'].casefold():
        raise ValueError('Observed download COM differs from plan; stop and prepare a new plan: ' + port['port'])
    if 'qdloader' not in (port.get('description') or '').casefold():
        raise ValueError('Expected QDLoader description was not observed')
    return port

def at_lines(raw):
    lines = raw.decode('ascii', 'replace').splitlines()
    return [line.strip()[:160] for line in lines if line.strip() == AT_COMMAND
            or line.strip() in ('OK', 'ERROR')
            or re.match(r'^\+(?:CME|CMS) ERROR', line.strip(), re.I)][:20]

def at_error(raw):
    # Stop decisions use the complete bounded input, not the 20-line log view.
    return any(line.strip() == 'ERROR' or re.match(r'^\+(?:CME|CMS) ERROR', line.strip(), re.I)
               for line in raw.decode('ascii', 'replace').splitlines())

def runtime_connection(fw, target, location):
    import serial

    identity = {'usb_location': location, 'usb_vid': RUNTIME_VID}
    fw.check_target(target['port'], identity)
    port = serial.Serial(port=None, baudrate=115200, bytesize=serial.EIGHTBITS,
                         parity=serial.PARITY_NONE, stopbits=serial.STOPBITS_ONE,
                         timeout=.1, write_timeout=1, xonxoff=False,
                         rtscts=False, dsrdtr=False)
    port.dtr = False
    port.rts = False
    port.port = target['port']
    return port, identity


def query_version(port, pattern):
    """Only a complete response to CGMR may authorize the reset step."""
    port.reset_input_buffer()
    if port.write(VERSION_WIRE) != len(VERSION_WIRE):
        raise ValueError('Incomplete version query; runtime target unverified')
    raw = bytearray()
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        raw.extend(port.read(512))
        if len(raw) > 4096 or at_error(raw):
            raise ValueError('Version query failed; runtime target unverified')
        # Consume complete lines only, ignoring unrelated modem indications.
        lines = [line.strip() for line in bytes(raw).split(b'\n')[:-1]]
        if b'OK' not in lines:
            continue
        versions = [line[6:].strip() for line in lines[:lines.index(b'OK')]
                    if line.startswith(b'+CGMR:')]
        if len(versions) == 1:
            value = versions[0].decode('ascii', 'replace')
            if pattern.fullmatch(value):
                return value
        raise ValueError('Unexpected runtime base or SDK; check the selected board and 1.7.0 layout')
    raise TimeoutError('No complete CGMR version and OK within 3s; runtime target unverified')


def read_version(fw, location, pattern):
    """Read-only identity check on the unique runtime AT interface at location."""
    if not isinstance(location, str) or not location.strip():
        raise ValueError('A physical USB location is required')
    target = runtime_at(fw.list_ports(), location)
    port, identity = runtime_connection(fw, target, location)
    try:
        port.open()
        fw.check_target(target['port'], identity)
        return query_version(port, pattern)
    finally:
        port.close()


def read_f9_version(fw, location):
    return read_version(fw, location, F9_NATIVE_VERSION)


def enter_f9_download(fw, location, record):
    """After preflight and user authorization, enter from a verified F9 runtime."""
    return enter_download(fw, None, location, record, f9=True)


def enter_download(fw, plan, location, record, *, f9=False, version_pattern=None):
    """Perform a single reset and require the reviewed location and QDLoader identity."""
    pattern = version_pattern or (F9_NATIVE_VERSION if f9 else None)
    if not isinstance(location, str) or not location.strip() or (plan is None and pattern is None):
        raise ValueError('Missing a reviewed target or runtime location')
    record.setdefault('serial_ports_opened', 0)
    record.setdefault('at_commands_sent', 0)
    record.setdefault('at_write_attempts', 0)
    before = fw.list_ports()
    record['usb_before'] = scoped_ports(before, location)
    already = observed_download(before, plan, location)
    if already is not None:
        if plan is None or f9:
            raise ValueError('This auto-entry starts in runtime mode for version confirmation; no reset sent')
        fw.check_target(plan['port'], plan['target_identity'])
        record['entry_source'] = 'already in exact reviewed download mode; no AT sent'
        record['usb_download'] = already
        return already
    target = runtime_at(before, location)
    record['runtime_at'] = target
    port, runtime_identity = runtime_connection(fw, target, location)
    import serial
    raw = bytearray()
    sent_at = None
    try:
        port.open()  # Windows exclusive-open failure is a stop; never steal it.
        record['serial_ports_opened'] += 1
        fw.check_target(target['port'], runtime_identity)
        if pattern is not None:
            record['runtime_version'] = query_version(port, pattern)
            fw.check_target(target['port'], runtime_identity)
        port.reset_input_buffer()
        record['at_attempted_utc'] = stamp()
        record['at_write_attempts'] = 1
        count = port.write(AT_WIRE)
        record['at_written_bytes'] = count
        if count != len(AT_WIRE):
            raise ValueError('AT write was not complete; no retry or flash is allowed')
        record['at_commands_sent'] = 1
        sent_at = time.monotonic()
        # Pyserial write has a bounded overlapped completion. Do not use an
        # unbounded flush loop while the USB interface is disappearing.
        while time.monotonic() - sent_at < 2:
            try:
                chunk = port.read(512)
            except (OSError, serial.SerialException) as exc:
                record['post_write_read_exception'] = str(exc)
                break  # USB detach after complete write may be expected.
            raw.extend(chunk)
            if len(raw) > 4096:
                del raw[:-4096]
            reply = at_lines(raw)
            record['at_reply_lines'] = reply
            if at_error(raw):
                raise ValueError('AT explicitly returned ERROR; no flash is allowed')
            seen = observed_download(fw.list_ports(), plan, location)
            if seen is not None:
                break
    finally:
        record['at_rx_bytes'] = len(raw)
        record['at_reply_lines'] = at_lines(raw)
        try:
            port.close()
        except OSError as exc:
            record['serial_close_exception'] = str(exc)
    if sent_at is None:
        raise ValueError('No complete AT write was confirmed')
    deadline = sent_at + 12
    while time.monotonic() < deadline:
        ports = fw.list_ports()
        record['usb_after'] = scoped_ports(ports, location)
        seen = observed_download(ports, plan, location)
        if seen is not None:
            identity = plan['target_identity'] if plan is not None else {
                'usb_vid': DOWNLOAD_VID, 'usb_pid': DOWNLOAD_PID, 'usb_location': location}
            fw.check_target(seen['port'], identity)
            record['entry_source'] = 'fixed vendor AT command; exact same-location QDLoader observed'
            record['usb_download'] = seen
            record['download_observed_utc'] = stamp()
            record['entry_elapsed_seconds'] = time.monotonic() - sent_at
            return seen
        time.sleep(.1)
    raise TimeoutError('No exact reviewed QDLoader target within 12s after one AT command; stopped')

def run_existing(fw, args, record):
    argv = [sys.executable, '-B', str(args.skill_root / 'scripts' / 'flash_windows.py'), 'run',
            '--plan', str(args.plan), '--authorization', str(args.authorization), '--execute']
    record['flash_argv'] = argv
    log_path = args.output_dir / 'existing-flash-helper.log'
    record['flash_log'] = str(log_path)
    proc = None
    try:
        with log_path.open('xb') as log:
            proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log,
                                    stderr=subprocess.STDOUT,
                                    creationflags=(subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP)
                                    if os.name == 'nt' else 0)
            # Include bounded readbacks of the base, app header and new app.
            code = proc.wait(timeout=1200)
    except BaseException:
        if proc is not None and proc.poll() is None:
            if os.name == 'nt':
                subprocess.run(['taskkill', '/PID', str(proc.pid), '/T', '/F'],
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW,
                               timeout=15, check=False)
            else:
                proc.kill()
        raise
    record['flash_exit_code'] = code
    plan = fw.boardctl.read_json(args.plan)
    result_path = Path(plan['work_dir']) / 'execution' / 'result.json'
    if result_path.is_file():
        record['existing_helper_result'] = fw.boardctl.read_json(result_path)
    record['status'] = ('flashed_not_verified' if code == 0 and
                        record.get('existing_helper_result', {}).get('status') == 'flashed_not_verified'
                        else 'existing_flash_helper_failed')
    return 0 if record['status'] == 'flashed_not_verified' else 1

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan', required=True, type=Path)
    parser.add_argument('--authorization', required=True, type=Path)
    parser.add_argument('--skill-root', type=Path, default=SKILL_ROOT)
    parser.add_argument('--output-dir', required=True, type=Path)
    parser.add_argument('--execute', action='store_true')
    args = parser.parse_args()
    args.plan = args.plan.resolve()
    args.authorization = args.authorization.resolve()
    args.skill_root = args.skill_root.resolve()
    args.output_dir = args.output_dir.resolve()
    record = {'operation': 'vendor_auto_entry_then_reviewed_application_flash', 'started_utc': stamp(),
              'execute': args.execute, 'at_commands_sent': 0, 'at_write_attempts': 0,
              'serial_ports_opened': 0, 'at_command': AT_COMMAND, 'wire_terminator_hex': '0d0a',
              'AT_source': 'Vendor application-download procedure; references/06-windows-portable-flash.md',
              'plan': str(args.plan), 'authorization': str(args.authorization)}
    created = False
    code = 2
    try:
        fw = load_helper(args.skill_root)
        plan = fw.boardctl.read_json(args.plan)
        authorization = fw.boardctl.read_json(args.authorization)
        profile = fw.validate_plan(plan)
        fw.validate_authorization(authorization, plan)
        location = mode_guard(plan, fw.number)
        task = output_guard(plan, profile, args.skill_root, args.output_dir)
        args.output_dir.mkdir(parents=True, exist_ok=False)
        created = True
        record.update({'plan_sha256': plan['plan_sha256'], 'board_id': plan['board_id'],
                       'task_directory': str(task), 'output_directory': str(args.output_dir),
                       'download_port': plan['port'], 'target_identity': plan['target_identity'],
                       'application': plan['application'], 'image_selection': plan['image_selection'],
                       'package_sha256': plan['package_sha256']})
        execution_exists = (Path(plan['work_dir']) / 'execution').exists()
        record['execution_directory_already_exists'] = execution_exists
        if not args.execute:
            record.update({'status': 'validated_dry_run', 'device_accessed': False,
                           'would_refuse_execution': execution_exists,
                           'note': 'No COM open, AT, reset, probe or flash; an execution needs a fresh plan work directory'})
            code = 0
        else:
            if os.name != 'nt':
                raise ValueError('Automatic entry and vendor flashing are Windows-only')
            if execution_exists:
                raise ValueError('This plan already has an execution directory; prepare a fresh plan before AT')
            f9 = (profile.get('target') or {}).get('modem') == 'NT26F9D0'
            pattern = F9_NATIVE_VERSION if f9 else F6_NATIVE_VERSION
            enter_download(fw, plan, location, record, f9=f9, version_pattern=pattern)
            code = run_existing(fw, args, record)
    except (Exception, KeyboardInterrupt) as exc:
        record['status'] = 'stopped'
        record['error'] = str(exc) or type(exc).__name__
        record['flash_state'] = ('inspect_existing_helper_result_if_started' if record.get('flash_argv')
                                 else 'no_application_erase_or_burn_started_by_wrapper')
    finally:
        record['finished_utc'] = stamp()
        if created:
            (args.output_dir / 'result.json').write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(record, ensure_ascii=True, indent=2))
    return code

if __name__ == '__main__':
    raise SystemExit(main())
