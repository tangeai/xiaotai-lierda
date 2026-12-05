#!/usr/bin/env python3
"""Windows application-only flashing with a user-supplied, pinned vendor CLI.

prepare performs offline pkg2img only. run is a reviewed plan by default;
--execute additionally requires a record of the user's existing authorization.
Selects the audited 1.7.0 layout by modem and base package.
"""
from __future__ import annotations

import argparse
import configparser
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import signal
import stat
import struct
import subprocess
import sys
from dataclasses import dataclass
import time
import zipfile

sys.dont_write_bytecode = True
import boardctl
import auto_enter_flash
from log_privacy import port_overview

SKILL_ROOT = Path(__file__).resolve().parents[1]
VENDOR_ROOT = SKILL_ROOT / 'assets' / 'vendor'
MANIFEST = VENDOR_ROOT / 'manifest.json'


@dataclass(frozen=True)
class BoardLayout:
    modem: str
    modempkg: str
    product: str
    base_ini: str
    images: tuple
    application: dict
    base_hashes: tuple
    filesystem: tuple
    variant: str | None


def load_layout(modem, modempkg, family, variant=None):
    stem = modempkg.lower() + ('-' + variant if variant else '')
    name = stem + '-sdk-1.7.0.json'
    data = boardctl.read_json(SKILL_ROOT / 'assets' / 'flash-layouts' / name)
    target = data['target']
    if (target['modem'], target['modempkg']) != (modem, modempkg):
        raise ValueError('Installed layout has an inconsistent target: ' + name)
    images = data['expected_images']
    app = {key: int(value, 0) for key, value in data['application'].items()}
    fs = data['user_data']
    base_ini = f'product_sets/ec718m_products/{family}/base_config_files/config_{family}_prd_usb.baseini'
    return BoardLayout(modem, modempkg, target['productname'], base_ini,
                       tuple((int(row['address'], 0), int(row['capacity'], 0)) for row in images),
                       app, tuple(row['sha256'] for row in images[:3]),
                       (int(fs['fs_physical_start'], 0), int(fs['fs_bytes'], 0)), variant)


F6 = load_layout('NT26F6D0', 'F6D_D', 'ec718pm')
F6_PRO = load_layout('NT26F6D0', 'F6D_D', 'ec718pm', 'pro')
F9 = load_layout('NT26F9D0', 'F9D_D', 'ec718hm')
# Compatibility names for clients of the original F6 profile.
PRODUCT, BASE_INI, LAYOUT, APPLICATION, BASE_SHA256 = (
    F6.product, F6.base_ini, F6.images, F6.application, F6.base_hashes)


def board_layout(target):
    for board in (F6, F6_PRO, F9):
        if (target.get('modem'), target.get('modempkg'), target.get('variant')) == (
                board.modem, board.modempkg, board.variant):
            return board
    raise ValueError('Expected a verified NT26F6D0/F6D_D or NT26F9D0/F9D_D target.')


def plan_layout(plan):
    # Old plans predate the target key and can describe only the F6 layout.
    board = board_layout(plan['target']) if 'target' in plan else F6
    if plan.get('application') != board.application:
        raise ValueError('Plan application range differs from its pinned board layout.')
    return board


SUCCESS = {
    'pkg2img': r'\bpkg2img success\b',
    'probe': r'(?s)LPCSyncDetect:\s*success.*Burn OK!',
    'erase': r'\bflasherase finish\b',
    'burn': r"Burnbatch OK, imglist \['pkgflx0'\]",
    'reset': r'\bsysreset finish\b',
}


FLASH_READ_BLOCK_BYTES = 64 * 1024
READ_STAGES = ('read_bl', 'read_ap', 'read_cp', 'read_header', 'verify_app')
READ_SUCCESS = r'\bmemread finish\b'


def success_markers(board):
    return {**SUCCESS, **dict.fromkeys(READ_STAGES, READ_SUCCESS)}


def timeouts(board):
    return {'probe': 60, 'erase': 60, 'burn': 120, 'reset': 30, **dict.fromkeys(READ_STAGES, 180)}


def number(value):
    if isinstance(value, bool):
        raise ValueError('A boolean is not an address or size.')
    return int(value, 0) if isinstance(value, str) else int(value)


def file_hash(path):
    return boardctl.digest(Path(path))


def object_hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                    separators=(',', ':')).encode('utf-8')).hexdigest()


def confined(root, relative):
    if not isinstance(relative, str) or not relative or '\\' in relative or ':' in relative:
        raise ValueError('Invalid archive-relative path.')
    part = PurePosixPath(relative)
    if part.is_absolute() or '..' in part.parts or not part.parts:
        raise ValueError('Archive path escapes its root.')
    result = root.joinpath(*part.parts).resolve()
    if result == root.resolve() or root.resolve() not in result.parents:
        raise ValueError('Archive path escapes its root.')
    return result


