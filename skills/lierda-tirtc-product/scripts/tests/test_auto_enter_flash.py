"""Offline side-effect-order tests. All port/serial providers are fakes."""
from pathlib import Path
import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('entry_under_test', ROOT / 'auto_enter_flash.py')
entry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(entry)

def port(name='COM9', location='1-9', vid=0x3505, pid=None, description='Lierda At Port (COM9)'):
    return {'port': name, 'usb_location': location, 'usb_vid': vid,
            'usb_pid': pid, 'description': description}

BOOT = port('COM13', vid=0x17D1, pid=1, description='Lierda QDLoader Port (COM13)')
PLAN = {'port': 'COM13', 'target_identity': {'usb_location': '1-9', 'usb_vid': 0x17D1, 'usb_pid': 1}}

class FakeHelper:
    def __init__(self, snapshots):
        self.snapshots = list(snapshots)
        self.index = 0
        self.checked = []
    def list_ports(self):
        result = self.snapshots[min(self.index, len(self.snapshots)-1)]
        self.index += 1
        return result
    def check_target(self, name, identity):
        self.checked.append((name, identity))

class FakeSerial:
    write_count = 0
    writes = []
    mode = 'detach'
    closed = 0
    def __init__(self, **kwargs):
        self.kwargs = kwargs
    def open(self):
        if self.mode == 'busy':
            raise OSError('fake occupied port')
    def reset_input_buffer(self):
        pass
    def write(self, data):
        type(self).write_count += 1
        type(self).writes.append(data)
        if self.mode == 'write_timeout':
            raise TimeoutError('fake write timeout')
        return len(data)-1 if self.mode == 'short' else len(data)
    def read(self, count):
        if self.mode == 'error':
            return b'ERROR\r\n'
        if self.mode == 'error_after_log_limit':
            return b'OK\r\n' * 25 + b'ERROR\r\n'
        if self.mode == 'cme_error_after_log_limit':
            return b'OK\r\n' * 25 + b'+CME ERROR: fake\r\n'
        if self.mode == 'detach':
            raise OSError('fake USB detached after complete write')
        return b'OK\r\n'
    def close(self):
        type(self).closed += 1

FAKE_SERIAL = types.SimpleNamespace(Serial=FakeSerial, SerialException=OSError,
    EIGHTBITS=8, PARITY_NONE='N', STOPBITS_ONE=1)

