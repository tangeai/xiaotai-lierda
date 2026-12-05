"""Host-only invariants; no real port is opened and no vendor flash command runs."""
from __future__ import annotations

import copy
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import flash_windows as fw


def profile_and_package():
    images = [{'address': address, 'capacity': capacity,
               'sha256': fw.BASE_SHA256[i] if i < 3 else 'a' * 64}
              for i, (address, capacity) in enumerate(fw.LAYOUT)]
    return ({'board_id': 'host-test-board',
             'target': {'modem': 'NT26F6D0', 'modempkg': 'F6D_D',
                        'partition_evidence': 'independent-partition-record'},
             'flash': {'expected_images': copy.deepcopy(images),
                       'application': copy.deepcopy(fw.APPLICATION),
                       'port': None, 'target_identity': None}},
            {'images': images, 'sha256': 'b' * 64})


class ProfileTests(unittest.TestCase):
    def test_independently_sourced_profile_required(self):
        profile, package = profile_and_package()
        fw.validate_profile(profile, package)
        profile['flash']['expected_images'][0]['sha256'] = 'c' * 64
        package['images'][0]['sha256'] = 'c' * 64
        with self.assertRaisesRegex(ValueError, 're-audit'):
            fw.validate_profile(profile, package)

    def test_different_board_layout_or_single_image_is_rejected(self):
        profile, package = profile_and_package()
        profile['target']['modem'] = 'NT26F9D0'
        with self.assertRaises(ValueError):
            fw.validate_profile(profile, package)
        profile, package = profile_and_package()
        profile['flash']['application']['physical_address'] = 0
        with self.assertRaises(ValueError):
            fw.validate_profile(profile, package)
        profile, package = profile_and_package()
        profile['flash']['expected_images'] = profile['flash']['expected_images'][3:]
        with self.assertRaisesRegex(ValueError, 'APP_ONLY'):
            fw.validate_profile(profile, package)

    def test_profile_package_hash_and_partition_evidence(self):
        profile, package = profile_and_package()
        profile['flash']['package_sha256'] = 'c' * 64
        with self.assertRaisesRegex(ValueError, 'package_sha256'):
            fw.validate_profile(profile, package)
        profile, package = profile_and_package()
        del profile['target']['partition_evidence']
        with self.assertRaisesRegex(ValueError, 'partition_evidence'):
            fw.validate_profile(profile, package)

    def test_changed_plan_is_rejected_before_accessing_files(self):
        plan = {'operation': 'flash_application', 'port': 'COM88'}
        plan['plan_sha256'] = fw.object_hash(plan)
        plan['port'] = 'COM89'
        with self.assertRaisesRegex(ValueError, 'Plan hash'):
            fw.validate_plan(plan)

    def test_identity_mismatch_stops_without_opening_port(self):
        identity = {'usb_vid': 0x3505, 'usb_location': 'test-location'}
        with mock.patch.object(fw, 'list_ports', return_value=[
                {'port': 'COM88', 'usb_vid': 0x3505, 'usb_location': 'another-board'}]):
            with self.assertRaisesRegex(ValueError, 'USB target mismatch'):
                fw.check_target('COM88', identity)

    def test_authorization_bound_to_plan_and_existing_user_request(self):
        plan = {'board_id': 'board-A', 'port': 'COM88', 'target_identity': {'usb_location': 'A'},
                'plan_sha256': 'c' * 64}
        auth = dict(plan, operation='flash_application', user_request='Download this firmware to my board.')
        fw.validate_authorization(auth, plan)
        auth['port'] = 'COM89'
        with self.assertRaises(ValueError):
            fw.validate_authorization(auth, plan)
        auth['port'] = 'COM88'
        auth['user_request'] = ''
        with self.assertRaises(ValueError):
            fw.validate_authorization(auth, plan)