def tool_manifest(board, executable):
    legacy = boardctl.read_json(MANIFEST)
    executable_hash = file_hash(executable)
    if executable_hash == legacy['vendor_tool']['executable_sha256']:
        return legacy
    alternate = boardctl.read_json(VENDOR_ROOT / 'manifest-f9-4.1.23.json')
    if executable_hash == alternate['vendor_tool']['executable_sha256']:
        return alternate
    raise ValueError('CLI does not match a supported vendor tool release.')


def verify_bundle(manifest_path, archive, base_ini=BASE_INI):
    manifest_path = Path(manifest_path).resolve()
    manifest = boardctl.read_json(manifest_path)
    bundle = manifest['bundle']
    archive = Path(archive).resolve(strict=True)
    if archive.stat().st_size != bundle['bytes'] or file_hash(archive) != bundle['sha256'].lower():
        raise ValueError('Vendor archive hash/size mismatch.')
    records = manifest['files']
    if not records or len(records) > 2000:
        raise ValueError('Invalid vendor manifest file count.')
    expected = {}
    for record in records:
        confined(Path('vendor-manifest-check').resolve(), record['path'])
        if record['path'] in expected or record['bytes'] < 0:
            raise ValueError('Duplicate or invalid vendor manifest entry.')
        if not re.fullmatch(r'[a-fA-F0-9]{64}', record['sha256']):
            raise ValueError('Invalid vendor manifest digest.')
        expected[record['path']] = record
    with zipfile.ZipFile(archive) as zf:
        infos = [entry for entry in zf.infolist() if not entry.is_dir()]
        if len(infos) != len(expected) or len({x.filename for x in infos}) != len(infos):
            raise ValueError('Archive entries do not exactly match the vendor manifest.')
        if sum(x.file_size for x in infos) > 128 * 1024 * 1024:
            raise ValueError('Vendor archive exceeds the extraction bound.')
        for entry in zf.infolist():
            confined(Path('vendor-archive-check').resolve(), entry.filename.rstrip('/'))
            if stat.S_ISLNK(entry.external_attr >> 16):
                raise ValueError('Symlinks are not accepted in the vendor bundle.')
        for entry in infos:
            spec = expected.get(entry.filename)
            if spec is None or entry.file_size != spec['bytes']:
                raise ValueError('Unexpected archive entry or size.')
            if hashlib.sha256(zf.read(entry)).hexdigest() != spec['sha256'].lower():
                raise ValueError('Vendor file digest mismatch: ' + entry.filename)
    for name in ('FlashToolCLI.exe', 'fcelf.exe', 'PrMgrCfg.json', 'logging.conf', base_ini):
        if name not in expected:
            raise ValueError('Required vendor resource missing: ' + name)
    return manifest, archive


def runtime_records(manifest):
    return (record for record in manifest['files']
            if record['role'] in ('runtime', 'vendor_product_resource'))


def extract_bundle(manifest, archive, destination):
    destination.mkdir(parents=True, exist_ok=False)
    with zipfile.ZipFile(archive) as zf:
        for record in runtime_records(manifest):
            target = confined(destination, record['path'])
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(record['path']) as src, target.open('xb') as out:
                shutil.copyfileobj(src, out)
    verify_vendor_files(manifest, destination)


def verify_vendor_files(manifest, root):
    for record in runtime_records(manifest):
        path = confined(root, record['path'])
        if path.is_symlink() or not path.is_file() or path.stat().st_size != record['bytes']:
            raise ValueError('Vendor resource missing/replaced: ' + record['path'])
        if file_hash(path) != record['sha256'].lower():
            raise ValueError('Vendor resource changed: ' + record['path'])


def stage_tool_directory(manifest, source, destination):
    source = Path(source).resolve(strict=True)
    if not source.is_dir() or source in destination.resolve().parents:
        raise ValueError('Use a vendor CLI directory separate from the task directory.')
    verify_vendor_files(manifest, source)
    destination.mkdir(parents=True, exist_ok=False)
    for record in runtime_records(manifest):
        target = confined(destination, record['path'])
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(confined(source, record['path']), target)
    verify_vendor_files(manifest, destination)


