#!/usr/bin/env python3
"""Create a task-local Windows Python environment from verified, user-supplied wheels."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

SKILL_ROOT = Path(__file__).resolve().parent.parent
VENDOR_ROOT = SKILL_ROOT / 'assets' / 'vendor'


def sha256(path: Path) -> str:
    result = hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            result.update(chunk)
    return result.hexdigest()


def dependency_wheels(wheel_dir: Path) -> list[Path]:
    manifest = json.loads((VENDOR_ROOT / 'manifest.json').read_text(encoding='utf-8-sig'))
    dependencies = manifest.get('python_dependencies', [])
    if not dependencies:
        raise ValueError('No offline Python dependencies recorded in vendor manifest')
    wheels = []
    for item in dependencies:
        candidate = (wheel_dir / Path(item['relative_path']).name).resolve()
        if candidate.parent != wheel_dir.resolve():
            raise ValueError('Dependency path escapes the specified wheel directory')
        if (not candidate.is_file() or candidate.suffix != '.whl' or
                candidate.stat().st_size != item['bytes'] or sha256(candidate) != item['sha256']):
            raise ValueError('Offline dependency file does not match its manifest')
        wheels.append(candidate)
    return wheels


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--venv', type=Path, help='New task-local environment outside the skill directory')
    parser.add_argument('--wheel-dir', required=True, type=Path, help='Local directory containing the original wheels')
    parser.add_argument('--verify-only', action='store_true', help='Check supplied wheels without installing anything')
    args = parser.parse_args()
    if sys.version_info < (3, 10):
        parser.error('Python 3.10 or newer is required')
    wheels = dependency_wheels(args.wheel_dir)
    if args.verify_only:
        print(json.dumps({'status': 'verified_only', 'wheels': [p.name for p in wheels]}))
        return 0
    if os.name != 'nt':
        parser.error('Windows is required; --verify-only works on other hosts')
    if args.venv is None:
        parser.error('Supply --venv pointing to a new task-local directory')
    target = args.venv.resolve()
    if target == SKILL_ROOT or SKILL_ROOT in target.parents or target in SKILL_ROOT.parents:
        parser.error('The environment must be outside the skill tree and its ancestor directories')
    if target == Path(target.anchor) or target.exists():
        parser.error('Use a new, explicit environment directory; existing directories are preserved')
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    subprocess.run([sys.executable, '-m', 'venv', str(target)], check=True,
                   timeout=180, creationflags=flags)
    python = target / 'Scripts' / 'python.exe'
    subprocess.run([str(python), '-m', 'pip', 'install', '--disable-pip-version-check',
                    '--no-input', '--no-index', '--no-deps', *map(str, wheels)],
                   check=True, timeout=120, creationflags=flags)
    check = subprocess.run([str(python), '-c',
        'import serial; print(serial.__version__)'], check=True,
        capture_output=True, text=True, timeout=15, creationflags=flags)
    print(json.dumps({'status': 'ready', 'python': str(python),
                      'pyserial_version': check.stdout.strip(),
                      'flash_helper': str(SKILL_ROOT / 'scripts' / 'flash_windows.py'),
                      'driver_installation': 'not performed',
                      'device_access': 'none'}, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (ValueError, OSError, KeyError, subprocess.SubprocessError) as exc:
        print(json.dumps({'status': 'failed', 'reason': str(exc)}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(2)