class BundleTests(unittest.TestCase):
    def make_bundle(self, root, unsafe=None, symlink=False):
        contents = {'FlashToolCLI.exe': b'fake-test-exe', 'fcelf.exe': b'fake-test-fcelf',
                    'PrMgrCfg.json': b'{}', 'logging.conf': b'log', fw.BASE_INI: b'[config]\n'}
        if unsafe:
            contents[unsafe] = b'bad'
        archive = root / 'vendor.zip'
        with zipfile.ZipFile(archive, 'w') as zf:
            for name, value in contents.items():
                if symlink and name == 'fcelf.exe':
                    entry = zipfile.ZipInfo(name)
                    entry.create_system = 3
                    entry.external_attr = (stat.S_IFLNK | 0o777) << 16
                    zf.writestr(entry, value)
                else:
                    zf.writestr(name, value)
        manifest = {'schema_version': 1,
                    'bundle': {'relative_path': 'vendor.zip', 'bytes': archive.stat().st_size,
                               'sha256': fw.file_hash(archive)},
                    'files': [{'path': name, 'bytes': len(value), 'sha256': hashlib.sha256(value).hexdigest(),
                               'role': 'runtime'}
                              for name, value in contents.items()]}
        path = root / 'manifest.json'
        fw.boardctl.save_json(path, manifest)
        return path, archive

    def test_bundle_hash_and_extracted_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path, archive = self.make_bundle(root)
            manifest, source = fw.verify_bundle(path, archive)
            destination = root / 'unpacked'
            fw.extract_bundle(manifest, source, destination)
            (destination / 'local-settings.ini').write_bytes(b'do not copy')
            staged = root / 'staged'
            fw.stage_tool_directory(manifest, destination, staged)
            self.assertFalse((staged / 'local-settings.ini').exists())
            self.assertEqual((staged / 'fcelf.exe').read_bytes(), b'fake-test-fcelf')
            (destination / 'fcelf.exe').write_bytes(b'tampered')
            with self.assertRaises(ValueError):
                fw.stage_tool_directory(manifest, destination, root / 'untrusted')
            self.assertFalse((root / 'untrusted').exists())
            archive.write_bytes(archive.read_bytes() + b'tampered')
            with self.assertRaisesRegex(ValueError, 'archive hash'):
                fw.verify_bundle(path, archive)

    def test_traversal_and_symlink_refused(self):
        for unsafe in ('../outside', 'C:/outside', 'folder\\..\\outside'):
            with self.subTest(unsafe=unsafe), tempfile.TemporaryDirectory() as tmp:
                path, archive = self.make_bundle(Path(tmp), unsafe=unsafe)
                with self.assertRaises(ValueError):
                    fw.verify_bundle(path, archive)
        with tempfile.TemporaryDirectory() as tmp:
            path, archive = self.make_bundle(Path(tmp), symlink=True)
            with self.assertRaisesRegex(ValueError, 'Symlinks'):
                fw.verify_bundle(path, archive)