def validate_profile(profile, package):
    target = profile.get('target', {})
    board = board_layout(target)
    if target.get('productname', board.product) != board.product:
        raise ValueError('Profile selects a different vendor product than the reviewed layout.')
    if profile.get('sdk', {}).get('version') not in (None, '1.7.0'):
        raise ValueError('Profile SDK differs from the audited 1.7.0 release.')
    if not profile.get('board_id'):
        raise ValueError('Set board_id from the actual target board.')
    flash = profile.get('flash', {})
    expected = flash.get('expected_images')
    if not expected or len(expected) != 4:
        raise ValueError('A standard BL/AP/CP/application package and four expected_images are required. APP_ONLY cannot pass vendor pkg2img.')
    for index, (item, known) in enumerate(zip(expected, board.images)):
        if (number(item['address']), number(item['capacity'])) != known:
            raise ValueError('Profile differs from the independently verified board partition layout.')
        if index < 3 and not re.fullmatch(r'[a-fA-F0-9]{64}', str(item.get('sha256', ''))):
            raise ValueError('Record each base-image SHA256 from the matching vendor base package, not from the candidate package itself.')
        if index < 3 and item['sha256'].lower() != board.base_hashes[index]:
            raise ValueError('This helper has only audited the pinned SDK 1.7.0 base images; re-audit another base rather than changing the profile to bypass it.')
    boardctl.verify_layout(package, expected)
    if flash.get('package_sha256') and flash['package_sha256'].lower() != package['sha256']:
        raise ValueError('Candidate package differs from flash.package_sha256.')
    application = flash.get('application', {})
    for name, known in board.application.items():
        if name not in application or number(application[name]) != known:
            raise ValueError('Set flash.application.' + name + ' from the target partition evidence.')
    if not (target.get('partition_evidence') or flash.get('partition_evidence')):
        raise ValueError('Set target.partition_evidence (or flash.partition_evidence) to the board/base partition source.')
    port = flash.get('port')
    if port is not None and not re.fullmatch(r'COM[1-9][0-9]{0,3}', port, re.IGNORECASE):
        raise ValueError('flash.port must be an explicitly selected COM port or null for offline preparation.')
    identity = flash.get('target_identity')
    if port and (not isinstance(identity, dict) or not (identity.get('usb_location') or identity.get('usb_serial_number')) or identity.get('usb_vid') is None):
        raise ValueError('A selected port requires USB VID plus physical location or USB serial evidence.')
    return flash


def list_ports():
    try:
        from serial.tools import list_ports as provider
    except ImportError as exc:
        raise ValueError('Port enumeration requires pyserial in the selected Python environment; no port was opened.') from exc
    return [{'port': p.device, 'description': p.description, 'usb_vid': p.vid,
             'usb_pid': p.pid, 'usb_serial_number': p.serial_number,
             'usb_location': p.location, 'hwid': p.hwid} for p in provider.comports()]


def check_target(port, identity):
    if not port or not isinstance(identity, dict) or identity.get('usb_vid') is None or not (identity.get('usb_location') or identity.get('usb_serial_number')):
        raise ValueError('Select and document the real download-mode COM port and USB identity before execution.')
    matches = [p for p in list_ports() if p['port'].casefold() == port.casefold()]
    if len(matches) != 1:
        raise ValueError('Selected port is not uniquely present. Re-enumerate download-mode ports; no automatic COM guessing is performed.')
    for key in ('usb_vid', 'usb_pid', 'usb_location', 'usb_serial_number'):
        wanted = identity.get(key)
        if wanted is not None:
            wanted = number(wanted) if key in ('usb_vid', 'usb_pid') else wanted
            if matches[0].get(key) != wanted:
                raise ValueError('USB target mismatch: ' + key)
    return matches[0]


def check_plan_target(plan, board):
    if not plan.get('port'):
        raise ValueError('Select the actual download-mode COM port before execution.')
    location = auto_enter_flash.mode_guard(plan, number)
    found = auto_enter_flash.observed_download(list_ports(), plan, location)
    if found is None:
        raise ValueError('No QDLoader at the selected USB location.')
    serial = plan['target_identity'].get('usb_serial_number')
    if serial is not None and serial != found.get('usb_serial_number'):
        raise ValueError('QDLoader serial number differs from the selected target.')
    return found


def redact_log(text):
    text = boardctl.redact(text)
    text = re.sub(r'(?im)^.*(?:IMEI|ICCID|UUID|CHIP.?UID|CHIP.?ID)\s*[:=].*$', '[REDACTED_DEVICE_IDENTIFIER]', text)
    return re.sub(r'(?im)(\bdata:\s*)[0-9a-f]{24,}', r'\1[REDACTED_DATA]', text)