class GuardTests(unittest.TestCase):
    def setUp(self):
        FakeSerial.write_count = 0
        FakeSerial.writes = []
        FakeSerial.closed = 0
        FakeSerial.mode = 'detach'
        self.record = {'serial_ports_opened': 0, 'at_commands_sent': 0, 'at_write_attempts': 0}
        self.patch = patch.dict(sys.modules, {'serial': FAKE_SERIAL})
        self.patch.start()
        self.addCleanup(self.patch.stop)
    def test_runtime_vid_in_plan_rejected(self):
        bad = {'port': 'COM9', 'target_identity': {'usb_location': '1-9', 'usb_vid': 0x3505, 'usb_pid': 0}}
        with self.assertRaises(ValueError):
            entry.mode_guard(bad)
        self.assertEqual(FakeSerial.write_count, 0)
    def test_other_usb_location_cannot_receive_at(self):
        with self.assertRaises(ValueError):
            entry.enter_download(FakeHelper([[port(location='1-8')]]), PLAN, '1-9', self.record)
        self.assertEqual(FakeSerial.write_count, 0)
    def test_wrong_runtime_vid_cannot_receive_at(self):
        with self.assertRaises(ValueError):
            entry.enter_download(FakeHelper([[port(vid=0x1234)]]), PLAN, '1-9', self.record)
        self.assertEqual(FakeSerial.write_count, 0)
    def test_ambiguous_runtime_cannot_receive_at(self):
        with self.assertRaises(ValueError):
            entry.enter_download(FakeHelper([[port(), port('COM14')]]), PLAN, '1-9', self.record)
        self.assertEqual(FakeSerial.write_count, 0)
    def test_wrong_boot_com_never_falls_back(self):
        other = dict(BOOT, port='COM14')
        with self.assertRaises(ValueError):
            entry.enter_download(FakeHelper([[other]]), PLAN, '1-9', self.record)
        self.assertEqual(FakeSerial.write_count, 0)
    def test_busy_at_port_is_not_stolen(self):
        FakeSerial.mode = 'busy'
        with self.assertRaises(OSError):
            entry.enter_download(FakeHelper([[port()]]), PLAN, '1-9', self.record)
        self.assertEqual(FakeSerial.write_count, 0)
    def test_at_explicit_error_stops_after_one_command(self):
        for mode in ('error', 'error_after_log_limit', 'cme_error_after_log_limit'):
            with self.subTest(mode=mode):
                FakeSerial.mode = mode
                before = FakeSerial.write_count
                closed = FakeSerial.closed
                with self.assertRaises(ValueError):
                    entry.enter_download(FakeHelper([[port()]]), PLAN, '1-9', self.record)
                self.assertEqual(FakeSerial.write_count, before + 1)
                self.assertEqual(FakeSerial.closed, closed + 1)
    def test_short_write_does_not_retry(self):
        FakeSerial.mode = 'short'
        with self.assertRaises(ValueError):
            entry.enter_download(FakeHelper([[port()]]), PLAN, '1-9', self.record)
        self.assertEqual(FakeSerial.write_count, 1)
    def test_write_timeout_does_not_retry(self):
        FakeSerial.mode = 'write_timeout'
        with self.assertRaises(TimeoutError):
            entry.enter_download(FakeHelper([[port()]]), PLAN, '1-9', self.record)
        self.assertEqual(FakeSerial.write_count, 1)
    def test_expected_usb_detach_requires_exact_boot_target(self):
        helper = FakeHelper([[port()], [BOOT]])
        entry.enter_download(helper, PLAN, '1-9', self.record)
        self.assertEqual(FakeSerial.writes, [b'AT+ECRST=delay,599\r\n'])
        self.assertEqual(self.record['usb_download']['port'], 'COM13')
        self.assertIn('post_write_read_exception', self.record)
        self.assertEqual(FakeSerial.closed, 1)
    def test_already_exact_boot_needs_no_at(self):
        entry.enter_download(FakeHelper([[BOOT]]), PLAN, '1-9', self.record)
        self.assertEqual(FakeSerial.write_count, 0)
        self.assertEqual(self.record['serial_ports_opened'], 0)

