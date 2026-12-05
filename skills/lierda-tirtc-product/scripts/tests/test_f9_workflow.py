"""Offline workflow tests. No serial device, network, vendor executable or firmware is required."""
from contextlib import redirect_stdout
import hashlib
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import f9_board as board


class WorkflowTests(unittest.TestCase):
    def test_runtime_selection_never_defaults_to_first_of_two_devices(self):
        port = {'usb_vid': board.entry.RUNTIME_VID, 'description':'Lierda AT Port', 'usb_location':'A'}
        with patch.object(board.flash, 'list_ports', return_value=[port,dict(port,usb_location='B')]):
            with self.assertRaises(ValueError):
                board.runtime_location(None)
            self.assertEqual('B', board.runtime_location('B'))

    def test_identify_queries_only_cgmr_and_reports_no_private_suffix(self):
        from unittest.mock import MagicMock
        port = {'port': 'COM77', 'usb_location': 'fixture', 'usb_vid': board.entry.RUNTIME_VID,
                'description': 'Lierda At Port'}
        for version, result in [('1.7.0', 0), ('1.7.1', 1)]:
            with self.subTest(version=version), tempfile.TemporaryDirectory() as tmp:
                serial = MagicMock()
                serial.write.side_effect = len
                serial.read.return_value = (f'+CGMR: F9D_D_V0101-{version}_appVprivatefixture\r\nOK\r\n').encode()
                out = io.StringIO()
                with patch.object(board.flash, 'list_ports', return_value=[port]), \
                     patch.object(board.entry, 'runtime_connection', return_value=(serial, {})), \
                     patch.object(board.flash, 'check_target'), patch.object(board.flash, 'run_plan') as flash, \
                     redirect_stdout(out):
                    code = board.main(['identify', '--work-dir', str(Path(tmp) / 'id'), '--usb-location', 'fixture'])
                self.assertEqual(result, code)
                serial.write.assert_called_once_with(b'AT+CGMR\r\n')
                serial.close.assert_called_once()
                flash.assert_not_called()
                self.assertNotIn('privatefixture', out.getvalue())
                self.assertEqual('verified_f9_170' in out.getvalue(), result == 0)

    def test_offline_deploy_and_authorized_deploy_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            pkg=root/'synthetic.binpkg'
            pkg.touch()
            plan={'package_path':str(pkg),'package_sha256':'digest','application':{},
                  'tool_dir':str(root),'operation':'flash_application','plan_sha256':'plan',
                  'board_id':'f9','port':'COM1','target_identity':{}}
            calls=[]
            def mark(name, result):
                def run(*args, **kwargs):
                    calls.append(name)
                    return result
                return run
            with patch.object(board,'prepare',side_effect=mark('prepare',(root/'plan.json',plan))), \
                 patch.object(board,'release_suffix',return_value='fixture'), \
                 patch.object(board,'runtime_location',side_effect=mark('select','A')), \
                 patch.object(board.entry,'enter_f9_download',side_effect=mark('enter',{})), \
                 patch.object(board.flash,'run_plan',side_effect=mark('write',{'status':'flashed_not_verified'})), \
                 patch.object(board,'verify_boot',side_effect=mark('version','fixture')), \
                 patch.object(board,'capture',side_effect=mark('capture','capture/board.log')),redirect_stdout(io.StringIO()):
                argv=['deploy','--package',str(pkg),'--tool-dir',str(root)]
                self.assertEqual(0,board.main([*argv,'--work-dir',str(root/'offline')]))
                self.assertEqual(calls,['prepare'])
                calls.clear()
                self.assertNotEqual(0, board.main([*argv,'--work-dir',str(root/'denied'),'--execute']))
                self.assertEqual(calls,[])
                self.assertEqual(0,board.main([*argv,'--work-dir',str(root/'apply'),'--execute','--user-request','fixture approval']))
                self.assertEqual(calls,['prepare','select','enter','prepare','write','version','capture'])

    def test_old_application_is_not_accepted_after_restart(self):
        with patch.object(board.entry, 'read_f9_version', return_value='F9D_D_V0101-1.7.0_appVprevious'):
            with self.assertRaisesRegex(ValueError, 'differs'):
                board.verify_boot('A','1.7.0_appVcurrent')

    def test_runtime_version_accepts_both_vendor_prefix_formats(self):
        for prefix in ('F9D_D_V0101-V', 'F9D_D_V0101-'):
            suffix = '1.7.0_appVfixture'
            with patch.object(board.entry, 'read_f9_version', return_value=prefix + suffix):
                self.assertEqual(prefix + suffix, board.verify_boot('A', suffix))

    def test_matching_local_package_is_usable_offline(self):
        data = b'synthetic public image'
        digest = hashlib.sha256(data).hexdigest()
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(board, 'urlopen', side_effect=AssertionError), \
             patch.dict(board.RELEASES, {'hm-pro': (board.REFERENCE, len(data), digest)}), \
             patch.object(board.flash.boardctl, 'inspect_package') as inspect:
            root = Path(tmp)
            source = root / 'source.binpkg'
            source.write_bytes(data)
            work = root / 'task'
            work.mkdir()
            result = board.fetch(work, local_package=source)
            self.assertEqual(result['sha256'], board.flash.file_hash(work / result['file']))
            inspect.assert_called_once()
            self.assertEqual(source.read_bytes(), data)

    def test_vendor_archive_extracts_only_verified_files(self):
        import hashlib
        import zipfile
        record = {'role':'runtime', 'path':'dist_rel/entry.bin', 'bytes':4,
                  'sha256':hashlib.sha256(b'good').hexdigest()}
        manifest = {'vendor_tool':{'version':'fixture'}, 'distribution':{'member_directory':'cli'},
                    'files':[record]}
        with tempfile.TemporaryDirectory() as tmp, patch.object(board.flash.boardctl,'read_json',return_value=manifest):
            root = Path(tmp)
            for name, blob in [('bad', b'fake'), ('valid', b'good')]:
                with self.subTest(name=name):
                    archive = root / (name + '.zip')
                    work = root / name
                    work.mkdir()
                    with zipfile.ZipFile(archive,'w') as zf:
                        zf.writestr('cli/dist_rel/entry.bin', blob)
                        zf.writestr('cli/../extra', b'ignore')
                    manifest['distribution'].update(bytes=archive.stat().st_size, sha256=board.flash.file_hash(archive))
                    if name == 'valid':
                        self.assertEqual(board.acquire_tools(work, archive)['status'], 'vendor_files_verified')
                        self.assertEqual((work/'cli/dist_rel/entry.bin').read_bytes(), b'good')
                    else:
                        with self.assertRaises(ValueError):
                            board.acquire_tools(work, archive)
                        self.assertFalse((work/'cli').exists())
                    self.assertFalse((work/'extra').exists())


    def test_pro_resource_installer_is_not_a_formal_application(self):
        data = b'[assets14] installer starting\0V1.7.0_appVpro_release\0'
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(board.flash.boardctl, 'inspect_package',
                          return_value={'images': [{'bytes': len(data)}]}):
            path = Path(tmp) / 'synthetic.binpkg'
            path.write_bytes(data)
            with self.assertRaisesRegex(ValueError, 'resource installer'):
                board.release_suffix(path, pro=True)
            self.assertEqual(board.release_suffix(path), '1.7.0_appVpro_release')

    def test_download_does_not_save_different_content(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(board,'urlopen',return_value=io.BytesIO(b'wrong')):
            with self.assertRaises(ValueError):
                board.fetch(Path(tmp))
            self.assertEqual(list(Path(tmp).iterdir()),[])

    def test_wrong_usb_location_cannot_supply_application_log(self):
        with patch.object(board.flash,'list_ports',return_value=[
            {'usb_location':'B','usb_vid':board.entry.RUNTIME_VID,'description':'Lierda At Port'}]), \
             patch.object(board.subprocess,'run') as spawn:
            with self.assertRaises(ValueError):
                board.capture(Path('.'),'A','at',30)
            spawn.assert_not_called()
