"""Offline tests for OpenKit diagnostics, using generated serial transcripts only."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import f9_board
from f9_log_summary import MAX_LINE, summarize


def captured(payload):
    return b"2030-01-01T00:00:00.000+00:00 host_mono_ms=3.200 device=board " + payload + b"\n"


def report(*payloads, pm=False):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "board.log"
        path.write_bytes(b"".join(map(captured, payloads)))
        return summarize(path, pm=pm)


class LogSummaryTests(unittest.TestCase):
    def test_stage_observations_ignore_untrusted_tail(self):
        out = report(b"[BOOT-STAGE] display=1 uptime_ms=381 app_ms=50",
                     b"[network10] valid=1 sim=2 reg=1 data=1 pending=0: private fixture",
                     b"[BIND] server reports device unbound; rebind required",
                     b"[AI-AUDIO] play failed ret=-4", b"[AI-AUDIO] play failed ret=-4",
                     b"[AI-AUDIO] unknown user-text [BIND] server reports device unbound; rebind required")
        self.assertEqual(out["event_message_counts"], {
            "display_started": 1, "data_connected": 1, "binding_required": 1, "play_failed": 2,
        })
        self.assertTrue(out["next_checks"])
        self.assertEqual(out["matched_lines"], 5)
        self.assertNotIn("private", json.dumps(out))
        self.assertNotIn("-4", json.dumps(out))

    def test_no_known_markers_and_no_data_are_not_health_evidence(self):
        for out in (report(), report(b"[CAPTURE partial] [AI-AUDIO] play failed ret=8",
                                      b"\xff\x00", b"[CHAT] [AI-AUDIO] play failed ret=8")):
            self.assertEqual(out["status"], "no_supported_markers")
            self.assertEqual(out["latest_report_by_tag"], {})
            self.assertTrue(out["next_checks"])

    def test_media_snapshots_are_not_summed_and_do_not_report_ids(self):
        def sdk(final, v):
            return (b"[CALL-SDK] id=654321 gen=123456 wx=1 final=%d ms=5000 "
                    b"a_seen=500 a_fwd=499 a_invalid=1 a_gap_max_ms=90 a_idle_ms=1 "
                    b"v_seen=%d v_fwd=%d v_invalid=0 extra_private=765432" % (final, v, v))
        out = report(sdk(0, 28), sdk(1, 75),
                     b"[MEDIA-VLCD] gen=1 final=1 pub=75 pub_fail=0 pub_sum_ms=45 consume=74 "
                     b"replace=1 lcd_ok=74 direct=74 lvgl=0 direct_fail=0 lvgl_fail=0")
        self.assertEqual(out["report_message_counts"], {"CALL-SDK": 2, "MEDIA-VLCD": 1})
        self.assertEqual(75, out["latest_report_by_tag"]["CALL-SDK"]["v_seen"])
        self.assertEqual(74, out["latest_report_by_tag"]["MEDIA-VLCD"]["lcd_ok"])
        self.assertTrue(out["next_checks"])
        for confidential in ("654321", "123456", "765432", "extra_private", "2030-01-01"):
            self.assertNotIn(confidential, json.dumps(out))

    def test_invalid_and_overlength_rows_do_not_overwrite_valid_sample(self):
        good = b"[AV-AUDIO-PLAY] final=0 hal_ok=35 hal_busy=1 hal_fail=0 rebuffer=0 starve=2"
        out = report(good, good.replace(b"hal_ok=35", b"hal_ok=4294967296"), good + b" final=1",
                     good.replace(b"final=0", b"final=2"), b"x" * (MAX_LINE + 4) + good)
        self.assertEqual(out["lines_observed"], 5)
        self.assertEqual(out["matched_lines"], 1)
        self.assertEqual(2, out["latest_report_by_tag"]["AV-AUDIO-PLAY"]["starve"])
        self.assertTrue(out["next_checks"])

    def test_pm_installer_and_formal_application_are_distinct(self):
        out = report(b"[BOOT] powerup_reason=1 ret=0",
                     b"[AI-LATENCY] request=8 start=0 ms",
                     b"[assets14] INSTALL_OK files=7 updated=2 skipped=5",
                     b"[assets14] LOAD_FAILED error=-74; synthetic detail",
                     b"[preferences] LOAD_OK font=12 bg=34",
                     b"[CAPTURE partial] [assets14] LOAD_OK font=12 bg=34",
                     pm=True)
        self.assertEqual(out["event_message_counts"], {
            "boot_reported": 1, "ai_start_reported": 1, "resources_installed": 1, "resource_load_failed": 1,
        })
        self.assertTrue(out["next_checks"])
        self.assertNotIn("synthetic detail", json.dumps(out))
        formal = report(b"[assets14] LOAD_OK font=12 bg=34", pm=True)
        self.assertEqual(formal["event_message_counts"], {"resources_loaded": 1})
        loader = report(b"[assets14] loader task failed ret=-4", pm=True)
        self.assertEqual(loader["event_message_counts"], {"resource_load_failed": 1})

    def test_board_capture_saves_summary_without_echoing_firmware_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            port = {"port": "COM77", "usb_location": "fixture", "usb_vid": f9_board.entry.RUNTIME_VID,
                    "description": "Lierda At Port"}
            def record(*args, **kwargs):
                folder = work / "capture"
                folder.mkdir()
                (folder / "board.log").write_bytes(captured(b"[tirtc] UI startup failed; inspect LCD/touch logs"))
                return type("Result", (), {"returncode": 0})()
            with patch.object(f9_board.flash, "list_ports", return_value=[port]), \
                 patch.object(f9_board.flash, "check_target"), patch.object(f9_board.subprocess, "run", side_effect=record):
                path = f9_board.capture(work, "fixture", "at", 1)
            self.assertEqual("capture/board.log", path)
            result = json.loads((work / "capture/summary.json").read_text(encoding="utf8"))
            self.assertEqual(result["event_message_counts"]["ui_start_failed"], 1)
            self.assertNotIn("inspect LCD/touch logs", json.dumps(result))


if __name__ == "__main__":
    unittest.main()
