"""F9 board selection and application-only sequencing. All hardware I/O is mocked."""
import copy
import hashlib
from pathlib import Path
import struct
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import flash_windows as fw


TARGET = {'modem': 'NT26F9D0', 'modempkg': 'F9D_D'}
FILESYSTEM = (0x575000, 0x262000)
STAGES = ['probe', 'read_bl', 'read_ap', 'read_cp', 'read_header',
          'erase', 'burn', 'verify_app', 'reset']


def installed_header(filesystem=FILESYSTEM):
    return b'app0' + bytes(12) + struct.pack('<II', *filesystem)


class F9FlashTests(unittest.TestCase):
    def test_compatible_profile_and_cross_target_rejections(self):
        layout = fw.boardctl.read_json(fw.SKILL_ROOT / 'assets/flash-layouts/f9d_d-sdk-1.7.0.json')
        images = [{'index': i, 'address': int(row['address'], 0),
                   'capacity': int(row['capacity'], 0), 'sha256': row.get('sha256', 'a' * 64)}
                  for i, row in enumerate(layout['expected_images'])]
        package = {'images': images, 'sha256': 'b' * 64}
        profile = {'target': dict(TARGET, partition_evidence='official partition map'),
                   'board_id': 'test-board', 'sdk': {'version': '1.7.0'},
                   'flash': {'expected_images': layout['expected_images'],
                             'application': layout['application']}}
        fw.validate_profile(profile, package)
        for change in ('wrong_chip', 'wrong_package', 'wrong_sdk', 'wrong_address', 'different_base'):
            with self.subTest(change=change):
                candidate = copy.deepcopy(profile)
                if change == 'wrong_chip':
                    candidate['target']['modem'] = 'NT26F6D0'
                elif change == 'wrong_package':
                    candidate['target']['modempkg'] = 'F9D_A'
                elif change == 'wrong_sdk':
                    candidate['sdk']['version'] = '1.7.1'
                elif change == 'wrong_address':
                    candidate['flash']['application']['physical_address'] = '0x2A6000'
                else:
                    candidate['flash']['expected_images'][1]['sha256'] = '0' * 64
                with self.assertRaises(ValueError):
                    fw.validate_profile(candidate, package)

    def test_fs_header_validation_distinguishes_blank_installed_from_blank_candidate(self):
        fw.validate_app_header(installed_header())
        blank = bytes([0xff]) * 24
        fw.validate_app_header(blank, allow_blank=True)
        for invalid in (blank, bytes(24), installed_header()[:-1],
                        installed_header((0x548000, 0x262000)),
                        installed_header((0x575000, 0x200000))):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                fw.validate_app_header(invalid)

    def test_direct_f9_execution_requires_same_unique_download_interface(self):
        identity = {'usb_vid': 0x17d1, 'usb_pid': 1, 'usb_location': 'test-location',
                    'usb_serial_number': 'simulated'}
        plan = {'port': 'COM88', 'target_identity': identity}
        match = dict(identity, port='COM88', description='QDLoader USB interface')
        with mock.patch.object(fw, 'list_ports', return_value=[match]):
            self.assertEqual(fw.check_plan_target(plan, fw.F9), match)
        for ports in ([], [dict(match, usb_pid=2)], [dict(match, usb_location='different')],
                      [dict(match, usb_serial_number='different')], [dict(match, port='COM89')],
                      [dict(match, description='Runtime AT')], [match, dict(match, port='COM89')]):
            with self.subTest(ports=ports), mock.patch.object(fw, 'list_ports', return_value=ports):
                with self.assertRaises(ValueError):
                    fw.check_plan_target(plan, fw.F9)

    def test_commands_use_verified_f9_physical_addresses_and_sizes(self):
        application_size = 12345
        plan = {'target': TARGET, 'work_dir': 'task', 'tool_dir': 'task/tool',
                'config_path': 'task/tool/config.ini', 'port': 'COM88', 'package_path': 'sample.binpkg'}
        with mock.patch.object(fw.boardctl, 'inspect_package',
                               return_value={'images': [{}, {}, {}, {'bytes': application_size}]}):
            commands = dict(fw.commands(plan))
        self.assertEqual(list(commands), STAGES)
        ranges = {'read_bl': (0x3000, 0x20000), 'read_ap': (0xcd000, 0x1dc000),
                  'read_cp': (0x2d000, 0xa0000), 'read_header': (0x2c1000, 24),
                  'verify_app': (0x2c1000, application_size)}
        for stage, (address, size) in ranges.items():
            argv = commands[stage]
            read = argv.index('flashread')
            self.assertEqual(argv[read + 1:read + 3], [hex(address), hex(size)])
            self.assertEqual(argv[argv.index('--stor_type') + 1], 'ap_flash')
            self.assertEqual(Path(argv[argv.index('--memrbf') + 1]).name, stage + '.bin')
        argv = commands['erase']
        erase = argv.index('flasherase')
        actual_range = tuple(int(x, 0) for x in argv[erase + 1:erase + 3])
        self.assertEqual(actual_range, (0x2c1000, 0x2b4000))
        self.assertEqual(sum(actual_range), FILESYSTEM[0])
        self.assertEqual(commands['burn'][-3:], ['burnbatch', '--imglist', 'pkgflx0'])

    def simulated_run(self, root, corruption=None, *, board=fw.F9, header=None):
        contents = {stage: bytes([index]) * length
                    for index, (stage, (_, length)) in enumerate(
                        zip(STAGES[1:4], board.images[:3]))}
        contents['verify_app'] = b'application bytes'
        package = {'images': [{'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
                              for data in contents.values()]}
        contents['read_header'] = installed_header(board.filesystem if header is None else header)
        identity = {'usb_vid': 0x17d1, 'usb_pid': 1, 'usb_location': 'test-location'}
        port = dict(identity, port='COM88', description='QDLoader USB interface')
        target = {'modem': board.modem, 'modempkg': board.modempkg}
        if board.variant:
            target['variant'] = board.variant
        plan = {'target': target, 'operation': 'flash_application', 'board_id': 'test-board',
                'work_dir': str(root), 'tool_dir': str(root / 'tool'),
                'config_path': str(root / 'tool/config.ini'), 'port': 'COM88',
                'target_identity': identity,
                'application': dict(board.application), 'package_path': str(root / 'sample.binpkg'),
                'timeouts_s': fw.timeouts(board)}
        plan['plan_sha256'] = fw.object_hash(plan)
        path = root / 'plan.json'
        authorization = root / 'authorization.json'
        fw.boardctl.save_json(path, plan)
        fw.boardctl.save_json(authorization, dict(plan, user_request='Mock sequencing test.'))
        seen = []

        def simulate_stage(argv, cwd, stage, output, timeout):
            seen.append(stage)
            if stage in contents:
                data = contents[stage]
                if stage == corruption:
                    data = data[:-1] + bytes([data[-1] ^ 1])
                if '--flhstep64k' in argv:
                    data += b'\xff' * (-len(data) % fw.FLASH_READ_BLOCK_BYTES)
                (output / (stage + '.bin')).write_bytes(data)
            return {'stage': stage, 'success': True}

        with mock.patch.object(fw, 'os', SimpleNamespace(name='nt')), \
             mock.patch.object(fw, 'validate_plan'), \
             mock.patch.object(fw.boardctl, 'inspect_package', return_value=package), \
             mock.patch.object(fw, 'list_ports', return_value=[port]), \
             mock.patch.object(fw, 'run_stage', side_effect=simulate_stage):
            result = fw.run_plan(path, authorization, execute=True)
        self.assertFalse(list((root / 'execution').glob('*.bin')))
        return seen, result

    def test_readbacks_gate_erase_and_reset(self):
        for failure in ('read_bl', 'read_ap', 'read_cp', 'read_header', 'verify_app', None):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as temp:
                seen, result = self.simulated_run(Path(temp), failure)
                if failure is None:
                    self.assertEqual(seen, STAGES)
                    self.assertEqual(result['status'], 'flashed_not_verified')
                    verified = {item['stage']: item['readback_verified_bytes']
                                for item in result['stages'] if 'readback_verified_bytes' in item}
                    self.assertEqual(verified['read_ap'], fw.F9.images[1][1])
                    self.assertEqual(verified['read_header'], 24)
                else:
                    self.assertEqual(seen, STAGES[:STAGES.index(failure) + 1])
                    expected = ('device_state_unknown_after_failure' if failure == 'verify_app'
                                else 'stopped_before_application_erase')
                    self.assertEqual(result['status'], expected)
                    self.assertIn('error', result)


    def test_pm_lite_and_pro_verify_their_own_layout_before_erase(self):
        for board, other in ((fw.F6, fw.F6_PRO), (fw.F6_PRO, fw.F6)):
            self.assertEqual(sum((board.application['physical_address'], board.application['capacity'])),
                             board.filesystem[0])
            with self.subTest(board=board.variant), tempfile.TemporaryDirectory() as temp:
                seen, result = self.simulated_run(Path(temp), board=board, header=other.filesystem)
                self.assertEqual(seen[-1], 'read_header')
                self.assertNotIn('erase', seen)
                self.assertEqual(result['status'], 'stopped_before_application_erase')
            with self.subTest(board=board.variant), tempfile.TemporaryDirectory() as temp:
                seen, result = self.simulated_run(Path(temp), board=board)
                self.assertEqual(seen, STAGES)
                self.assertEqual(result['status'], 'flashed_not_verified')


    def test_aligned_read_authenticates_only_the_requested_image(self):
        block = fw.FLASH_READ_BLOCK_BYTES
        data = b'a' * (block + 5)
        expected = {'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
        package = {'images': [{}, {}, {}, expected]}
        padded = data.ljust(2 * block, b'z')
        cases = [(data, False, True), (data, True, True), (padded, True, True),
                 (padded, False, False), (padded[:-1], True, False),
                 (data[:-1], True, False), (b'x' + padded[1:], True, False),
                 (padded + b'x', True, False)]
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'read.bin'
            for content, block_mode, success in cases:
                with self.subTest(size=len(content), block_mode=block_mode, success=success):
                    path.write_bytes(content)
                    kwargs = {'requested_bytes': len(data), 'block_mode': block_mode}
                    if success:
                        self.assertEqual(len(data), fw.verify_readback('verify_app', path, package, **kwargs))
                    else:
                        with self.assertRaises(ValueError):
                            fw.verify_readback('verify_app', path, package, **kwargs)
            path.write_bytes(installed_header().ljust(block, b'z'))
            with self.assertRaises(ValueError):
                fw.verify_readback('read_header', path, package, requested_bytes=24, block_mode=True)


if __name__ == '__main__':
    unittest.main()