class F9EntryTests(unittest.TestCase):
    def setUp(self):
        self.writes = []
        self.closes = 0
        self.response = [b'AT+CGMR\r\n+CG', b'MR: F9D_D_V0101-1.7.0_appVfixture\r\n', b'OK\r\n']
        outer = self

        class Serial(FakeSerial):
            mode = 'detach'
            def write(self, data):
                outer.writes.append(data)
                return len(data)

            def read(self, count):
                if outer.writes[-1] == entry.VERSION_WIRE:
                    return outer.response.pop(0) if outer.response else b''
                raise OSError('simulated detach')

            def close(self):
                outer.closes += 1

        serial = types.SimpleNamespace(**vars(FAKE_SERIAL))
        serial.Serial = Serial
        self.mod = patch.dict(sys.modules, {'serial': serial})
        self.mod.start()
        self.addCleanup(self.mod.stop)

    def test_probe_uses_cgmr_only(self):
        self.assertEqual(entry.read_f9_version(FakeHelper([[port()]]), '1-9'),
                         'F9D_D_V0101-1.7.0_appVfixture')
        self.assertEqual(self.writes, [entry.VERSION_WIRE])
        self.assertEqual(self.closes, 1)

    def test_runtime_to_renumbered_download(self):
        observed = dict(BOOT, port='COM77')
        other = dict(BOOT, port='COM12', usb_location='2-1')
        h = FakeHelper([[port(), other], [observed, other]])
        record = {}
        self.assertEqual(entry.enter_f9_download(h, '1-9', record), observed)
        self.assertEqual(self.writes, [entry.VERSION_WIRE, entry.AT_WIRE])
        self.assertEqual(record['runtime_version'], 'F9D_D_V0101-1.7.0_appVfixture')
        self.assertEqual(h.checked[-1], ('COM77', {
            'usb_location': '1-9', 'usb_vid': 0x17d1, 'usb_pid': 1}))

    def test_pm_runtime_to_download_requires_matching_cgmr(self):
        self.response = [b'+CGMR: F6D_D_V0101-V1.7.0_appVfixture\r\nOK\r\n']
        observed = dict(BOOT, port='COM77')
        h = FakeHelper([[port()], [observed]])
        self.assertEqual(entry.enter_download(h, None, '1-9', {}, version_pattern=entry.F6_NATIVE_VERSION),
                         observed)
        self.assertEqual(self.writes, [entry.VERSION_WIRE, entry.AT_WIRE])
        for version in (b'F9D_D_V0101-V1.7.0', b'F6D_A_V0101-V1.7.0', b'F6D_D_V0101-V1.7.1'):
            with self.subTest(version=version):
                self.writes.clear()
                self.response = [b'+CGMR: ' + version + b'\r\nOK\r\n']
                with self.assertRaises(ValueError):
                    entry.enter_download(FakeHelper([[port()]]), None, '1-9', {},
                                         version_pattern=entry.F6_NATIVE_VERSION)
                self.assertEqual(self.writes, [entry.VERSION_WIRE])

    def test_incompatible_or_unverified_runtime_cannot_reset(self):
        for answer in (
            b'+CGMR: F9D_D_V0101-1.7.1_appV1.7.0\r\nOK\r\n',
            b'+CGMR: F9D_D_V0101-1.7.01\r\nOK\r\n',
            b'+CGMR: F9D_A_V0101-1.7.0\r\nOK\r\n',
            b'+CGMR: F6D_D_V0101-1.7.0\r\nOK\r\n',
            b'+CGMR: F9D_D_V0101-1.7.0\r\n+CGMR: F9D_D_V0101-1.7.1\r\nOK\r\n',
            b'OK\r\n+CGMR: F9D_D_V0101-1.7.0\r\n',
            b'ERROR\r\n',
        ):
            with self.subTest(answer=answer):
                self.writes.clear()
                self.response=[answer]
                with self.assertRaises(ValueError):
                    entry.enter_f9_download(FakeHelper([[port()]]), '1-9', {})
                self.assertEqual(self.writes, [entry.VERSION_WIRE])

    def test_truncated_version_response_does_not_reset(self):
        self.response=[b'+CGMR: F9D_D_V0101-1.7.0\r\nOK']
        with patch.object(entry.time, 'monotonic', side_effect=[0, 0, 5]):
            with self.assertRaises(TimeoutError):
                entry.enter_f9_download(FakeHelper([[port()]]), '1-9', {})
        self.assertEqual(self.writes, [entry.VERSION_WIRE])

    def test_download_only_or_unknown_identity_does_not_reset(self):
        for ports in ([BOOT], [port(location='1-8')], [port(),port('COM22')]):
            with self.subTest(ports=ports), self.assertRaises(ValueError):
                entry.enter_f9_download(FakeHelper([ports]), '1-9', {})
        self.assertFalse(self.writes)

    def test_ambiguous_or_wrong_download_target_never_passes(self):
        for captured in ([BOOT, dict(BOOT,port='COM77')], [dict(BOOT,description='Other')]):
            with self.subTest(captured=captured):
                self.writes.clear()
                self.response=[b'+CGMR: F9D_D_V0101-V1.7.0\r\nOK\r\n']
                with self.assertRaises(ValueError):
                    entry.enter_f9_download(FakeHelper([[port()], captured]), '1-9', {})
                self.assertEqual(self.writes, [entry.VERSION_WIRE, entry.AT_WIRE])


class PortablePathTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='portable flash guard ')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.work = self.root / 'user task' / 'prepared plan'
        self.skill = self.root / 'relocated skill'
        self.plan = dict(PLAN, work_dir=str(self.work), tool_dir=str(self.work / 'vendor-tool'))
        self.output = self.work.parent / 'auto entry log'

    def test_external_sibling_output_accepts_spaces(self):
        self.assertEqual(entry.output_guard(self.plan, {}, self.skill, self.output), self.work.parent)
        self.assertFalse(self.output.exists())

    def test_output_escape_rejected_without_creating_directory(self):
        output = self.root / 'outside task'
        with self.assertRaises(ValueError):
            entry.output_guard(self.plan, {}, self.skill, output)
        self.assertFalse(output.exists())

    def test_prepared_plan_and_vendor_output_rejected(self):
        for output in (self.work, self.work / 'vendor-tool' / 'log'):
            with self.subTest(output=output), self.assertRaises(ValueError):
                entry.output_guard(self.plan, {}, self.skill, output)
            self.assertFalse(output.exists())

    def test_skill_workspace_rejected(self):
        skill = self.work.parent
        with self.assertRaises(ValueError):
            entry.output_guard(self.plan, {}, skill, self.output)
        self.assertFalse(self.output.exists())

    def test_sdk_and_project_paths_rejected(self):
        for profile in ({'project_root': str(self.work.parent)},
                        {'sdk': {'root': str(self.work.parent)}}):
            with self.subTest(profile=profile), self.assertRaises(ValueError):
                entry.output_guard(self.plan, profile, self.skill, self.output)
        self.assertFalse(self.output.exists())

    def cli_helper(self):
        plan = dict(self.plan, plan_sha256='fake-validated-hash', board_id='fake-board',
                    application={}, image_selection=['pkgflx0'], package_sha256='fake-package')
        fw = types.SimpleNamespace(boardctl=types.SimpleNamespace(read_json=Mock(side_effect=[plan, {}])),
                                   validate_plan=Mock(return_value={}), validate_authorization=Mock(),
                                   number=int, list_ports=Mock(side_effect=AssertionError('No USB access allowed')))
        argv = ['auto_enter_flash.py', '--plan', str(self.work / 'plan.json'),
                '--authorization', str(self.work.parent / 'authorization.json'),
                '--output-dir', str(self.output)]
        return fw, argv

    def test_default_dry_run_does_not_enumerate_or_open_com(self):
        fw, argv = self.cli_helper()
        with patch.object(sys, 'argv', argv), patch.object(entry, 'load_helper', return_value=fw), \
                patch.object(entry, 'enter_download', side_effect=AssertionError('No serial allowed')), \
                patch.object(entry, 'run_existing', side_effect=AssertionError('No flash allowed')), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(entry.main(), 0)
        result = json.loads((self.output / 'result.json').read_text(encoding='utf-8'))
        self.assertEqual(result['status'], 'validated_dry_run')
        self.assertFalse(result['device_accessed'])
        self.assertEqual(result['at_write_attempts'], 0)
        fw.validate_plan.assert_called_once()
        fw.validate_authorization.assert_called_once()
        fw.list_ports.assert_not_called()

    def test_invalid_authorization_creates_no_output(self):
        fw, argv = self.cli_helper()
        fw.validate_authorization.side_effect = ValueError('fake invalid authorization')
        with patch.object(sys, 'argv', argv), patch.object(entry, 'load_helper', return_value=fw), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(entry.main(), 2)
        self.assertFalse(self.output.exists())
        fw.list_ports.assert_not_called()

if __name__ == '__main__':
    suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    record = {'scope': 'offline fake providers only; no COM, AT, reset or flash',
              'tests': result.testsRun, 'failures': len(result.failures),
              'errors': len(result.errors), 'passed': result.wasSuccessful()}
    print(json.dumps(record, indent=2))
    raise SystemExit(0 if result.wasSuccessful() else 1)