@unittest.skipUnless(os.name == 'nt', 'Execution state-machine test targets the Windows helper')
class SequencingTests(unittest.TestCase):
    def make_plan(self, root):
        plan = {'operation': 'flash_application', 'board_id': 'mock-board',
                'port': 'COM88', 'target_identity': {'usb_vid': 0x3505, 'usb_location': 'mock'},
                'work_dir': str(root), 'tool_dir': str(root / 'vendor-tool'),
                'config_path': str(root / 'vendor-tool' / 'config_application_usb.ini'),
                'application': dict(fw.APPLICATION),
                'timeouts_s': {'probe': 1, 'erase': 1, 'burn': 1, 'reset': 1}}
        plan['plan_sha256'] = fw.object_hash(plan)
        path = root / 'plan.json'
        fw.boardctl.save_json(path, plan)
        auth = {k: plan[k] for k in ('plan_sha256', 'board_id', 'port', 'target_identity')}
        auth.update(operation='flash_application', user_request='Host test only, not a real-device authorization.')
        authorization = root / 'authorization.json'
        fw.boardctl.save_json(authorization, auth)
        return plan, path, authorization

    def test_each_stage_failure_stops_the_remaining_sequence(self):
        for fail_at, expected in (('probe', ['probe']), ('erase', ['probe', 'erase']),
                                  ('burn', ['probe', 'erase', 'burn']),
                                  ('reset', ['probe', 'erase', 'burn', 'reset'])):
            with self.subTest(fail_at=fail_at), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                plan, path, authorization = self.make_plan(root)
                visited = []
                def stage(argv, cwd, name, output, timeout):
                    visited.append(name)
                    self.assertNotIn('full_download', str(argv))
                    if name == 'erase':
                        self.assertEqual(argv[argv.index('flasherase')+1:argv.index('flasherase')+3], ['0x2a6000', '0xcb000'])
                    if name == 'burn':
                        self.assertEqual(argv[-2:], ['--imglist', 'pkgflx0'])
                    if name == fail_at:
                        raise fw.StageFailure({'stage': name, 'log': 'mock', 'timeout': False})
                    return {'stage': name, 'success': True}
                with mock.patch.object(fw, 'validate_plan'), mock.patch.object(fw, 'check_plan_target', return_value={}), \
                     mock.patch.object(fw, 'run_stage', side_effect=stage), mock.patch.object(fw, 'list_ports', return_value=[]):
                    result = fw.run_plan(path, authorization, execute=True)
                self.assertEqual(visited, expected)
                self.assertEqual(result['status'], 'stopped_before_application_erase' if fail_at == 'probe' else 'device_state_unknown_after_failure')

    def test_target_renumber_after_probe_stops_before_erase(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, path, authorization = self.make_plan(root)
            # Initial check, probe check, then disappeared/renumbered port.
            with mock.patch.object(fw, 'validate_plan'), \
                 mock.patch.object(fw, 'check_plan_target', side_effect=[{}, {}, ValueError('re-enumerate')]), \
                 mock.patch.object(fw, 'run_stage', return_value={'stage': 'probe'}) as stage, \
                 mock.patch.object(fw, 'list_ports', return_value=[]):
                result = fw.run_plan(path, authorization, execute=True)
            self.assertEqual(stage.call_count, 1)
            self.assertEqual(result['status'], 'stopped_before_application_erase')

    def test_dry_run_cannot_probe_or_erase(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, path, _ = self.make_plan(Path(tmp))
            with mock.patch.object(fw, 'validate_plan'), mock.patch.object(fw, 'check_plan_target') as identity, \
                 mock.patch.object(fw, 'run_stage') as stage:
                result = fw.run_plan(path)
            self.assertEqual(result['status'], 'planned_only')
            identity.assert_not_called()
            stage.assert_not_called()


class NativeStageTests(unittest.TestCase):
    def test_exit_zero_without_completion_marker_is_not_success(self):
        process = mock.Mock()
        process.communicate.return_value = (b'working, not completed', None)
        process.returncode = 0
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(fw.subprocess, 'Popen', return_value=process):
            with self.assertRaises(fw.StageFailure):
                fw.run_stage(['fake-vendor'], Path(tmp), 'erase', Path(tmp), 1)

    def test_native_timeout_is_reported_and_owned_process_is_killed(self):
        process = mock.Mock()
        process.pid = 12345
        process.communicate.side_effect = [subprocess.TimeoutExpired(['fake'], 1), (b'partial', None)]
        process.poll.return_value = None
        process.returncode = -9
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(fw.subprocess, 'Popen', return_value=process), \
             mock.patch.object(fw.subprocess, 'run') as kill:
            with self.assertRaises(fw.StageFailure) as raised:
                fw.run_stage(['fake-vendor'], Path(tmp), 'erase', Path(tmp), 1)
            self.assertTrue(raised.exception.record['timeout'])
            process.kill.assert_called_once()
            if os.name == 'nt':
                self.assertEqual(kill.call_args.args[0], ['taskkill', '/PID', '12345', '/T', '/F'])


class GeneratedConfigTests(unittest.TestCase):
    BASE = ('[config]\nline_0_com = COM9\nline_0_snd_ass_com = COM8\n'
            '[flexfile0]\nfilepath = .\\product_sets\\ec718m_products\\ec718pm\\rfCaliTb\\MergeRfTable.bin\n'
            'burnaddr = 0x3f2000\n')

    def test_only_generated_com_copy_is_pinned_vendor_rf_metadata_retained(self):
        with tempfile.TemporaryDirectory() as tmp:
            original = Path(tmp) / 'immutable-vendor-base.ini'
            generated = Path(tmp) / 'generated.ini'
            original.write_text(self.BASE, encoding='ascii')
            generated.write_text(self.BASE, encoding='ascii')
            original_hash = fw.file_hash(original)
            fw.pin_private_config(generated, 'COM88')
            config = fw.read_ini(generated)
            self.assertEqual(config['config']['line_0_com'], 'COM88')
            self.assertEqual(config['config']['line_0_snd_ass_com'], 'COM65535')
            self.assertTrue(config.has_section('flexfile0'))
            warnings = fw.unselected_reference_warnings(config)
            self.assertEqual(warnings[0]['section'], 'flexfile0')
            self.assertFalse(warnings[0]['selected_for_download'])
            self.assertEqual(fw.file_hash(original), original_hash)

    def test_port_reversion_rejected_and_rf_entry_never_selected(self):
        with tempfile.TemporaryDirectory() as tmp:
            generated = Path(tmp) / 'generated.ini'
            generated.write_text(self.BASE, encoding='ascii')
            with self.assertRaisesRegex(ValueError, 'COM port'):
                fw.assert_private_config_target(fw.read_ini(generated), 'COM88')
            fw.pin_private_config(generated, 'COM88')
            config = fw.read_ini(generated)
            fw.assert_private_config_target(config, 'COM88')
            plan = {'tool_dir': str(Path(tmp) / 'vendor-tool'),
                    'config_path': str(generated), 'port': 'COM88'}
            burn = dict(fw.commands(plan))['burn']
            self.assertEqual(burn[-2:], ['--imglist', 'pkgflx0'])
            self.assertNotIn('flexfile0', burn)
            config['config']['line_0_com'] = 'COM9'
            with self.assertRaisesRegex(ValueError, 'COM port'):
                fw.assert_private_config_target(config, 'COM88')


if __name__ == '__main__':
    unittest.main()
