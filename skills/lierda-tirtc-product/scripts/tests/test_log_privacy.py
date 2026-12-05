"""Offline tests with generated dummy values. No external accounts or serial IO."""
import argparse
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import boardctl
import flash_windows
import serial_capture
from log_privacy import redact


class LogPrivacyTests(unittest.TestCase):
    def test_filter_sensitive_material_and_keep_audio_counters(self):
        sample = "SYNTHETIC_VALUE"
        key_label = "PRIVATE " + "KEY"
        lines = [
            f'{{"clientSecret":"{sample} escaped space","packets":112}}',
            f'Authorization: Basic {sample}',
            f'Cookie: session={sample}',
            f'--password "{sample} text"',
            'ssh' + f'://{sample}@example.invalid/project',
            f'user@{sample}.invalid:repo/file',
            f'-----BEGIN {key_label}-----', sample, f'-----END {key_label}-----',
            'frames=112 token_ready=100 ms retries=17',
        ]
        clean = redact("\n".join(lines))
        self.assertNotIn(sample, clean)
        self.assertIn(lines[-1], clean)
        self.assertIn('"packets":112', clean)

    def test_nested_payload_paths_service_keys_and_modem_responses(self):
        dummy = 'SYNTHETIC_MARKER'
        nested = json.dumps({'token': dummy + ' with spaces'})
        inputs = [
            json.dumps({'payload': nested}), json.dumps({'payload': json.dumps(nested)}),
            'provider=' + 'sk-' + 'proj-' + dummy, 'acct=' + 'xox' + 'b-' + dummy,
            'root=' + chr(92) * 2 + dummy + chr(92) + 'share path frames=123',
            'file=C:' + chr(92) + 'Users' + chr(92) + 'Test ' + dummy + chr(92) + 'a.log',
            'msisdn=' + dummy, 'usb_serial=' + dummy,
        ]
        for line in inputs:
            with self.subTest(line=line):
                self.assertNotIn(dummy, redact(line))
        self.assertIn('frames=123', redact(inputs[4]))
        private_ip = '.'.join(['192', '168', '34', '56'])
        self.assertNotIn(private_ip, redact('addr=' + private_ip + ' fps=8.25'))
        for address in ('fd00:' + ':123', 'fe80:' + ':123%interface'):
            self.assertNotIn(address, redact('ip=' + address + ' packets=3'))
        device_id = '1' * 15
        self.assertNotIn(device_id, redact('AT+CGSN\r\n\r\n' + device_id + '\r\nOK'))
        self.assertNotIn(device_id, redact('+CIMI: ' + device_id))
        normal = f'frames=42 time_ns={"1" * 19} packets=7 token_ready=1'
        self.assertEqual(redact(normal), normal)

    def test_snapshot_console_contains_only_summary(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'synthetic-local-project'
            root.mkdir()
            artifact = root / 'private-local-name.bin'
            artifact.write_bytes(b'synthetic')
            profile = root / 'board.json'
            profile.write_text(json.dumps({'project_root': str(root), 'board_id': 'private-board-alias',
                                           'artifacts': [str(artifact)]}), encoding='utf-8')
            snapshot = root / 'snapshot.json'
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                result = boardctl.main(['snapshot', '--profile', str(profile), '--output', str(snapshot)])
            self.assertEqual(result, 0)
            self.assertEqual(json.loads(out.getvalue()), {
                'status': 'snapshot_saved', 'artifacts': 1, 'git_status_available': False})
            self.assertEqual(json.loads(snapshot.read_text(encoding='utf-8'))['files'][0]['path'], str(artifact))

    def test_usb_inventory_details_require_explicit_option(self):
        port = SimpleNamespace(device='COM2', description='fixture-serial', serial_number='fixture-serial',
                               vid=1, pid=2, location='usb path', hwid='fixture-hwid')
        extra = SimpleNamespace(**{**vars(port), 'device': '/dev/fixture-sensitive-port'})
        serial = ModuleType('serial')
        tools = ModuleType('serial.tools')
        tools.list_ports = SimpleNamespace(comports=lambda: [port, extra])
        for detail in (False, True):
            with self.subTest(detail=detail):
                command = ['serial_capture', '--list-ports']
                if detail:
                    command.append('--show-usb-identity')
                out = io.StringIO()
                with patch.dict(sys.modules, {'serial': serial, 'serial.tools': tools}), \
                     patch.object(sys, 'argv', command), contextlib.redirect_stdout(out):
                    self.assertEqual(serial_capture.main(), 0)
                result = out.getvalue()
                self.assertIn(port.device, result)
                for field in (port.serial_number, port.hwid, port.location, extra.device):
                    self.assertEqual(detail, field in result)

    def test_flash_ports_full_identity_requires_opt_in(self):
        row = {'port': 'COM2', 'description': 'fixture description', 'usb_serial_number': 'dummy-serial',
               'usb_vid': 1, 'usb_pid': 2, 'usb_location': 'fixture-location', 'hwid': 'fixture-hwid'}
        for detail in (False, True):
            args = ['ports', '--show-usb-identity'] if detail else ['ports']
            out = io.StringIO()
            with patch.object(flash_windows, 'list_ports', return_value=[row]), contextlib.redirect_stdout(out):
                self.assertEqual(flash_windows.main(args), 0)
            expected = row if detail else {'port': 'COM2', 'usb_vid': 1, 'usb_pid': 2}
            self.assertEqual(json.loads(out.getvalue()), {'ports': [expected], 'opened_ports': []})

    def test_plan_hides_arguments_but_pins_exact_original(self):
        with tempfile.TemporaryDirectory() as temp:
            argv = [sys.executable, '--api-key', 'SYNTHETIC_VALUE']
            profile = {'build': {'cwd': temp, 'argv': argv, 'timeout_s': 10}}
            destination = Path(temp) / 'dry-run'
            boardctl.execute(profile, 'build', destination)
            plan = json.loads((destination / 'plan.json').read_text(encoding='utf-8'))
            self.assertNotIn(argv[-1], plan['argv'])
            self.assertIn('--api-key', plan['argv'])
            self.assertEqual(boardctl.command_hash(argv), plan['command_sha256'])

    def test_capture_saves_selected_alias_and_omits_usb_serials(self):
        class SimulatedPort:
            in_waiting = 16
            def open(self):
                self.chunks = iter((b"-----BEGIN PRIVATE ", b"KEY-----\n", b"dummy-body\n",
                                    b"-----END PRIVATE KEY-----\nframes=112\n"))
            def read(self, _):
                try:
                    return next(self.chunks)
                except StopIteration:
                    raise OSError("simulated disconnect")
            def close(self):
                pass

        fake = ModuleType('serial')
        fake.Serial = lambda **kw: SimulatedPort()
        fake.SerialException = OSError
        fake_tools = ModuleType('serial.tools')
        fake_tools.list_ports = SimpleNamespace(comports=lambda: [
            SimpleNamespace(device=name, description='fixture', serial_number='dummy-serial',
                            vid=1, pid=2, location='port', hwid='dummy-hwid')
            for name in ('fixture-selected', 'fixture-unused')])
        with tempfile.TemporaryDirectory() as temp:
            args = argparse.Namespace(list_ports=False, baud=115200, port=[('boardA', 'fixture-selected')],
                                      duration=5, reconnect=False, raw=False, output=Path(temp))
            with patch.dict(sys.modules, {'serial': fake, 'serial.tools': fake_tools}), \
                 patch.object(serial_capture, 'arguments', return_value=args), \
                 contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(serial_capture.main(), 0)
            meta = (Path(temp) / 'capture.json').read_text(encoding='utf-8')
            log = (Path(temp) / 'boardA.log').read_text(encoding='utf-8')
            self.assertNotIn('dummy-body', log)
            self.assertIn('frames=112', log)
            self.assertIn('boardA', meta)
            for private in ('dummy-serial', 'dummy-hwid', 'fixture-unused'):
                self.assertNotIn(private, meta)
            self.assertFalse(list(Path(temp).glob('*.raw')))


if __name__ == '__main__':
    unittest.main()
