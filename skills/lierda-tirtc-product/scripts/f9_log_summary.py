"""Summarize observations from a serial_capture log of the public OpenKit applications."""
from collections import Counter
from pathlib import Path
import re


# serial_capture writes a UTC timestamp, host clock and alias ahead of the UART payload.
# Only match a firmware tag at the start of a complete payload. A chat line may quote a log.
HEADER = re.compile(rb"^\S+ host_mono_ms=[0-9]+(?:\.[0-9]+)? device=[^\s]+ ")
TAG = re.compile(rb"\[([A-Za-z0-9-]+)\]\s+")
NUMBER = re.compile(rb"(?:^|\s)([A-Za-z][A-Za-z0-9_]*)=([0-9]{1,10})(?=\s|$)")
MAX_LINE = 128 * 1024

EVENTS = {
    "BOOT-STAGE": [
        (rb"display=1 uptime_ms=", "display_started"),
        (rb"display=0 uptime_ms=", "display_start_failed"),
        (rb"workers_spawned uptime_ms=", "workers_started"),
    ],
    "tirtc": [(rb"(?:startup failed; UI was not started|UI startup failed; inspect LCD/touch logs)",
               "ui_start_failed")],
    "network10": [
        (rb"valid=1 sim=\d+ reg=\d+ data=1 pending=[01]:", "data_connected"),
        (rb"valid=1 sim=\d+ reg=\d+ data=0 pending=[01]:", "data_disconnected"),
        (rb"recovery request failed: -?\d+\b", "network_recovery_failed"),
    ],
    "BIND": [
        (rb"server binding verified; mqtt token issued len=\d+", "binding_verified"),
        (rb"server reports device unbound; rebind required", "binding_required"),
        (rb"token HTTP transport failed", "binding_transport_failed"),
    ],
    "AI-AUDIO": [
        (rb"ES8311 init failed ret=-?\d+\b", "codec_init_failed"),
        (rb"record failed ret=-?\d+\b", "record_failed"),
        (rb"play failed ret=-?\d+\b", "play_failed"),
    ],
}
PM_EVENTS = {
    "BOOT": [(rb"powerup_reason=\d+\b", "boot_reported")],
    "BOOT45": [(rb"powerup_reason=\d+\b", "boot_reported")],
    "OLED": [
        (rb"SSD1306 reinit ret=0\b", "oled_initialized"),
        (rb"SSD1306 reinit ret=-?[1-9]\d*\b", "oled_init_failed"),
    ],
    "assets14": [
        (rb"INSTALL_OK files=7 updated=\d+ skipped=\d+\b", "resources_installed"),
        (rb"INSTALL_FAILED error=-?\d+\b", "resource_install_failed"),
        (rb"LOAD_OK font=\d+ bg=\d+\b", "resources_loaded"),
        (rb"LOAD_FAILED error=-?\d+\b", "resource_load_failed"),
        (rb"loader task failed ret=-?\d+\b", "resource_load_failed"),
    ],
    "AI-LATENCY": [
        (rb"request=\d+ start=0 ms\b", "ai_start_reported"),
        (rb"first_audio_submit=\d+ ms\b", "ai_first_submit_reported"),
    ],
}

# These are cumulative firmware reports. Summing periodic and final lines double counts.
# Each selected subset has its own meaning and sampling time. Never infer on-air loss.
REPORTS = {
    "CALL-SDK": ("final", "a_seen", "a_fwd", "a_invalid", "v_seen", "v_fwd", "v_invalid"),
    "AV-AUDIO-RX": ("final", "in", "queued", "format", "muted", "full", "stale"),
    "AV-AUDIO-PLAY": ("final", "hal_ok", "hal_busy", "hal_fail", "rebuffer", "starve"),
    "AV-AUDIO-TX": ("final", "ok", "timeout", "enc_fail", "txq_drop", "sdk_ok", "sdk_busy", "sdk_fail"),
    "MEDIA-VLCD": ("final", "pub", "pub_fail", "consume", "replace", "lcd_ok", "direct_fail", "lvgl_fail"),
    "VIDEO40-RX": ("in", "size_drop", "format_drop", "lock_drop", "replaced", "decode_drop", "memory_drop"),
}