def run_stage(argv, cwd, stage, log_dir, timeout):
    log_dir.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    proc = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            creationflags=(subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW) if os.name == 'nt' else 0,
                            start_new_session=os.name != 'nt')
    timed_out = False
    try:
        raw, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        try:
            if os.name == 'nt':
                subprocess.run(['taskkill', '/PID', str(proc.pid), '/T', '/F'],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
            else:
                os.killpg(proc.pid, signal.SIGKILL)
        except (OSError, subprocess.SubprocessError):
            pass
        if proc.poll() is None:
            proc.kill()
        try:
            raw, _ = proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            raw = exc.output or b''
    text = raw.decode('utf-8', errors='replace').replace('\r\n', '\n').replace('\r', '\n')
    log_file = log_dir / (stage + '.log')
    log_file.write_text(redact_log(text), encoding='utf-8')
    marker = READ_SUCCESS if stage in READ_STAGES else SUCCESS[stage]
    ok = not timed_out and proc.returncode == 0 and re.search(marker, text) is not None
    record = {'stage': stage, 'argv': argv, 'exit_code': proc.returncode,
              'elapsed_s': time.monotonic() - started, 'timeout': timed_out,
              'success': ok, 'log': str(log_file)}
    boardctl.save_json(log_dir / (stage + '.json'), record)
    if not ok:
        raise StageFailure(record)
    return record


class StageFailure(RuntimeError):
    def __init__(self, record):
        self.record = record
        super().__init__('Vendor stage failed: ' + record['stage'] + '; see ' + record['log'])


def read_ini(path):
    config = configparser.ConfigParser(interpolation=None, strict=False)
    config.read_string(path.read_text(encoding='utf-8-sig'))
    return config


def assert_private_config_target(config, selected_port):
    """The generated task config must not select the factory COM example."""
    if config['config'].get('line_0_com', '').casefold() != selected_port.casefold():
        raise ValueError('Vendor configuration reverted to another COM port; stop before device access.')
    if config['config'].get('line_0_snd_ass_com', '').casefold() != 'com65535':
        raise ValueError('Vendor configuration contains an unreviewed auxiliary COM port.')


def pin_private_config(path, selected_port):
    """Pin only task-owned generated COM fields; leave vendor metadata intact."""
    config = read_ini(path)
    config['config']['line_0_com'] = selected_port
    config['config']['line_0_snd_ass_com'] = 'COM65535'
    assert_private_config_target(config, selected_port)
    with path.open('w', encoding='ascii', newline='\n') as stream:
        config.write(stream)


def unselected_reference_warnings(config):
    # The vendor's baseini refers to an RF table absent even in its original
    # installation. Do not copy another board's table or alter the vendor RG
    # state machine to hide it. Only pkgflx0 is ever selected by commands().
    return [{'section': section, 'filepath': config[section].get('filepath', ''),
             'selected_for_download': False,
             'note': 'Vendor reference entry; application download selects only pkgflx0. Do not supply another board RF table to silence a warning.'}
            for section in config.sections() if re.fullmatch(r'flexfile\d+', section, re.IGNORECASE)]


def prepare(package_path, profile_path, work_dir, *, tool_dir=None, tool_archive=None):
    if os.name != 'nt':
        raise ValueError('Offline vendor pkg2img and flashing require Windows.')
    profile = boardctl.read_json(profile_path)
    package_path = Path(package_path).resolve()
    package = boardctl.inspect_package(package_path)
    flash = validate_profile(profile, package)
    board = board_layout(profile['target'])
    if (tool_dir is None) == (tool_archive is None):
        raise ValueError('Provide one verified tool directory or archive.')
    work = Path(work_dir).resolve()
    if work == SKILL_ROOT or SKILL_ROOT in work.parents or work.parent == work:
        raise ValueError('Use a new task directory outside the installed skill.')
    try:
        str(work).encode('ascii')
    except UnicodeEncodeError as exc:
        raise ValueError('This vendor CLI requires a short ASCII task path for generated configuration.') from exc
    work.mkdir(parents=True, exist_ok=False)
    tools = work / 'vendor-tool'
    if tool_dir is not None:
        manifest = tool_manifest(board, Path(tool_dir) / 'FlashToolCLI.exe')
        stage_tool_directory(manifest, tool_dir, tools)
    else:
        manifest, archive = verify_bundle(MANIFEST, tool_archive, board.base_ini)
        extract_bundle(manifest, archive, tools)
    inputs = work / 'input'
    inputs.mkdir()
    staged_package = inputs / 'firmware.binpkg'
    shutil.copyfile(package_path, staged_package)
    boardctl.save_json(work / 'profile.json', profile)
    boardctl.save_json(work / 'vendor-manifest.json', manifest)
    template = (tools / board.base_ini).read_text(encoding='ascii')
    selected_port = flash.get('port') or 'COM65535'
    template = re.sub(r'(?im)^line_0_com\s*=.*$', 'line_0_com = ' + selected_port, template)
    template = re.sub(r'(?im)^line_0_snd_ass_com\s*=.*$', 'line_0_snd_ass_com = COM65535', template)
    settings = ['[package_info]', 'pkgflag = 1', 'pkg_extract_exe = .\\fcelf.exe',
                'pkg_bins_regen_targetdir = .\\pkgimg_gen',
                'arg_pkg_path_val = ' + str(staged_package),
                'pkg_inicfg_regened_state = initial_no_change', 'backward_cfg_restore_en = 1',
                'select_product_support = 1', 'old_package_defined_product = EC618_OLDPKG_DEFAULT',
                'selected_product = ' + board.product, 'selected_base_inicfg_type = usb',
                'selected_base_inicfg_rec = @hash:', 'selected_xpk_prmgrcfg_rec = @hash:@SelPrd:']
    config_path = tools / 'config_application_usb.ini'
    config_path.write_text(template + '\n' + '\n'.join(settings) + '\n', encoding='ascii')
    executable = tools / 'FlashToolCLI.exe'
    stage = run_stage([str(executable), '--cfgfile', config_path.name, 'pkg2img'],
                      tools, 'pkg2img', work / 'logs', 60)
    # pkg2img may regenerate from the immutable baseini and restore its COM9.
    # Preserve that first output, then pin the generated task copy and prove
    # that another offline native parse retains this task's chosen port.
    shutil.copyfile(config_path, work / 'logs' / 'config-after-initial-pkg2img.ini')
    pin_private_config(config_path, selected_port)
    config_check = run_stage([str(executable), '--cfgfile', config_path.name, 'pkg2img'],
                             tools, 'pkg2img', work / 'logs' / 'config-check', 60)
    assert_private_config_target(read_ini(config_path), selected_port)
    metadata_path = inputs / 'imagedata.json'
    metadata = boardctl.read_json(metadata_path)
    if metadata.get('pkgarg', {}).get('productname') != board.product:
        raise ValueError('pkg2img product differs from the verified target profile.')
    actual = [x for x in metadata.get('imageinfo', []) if x.get('type') != 'VIRTUALIMG']
    if [x.get('type') for x in actual] != ['BL', 'AP', 'CP', 'PKGFLXAPP']:
        raise ValueError('Only the verified four-image BL/AP/CP/PKGFLXAPP package is accepted.')
    config = read_ini(config_path)
    sections = [s for s in config.sections() if re.fullmatch(r'pkgflx\d+', s)]
    if sections != ['pkgflx0']:
        raise ValueError('Expected exactly one application flex image; do not guess extra image ownership.')
    app = config['pkgflx0']
    if app.get('storage_type') != 'ap_flash' or app.get('bindtype') != 'PKGFLXAPP' or number(app.get('burnaddr')) != board.application['physical_address']:
        raise ValueError('Vendor-generated physical application mapping differs from partition evidence.')
    image_dir = Path(metadata['imagepath']).resolve()
    if work not in image_dir.parents:
        raise ValueError('pkg2img extracted images outside the task directory.')
    checked_files = []
    for decoded, inspected in zip(actual, package['images']):
        if number(decoded['addr']) != inspected['address'] or number(decoded['flashsize']) != inspected['capacity'] or decoded['hash'].lower() != inspected['sha256']:
            raise ValueError('Native pkg2img metadata disagrees with container inspection.')
        path = confined(image_dir, decoded['file'])
        if file_hash(path) != inspected['sha256']:
            raise ValueError('Extracted payload differs from the reviewed container.')
        checked_files.append({'path': str(path), 'sha256': inspected['sha256']})
    generated_app = Path(app['filepath']).resolve()
    if work not in generated_app.parents:
        raise ValueError('Generated application path escapes the private workspace.')
    with generated_app.open('rb') as stream:
        validate_app_header(stream.read(24), board)
    if file_hash(generated_app) != package['images'][3]['sha256']:
        raise ValueError('The application burn input differs from the inspected application.')
    checked_files.append({'path': str(generated_app), 'sha256': package['images'][3]['sha256']})
    for index, name in enumerate(('blpath', 'syspath', 'cp_syspath')):
        section = {'blpath': 'bootloader', 'syspath': 'system', 'cp_syspath': 'cp_system'}[name]
        path = Path(config[section][name]).resolve()
        if work not in path.parents:
            raise ValueError('Generated base-image path escapes the private workspace.')
        digest = file_hash(path)
        if digest != board.base_hashes[index]:
            raise ValueError('Vendor-generated base image differs from the audited package.')
        checked_files.append({'path': str(path), 'sha256': digest})
    verify_vendor_files(manifest, tools)
    plan = {'schema_version': 1, 'operation': 'flash_application', 'created_utc': boardctl.utc_now(),
            'board_id': profile['board_id'], 'work_dir': str(work), 'tool_dir': str(tools),
            'package_path': str(staged_package), 'package_sha256': package['sha256'],
            'profile_path': str(work / 'profile.json'), 'profile_sha256': file_hash(work / 'profile.json'),
            'vendor_manifest_path': str(work / 'vendor-manifest.json'),
            'vendor_manifest_sha256': file_hash(work / 'vendor-manifest.json'),
            'config_path': str(config_path), 'config_sha256': file_hash(config_path),
            'port': flash.get('port'), 'target_identity': flash.get('target_identity'),
            'target': {'modem': board.modem, 'modempkg': board.modempkg,
                       **({'variant': board.variant} if board.variant else {})},
            'application': dict(board.application), 'image_selection': ['pkgflx0'],
            'erases_user_data': False, 'mode': 'application', 'checked_files': checked_files,
            'offline_stage': stage, 'device_status': 'not_accessed',
            'offline_config_check': config_check,
            'private_config_pin': {'selected_port': selected_port, 'auxiliary_port': 'COM65535'},
            'unselected_vendor_reference_warnings': unselected_reference_warnings(config),
            'success_regex': success_markers(board),
            'timeouts_s': timeouts(board)}
    plan['plan_sha256'] = object_hash(plan)
    boardctl.save_json(work / 'plan.json', plan)
    return {'status': 'offline_prepared', 'plan': str(work / 'plan.json'),
            'plan_sha256': plan['plan_sha256'], 'device_accessed': False}


def validate_plan(plan):
    claimed = plan.get('plan_sha256')
    content = dict(plan)
    content.pop('plan_sha256', None)
    if claimed != object_hash(content):
        raise ValueError('Plan hash mismatch; regenerate the plan instead of editing it.')
    board = plan_layout(plan)
    if plan.get('operation') != 'flash_application' or plan.get('mode') != 'application' or plan.get('image_selection') != ['pkgflx0'] or plan.get('erases_user_data') is not False:
        raise ValueError('Only the reviewed application-only operation is accepted.')
    if plan.get('success_regex') != success_markers(board) or plan.get('timeouts_s') != timeouts(board):
        raise ValueError('The plan changed the audited completion markers or bounded timeouts.')
    work = Path(plan['work_dir']).resolve()
    tools = Path(plan['tool_dir']).resolve()
    if tools != work / 'vendor-tool':
        raise ValueError('Prepared tool directory must be the private workspace vendor-tool.')
    for key in ('profile_path', 'vendor_manifest_path', 'config_path', 'package_path'):
        if work not in Path(plan[key]).resolve().parents:
            raise ValueError('Prepared input escapes the task directory: ' + key)
        hash_name = key.replace('_path', '_sha256')
        if file_hash(plan[key]) != plan[hash_name]:
            raise ValueError('Prepared input changed: ' + key)
    profile = boardctl.read_json(plan['profile_path'])
    package = boardctl.inspect_package(Path(plan['package_path']))
    validate_profile(profile, package)
    if board_layout(profile['target']) != board:
        raise ValueError('Plan target differs from the profile board layout.')
    if plan['board_id'] != profile['board_id'] or plan['port'] != profile['flash'].get('port') or plan['target_identity'] != profile['flash'].get('target_identity'):
        raise ValueError('Plan target differs from its immutable profile snapshot.')
    manifest = boardctl.read_json(plan['vendor_manifest_path'])
    current_manifest = tool_manifest(board, tools / 'FlashToolCLI.exe')
    if object_hash(manifest) != object_hash(current_manifest):
        raise ValueError('Prepared vendor manifest differs from the installed checksum manifest.')
    verify_vendor_files(manifest, Path(plan['tool_dir']))
    for item in plan['checked_files']:
        if work not in Path(item['path']).resolve().parents:
            raise ValueError('Extracted image escapes the private task directory.')
        if file_hash(item['path']) != item['sha256']:
            raise ValueError('Prepared extracted image changed.')
    config_path = Path(plan['config_path']).resolve()
    if config_path.parent != tools:
        raise ValueError('Generated configuration is not in the private vendor directory.')
    config = read_ini(config_path)
    assert_private_config_target(config, plan['port'] or 'COM65535')
    if Path(config['package_info']['arg_pkg_path_val']).resolve() != Path(plan['package_path']).resolve() or config['package_info']['selected_product'] != board.product:
        raise ValueError('Generated configuration selects a different package or product.')
    if [s for s in config.sections() if re.fullmatch(r'pkgflx\d+', s)] != ['pkgflx0']:
        raise ValueError('Generated configuration contains unexpected flex images.')
    app = config['pkgflx0']
    if app.get('storage_type') != 'ap_flash' or app.get('bindtype') != 'PKGFLXAPP' or number(app.get('burnaddr')) != board.application['physical_address']:
        raise ValueError('Generated configuration no longer selects the reviewed physical application region.')
    app_path = Path(app['filepath']).resolve()
    if work not in app_path.parents or file_hash(app_path) != package['images'][3]['sha256']:
        raise ValueError('Generated application input differs from the reviewed package.')
    with app_path.open('rb') as stream:
        validate_app_header(stream.read(24), board)
    return profile


def validate_authorization(auth, plan):
    if not isinstance(auth.get('user_request'), str) or not auth['user_request'].strip():
        raise ValueError('Authorization must cite the user instruction that actually permits this download.')
    for key in ('plan_sha256', 'board_id', 'port', 'target_identity'):
        if auth.get(key) != plan.get(key):
            raise ValueError('Authorization does not match the reviewed plan: ' + key)
    if auth.get('operation') != 'flash_application':
        raise ValueError('Authorization operation must be flash_application.')


def commands(plan):
    exe = str(Path(plan['tool_dir']) / 'FlashToolCLI.exe')
    common = ['--cfgfile', Path(plan['config_path']).name, '--port', plan['port']]
    # commands() is also used to preview the original F6 command list.
    # Execution and prepared previews always pass through validate_plan.
    board = board_layout(plan['target']) if 'target' in plan else F6
    application = board.application
    commands = [('probe', [exe] + common + ['probe'])]
    connected = [exe, '--skipconnect', '1'] + common

    def add_read(stage, address, length):
        path = Path(plan['work_dir']) / 'execution' / (stage + '.bin')
        cmd = connected + ['flashread', hex(address), hex(length), '--memrbf', str(path),
                           '--stor_type', 'ap_flash']
        if length >= FLASH_READ_BLOCK_BYTES:
            cmd += ['--flhstep64k', '1']
        commands.append((stage, cmd))

    if 'package_path' in plan:
        offset = application['lna_address'] - application['physical_address']
        for stage, (address, length) in zip(READ_STAGES[:3], board.images[:3]):
            add_read(stage, address - offset, length)
        add_read('read_header', application['physical_address'], 24)
    commands.extend([
        ('erase', connected + ['flasherase', hex(application['physical_address']),
                               hex(application['capacity']), '--stor_type', 'ap_flash']),
        ('burn', connected + ['--verbose', '1', 'burnbatch', '--imglist', 'pkgflx0']),
    ])
    if 'package_path' in plan:
        # The written APP may not reach the end of its reserved partition.
        actual_size = boardctl.inspect_package(Path(plan['package_path']))['images'][3]['bytes']
        add_read('verify_app', application['physical_address'], actual_size)
    commands.append(('reset', connected + ['sysreset']))
    return commands


def validate_app_header(data, board=F9, allow_blank=False):
    if allow_blank and data == b'\xff' * 24:
        return
    if len(data) != 24 or data[:4] != b'app0' or struct.unpack_from('<II', data, 16) != board.filesystem:
        raise ValueError('APP header does not match the selected 1.7.0 filesystem layout.')


def verify_readback(stage, path, package, *, requested_bytes, block_mode, board=F9):
    actual_bytes = path.stat().st_size
    if stage == 'read_header':
        if actual_bytes != 24 or requested_bytes != 24:
            raise ValueError('Incomplete installed APP header readback.')
        validate_app_header(path.read_bytes(), board, allow_blank=board is F9)
        return 24
    index = {'read_bl': 0, 'read_ap': 1, 'read_cp': 2, 'verify_app': 3}[stage]
    expected = package['images'][index]
    allowed_sizes = {requested_bytes}
    if block_mode:
        block = FLASH_READ_BLOCK_BYTES
        allowed_sizes.add((requested_bytes + block - 1) // block * block)
    if expected['bytes'] != requested_bytes or actual_bytes not in allowed_sizes:
        raise ValueError('Flash readback size differs from the reviewed package: ' + stage)
    # Block mode can return a trailing partial-block surplus. Authenticate exactly
    # the requested image and leave the unauthenticated surplus out of the count.
    with path.open('rb') as stream:
        data = stream.read(requested_bytes)
    if len(data) != requested_bytes or hashlib.sha256(data).hexdigest() != expected['sha256']:
        raise ValueError('Flash readback differs from the reviewed package: ' + stage)
    return requested_bytes


def run_plan(plan_path, authorization_path=None, execute=False):
    plan = boardctl.read_json(plan_path)
    validate_plan(plan)
    if not execute:
        return {'status': 'planned_only', 'plan_sha256': plan['plan_sha256'],
                'port': plan['port'], 'target_identity': plan['target_identity'],
                'application': plan['application'], 'stages': commands(plan) if plan['port'] else [],
                'device_accessed': False}
    if os.name != 'nt':
        raise ValueError('Actual vendor flashing is Windows-only.')
    if authorization_path is None:
        raise ValueError('--execute requires --authorization tied to this plan and the existing user request.')
    validate_authorization(boardctl.read_json(authorization_path), plan)
    board = plan_layout(plan)
    initial_identity = check_plan_target(plan, board)
    execution = Path(plan['work_dir']) / 'execution'
    execution.mkdir(exist_ok=False)
    boardctl.save_json(execution / 'identity-before.json', initial_identity)
    result = {'status': 'execution_started', 'plan_sha256': plan['plan_sha256'],
              'started_utc': boardctl.utc_now(), 'stages': [],
              'post_flash_boot_and_feature_validation': 'not_tested'}
    erased = False
    package = boardctl.inspect_package(Path(plan['package_path'])) if 'package_path' in plan else None
    try:
        for stage, argv in commands(plan):
            # A runtime-to-download port renumber must be explicitly reconciled;
            # a disappearing port must never be replaced by a guessed COM.
            check_plan_target(plan, board)
            if stage in ('erase', 'burn'):
                validate_plan(plan)
            if stage == 'erase':
                erased = True  # A failed/timeout erase may already have changed flash.
            read_path = execution / (stage + '.bin') if stage in READ_STAGES else None
            try:
                record = run_stage(argv, Path(plan['tool_dir']), stage, execution, plan['timeouts_s'][stage])
                if read_path is not None:
                    requested_bytes = number(argv[argv.index('flashread') + 2])
                    record['readback_verified_bytes'] = verify_readback(
                        stage, read_path, package, requested_bytes=requested_bytes,
                        block_mode='--flhstep64k' in argv, board=board)
                result['stages'].append(record)
            finally:
                if read_path is not None:
                    read_path.unlink(missing_ok=True)
        result['status'] = 'flashed_not_verified'
    except StageFailure as exc:
        result['failed_stage'] = exc.record
        result['status'] = 'device_state_unknown_after_failure' if erased else 'stopped_before_application_erase'
    except (ValueError, OSError) as exc:
        result['error'] = str(exc)
        result['status'] = 'device_state_unknown_after_failure' if erased else 'stopped_before_application_erase'
    finally:
        result['finished_utc'] = boardctl.utc_now()
        try:
            result['ports_after'] = list_ports()
        except ValueError as exc:
            result['ports_after_error'] = str(exc)
        boardctl.save_json(execution / 'result.json', result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest='command', required=True)
    ports = subs.add_parser('ports', help='Enumerate current USB ports; never opens them.')
    ports.add_argument('--show-usb-identity', action='store_true',
                       help='Include full local device names, USB serials and hardware IDs')
    prep = subs.add_parser('prepare', help='Verify the supplied CLI and run offline pkg2img only.')
    source = prep.add_mutually_exclusive_group(required=True)
    source.add_argument('--tool-dir', type=Path, help='Original trusted directory containing FlashToolCLI.exe.')
    source.add_argument('--tool-archive', type=Path, help='Offline ZIP matching the pinned archive SHA256.')
    prep.add_argument('--package', required=True, type=Path)
    prep.add_argument('--profile', required=True, type=Path)
    prep.add_argument('--work-dir', required=True, type=Path)
    run = subs.add_parser('run', help='Inspect a prepared plan, or execute an already authorized application download.')
    run.add_argument('--plan', required=True, type=Path)
    run.add_argument('--authorization', type=Path)
    run.add_argument('--execute', action='store_true')
    args = parser.parse_args(argv)
    try:
        if args.command == 'ports':
            rows = list_ports()
            result = {'ports': rows if args.show_usb_identity else [port_overview(row) for row in rows],
                      'opened_ports': []}
        elif args.command == 'prepare':
            result = prepare(args.package, args.profile, args.work_dir,
                             tool_dir=args.tool_dir, tool_archive=args.tool_archive)
        else:
            result = run_plan(args.plan, args.authorization, args.execute)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.command == 'run' and args.execute and result['status'] != 'flashed_not_verified':
            return 1
        return 0
    except (KeyError, ValueError, OSError, StageFailure, zipfile.BadZipFile) as exc:
        print(json.dumps({'status': 'stopped', 'reason': str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