def next_checks(events, reports):
    checks = []
    if events["display_start_failed"] or events["ui_start_failed"] or events["oled_init_failed"]:
        checks.append("核对原理图上的屏幕供电、复位、总线和项目的屏幕驱动配置。")
    if events["resource_install_failed"] or events["resource_load_failed"]:
        checks.append("核对 PM Pro 外置存储及配套资源。按同版安装器的 INSTALL_OK 和正式应用的 LOAD_OK 分别确认。")
    if events["ai_start_reported"] and not events["ai_first_submit_reported"]:
        checks.append("按同一请求检查凭证、RTC 建连和首个音频提交，确认采集覆盖了完整 AI 请求。")
    if events["network_recovery_failed"] or (events["data_disconnected"] and not events["data_connected"]):
        checks.append("核对 SIM、注册状态和 PDP 数据连接，随后在业务发起时再采一次。")
    if events["binding_required"] or events["binding_transport_failed"]:
        checks.append("在本机区分绑定服务传输失败与服务端报告未绑定，再核对该设备在小钛的绑定状态。")
    if any(events[k] for k in ("codec_init_failed", "record_failed", "play_failed")):
        checks.append("按录音或播放方向核对编解码器供电、音频接口及驱动返回值。")
    rx = reports.get("AV-AUDIO-RX", {})
    play = reports.get("AV-AUDIO-PLAY", {})
    if rx.get("full") or rx.get("format") or play.get("hal_fail") or play.get("starve"):
        checks.append("同一通话对齐 SDK 转发、音频入队和播放 HAL 计数，复核数据格式与播放时序。")
    tx = reports.get("AV-AUDIO-TX", {})
    if tx.get("enc_fail") or tx.get("txq_drop") or tx.get("sdk_fail") or tx.get("timeout"):
        checks.append("分别检查麦克风取帧、编码、发送队列、SDK 接纳，一次只改变一个变量。")
    video = reports.get("VIDEO40-RX", {})
    lcd = reports.get("MEDIA-VLCD", {})
    if any(value for key, value in video.items() if key != "in") or any(
        lcd.get(k) for k in ("pub_fail", "replace", "direct_fail", "lvgl_fail")
    ):
        checks.append("复核下行视频格式、解码槽和 UI 替换，再对齐同一通话的 SDK 与 LCD 最终计数。")
    return checks


def summarize(path: Path, *, pm=False) -> dict:
    """Return only fixed labels, numeric aggregates and static next checks."""
    rules = {**EVENTS, **PM_EVENTS} if pm else EVENTS
    events, samples = Counter(), Counter()
    latest = {}
    lines = matched = 0
    with path.open("rb") as log:
        while raw := log.readline(MAX_LINE):
            lines += 1
            if len(raw) == MAX_LINE and not raw.endswith(b"\n"):
                while raw and not raw.endswith(b"\n"):
                    raw = log.readline(MAX_LINE)
                continue
            header = HEADER.match(raw)
            if not header:
                continue
            payload = raw[header.end():].lstrip()
            tag = TAG.match(payload)
            if not tag:
                continue
            name = tag[1].decode("ascii")
            message = payload[tag.end():]
            if name in REPORTS:
                allowed = REPORTS[name]
                fields = {}
                for field, value in NUMBER.findall(message):
                    key = field.decode("ascii")
                    if key in allowed:
                        number = int(value)
                        if key in fields or number > 0xffffffff:
                            break
                        fields[key] = number
                else:
                    if len(fields) == len(allowed) and fields.get("final", 0) in (0, 1):
                        latest[name] = {key: fields[key] for key in allowed}
                        samples[name] += 1
                        matched += 1
            else:
                for pattern, event in rules.get(name, ()):
                    if re.match(pattern, message):
                        events[event] += 1
                        matched += 1
                        break
    checks = next_checks(events, latest)
    if not matched:
        checks.append("这段采集没有可识别的应用日志。核对应用的串口路由，在对应功能运行时重新采集。")
    return {
        "status": "markers_observed" if matched else "no_supported_markers",
        "lines_observed": lines,
        "matched_lines": matched,
        "event_message_counts": dict(events),
        "report_message_counts": dict(samples),
        "latest_report_by_tag": latest,
        "interpretation": "事件按日志条数计。每个标签独立保留最后一个快照；final=1 表示固件报告该阶段结束。跨标签可能属于不同通话。缺项表示未观察到，数值不代表空口丢包率或实听效果。",
        "next_checks": checks,
    }
