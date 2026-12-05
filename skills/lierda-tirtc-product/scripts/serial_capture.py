#!/usr/bin/env python3
"""Bounded, receive-only serial capture. pyserial is loaded only when needed."""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import threading
import time

from log_privacy import LogRedactor, port_overview, redact


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds")


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def parse_port(value: str) -> tuple[str, str]:
    alias, sep, port = value.partition("=")
    if not sep:
        port = alias
        alias = re.sub(r"[^A-Za-z0-9_.-]+", "_", port).strip("_")
        if re.fullmatch(r"(?i)(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", alias):
            alias = "port_" + alias
    reserved = re.fullmatch(r"(?i)(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", alias)
    if not port or reserved or alias.endswith(".") or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", alias):
        raise argparse.ArgumentTypeError("Supply a local port or use boardA=PORT")
    return alias, port


def arguments() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--list-ports", action="store_true", help="Print available ports and exit")
    p.add_argument("--show-usb-identity", action="store_true",
                   help="With --list-ports, include full local device names, USB serials and hardware IDs")
    p.add_argument("--port", action="append", type=parse_port, default=[],
                   metavar="ALIAS=PORT", help="Repeat for multiple boards; alias is optional")
    p.add_argument("--baud", type=int, default=115200)
    p.add_argument("--output", type=Path, help="New capture directory; existing capture files are never overwritten")
    p.add_argument("--duration", type=float, help="Bounded capture duration in seconds, >0 and <=86400")
    p.add_argument("--reconnect", action="store_true", help="Retry the same selected port after disconnect")
    p.add_argument("--raw", action="store_true", help="OPT IN: also save exact received bytes; may contain credentials")
    args = p.parse_args()
    if args.list_ports:
        return args
    if args.show_usb_identity:
        p.error("--show-usb-identity requires --list-ports")
    if not args.port or args.output is None or args.duration is None:
        p.error("capture requires --port, --output and --duration")
    if not 0 < args.duration <= 86400 or args.baud <= 0:
        p.error("--duration must be >0 and <=86400, and --baud must be positive")
    if len({a.casefold() for a, _ in args.port}) != len(args.port):
        p.error("port aliases must be unique")
    if len({v.casefold() for _, v in args.port}) != len(args.port):
        p.error("do not capture the same port twice")
    return args


def main() -> int:
    args = arguments()
    try:
        import serial
        from serial.tools import list_ports
    except ImportError:
        print("pyserial is required. Install in your chosen Python environment: python -m pip install pyserial",
              file=sys.stderr)
        return 2
    ports = sorted(list_ports.comports(), key=lambda p: p.device)
    inventory = [{"port": p.device, "description": p.description,
                  "serial_number": p.serial_number, "vid": p.vid, "pid": p.pid,
                  "location": p.location, "hwid": p.hwid} for p in ports]
    if args.list_ports:
        if not args.show_usb_identity:
            inventory = [port_overview(row) for row in inventory]
        print(json.dumps(inventory, ensure_ascii=False, indent=2))
        return 0
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    wanted = [out / "capture.json", out / "events.jsonl"]
    for alias, _ in args.port:
        wanted.append(out / f"{alias}.log")
        if args.raw:
            wanted.append(out / f"{alias}.raw")
    if any(p.exists() for p in wanted):
        print("Capture files already exist; choose a new --output directory.", file=sys.stderr)
        return 2
    start_mono = time.monotonic()
    deadline = start_mono + args.duration
    stop = threading.Event()
    lock = threading.Lock()
    stats = {}
    metadata = {"schema_version": 1, "started_utc": utc_now(), "baud": args.baud,
                "duration_limit_s": args.duration, "reconnect": args.reconnect,
                "raw_opt_in": args.raw, "selected_ports": [],
                "time_basis": "UTC host receive timestamp and host monotonic since capture start; not device or acoustic time",
                "mode": "receive only; no write/reset/flash commands; DTR/RTS not asserted by this script",
                "redaction": "best effort; inspect logs and metadata before external sharing"}
    for alias, port in args.port:
        match = next((p for p in inventory if p["port"].casefold() == port.casefold()), {})
        metadata["selected_ports"].append({"alias": alias, "port": port,
                                           "vid": match.get("vid"), "pid": match.get("pid")})
        stats[alias] = {"bytes": 0, "lines": 0, "opens": 0, "errors": 0, "last_error": None}
    (out / "capture.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    event_file = (out / "events.jsonl").open("x", encoding="utf-8", buffering=1)

    def event(alias: str, kind: str, detail: str = "") -> None:
        item = {"utc": utc_now(), "host_mono_ms": round((time.monotonic() - start_mono) * 1000, 3),
                "device_alias": alias, "event": kind, "detail": redact(detail)}
        with lock:
            event_file.write(json.dumps(item, ensure_ascii=False) + "\n")

    def worker(alias: str, port: str) -> None:
        st = stats[alias]
        pending = bytearray()
        redactor = LogRedactor()
        discard_long_line = False
        raw_file = (out / f"{alias}.raw").open("xb") if args.raw else None
        with (out / f"{alias}.log").open("x", encoding="utf-8", buffering=1) as log:
            def write_line(chunk: bytes, partial: bool = False) -> None:
                text = chunk.decode("utf-8", errors="replace").rstrip("\r\n")
                stamp = f"{utc_now()} host_mono_ms={(time.monotonic() - start_mono) * 1000:.3f} device={alias} "
                log.write(stamp + ("[CAPTURE partial] " if partial else "") + redactor.line(text) + "\n")
                st["lines"] += 1

            try:
                while not stop.is_set() and time.monotonic() < deadline:
                    connection = None
                    try:
                        connection = serial.Serial(port=None, baudrate=args.baud, timeout=0.25,
                                                   xonxoff=False, rtscts=False, dsrdtr=False)
                        # Configure before open; some USB drivers can still briefly toggle lines on open.
                        connection.dtr = False
                        connection.rts = False
                        if os.name != "nt":
                            connection.exclusive = True
                        connection.port = port
                        connection.open()
                        st["opens"] += 1
                        event(alias, "opened", port)
                        with lock:
                            print(f"Recording {alias}", flush=True)
                        while not stop.is_set() and time.monotonic() < deadline:
                            chunk = connection.read(max(1, min(connection.in_waiting, 4096)))
                            if not chunk:
                                continue
                            st["bytes"] += len(chunk)
                            if raw_file:
                                raw_file.write(chunk)
                                raw_file.flush()
                            pending.extend(chunk)
                            while b"\n" in pending:
                                line, _, tail = pending.partition(b"\n")
                                pending[:] = tail
                                if not discard_long_line:
                                    write_line(line)
                                discard_long_line = False
                            if len(pending) >= 65536:
                                if not discard_long_line:
                                    write_line(b"<oversize serial line omitted>", partial=True)
                                discard_long_line = True
                                pending.clear()
                    except (serial.SerialException, OSError, ValueError) as exc:
                        st["errors"] += 1
                        st["last_error"] = redact(str(exc))
                        event(alias, "port_error", str(exc))
                        with lock:
                            print(f"{alias}: {redact(str(exc))}", file=sys.stderr, flush=True)
                    finally:
                        if connection is not None:
                            connection.close()
                        if pending:
                            if not discard_long_line:
                                write_line(bytes(pending), partial=True)
                            pending.clear()
                        discard_long_line = False
                    if not args.reconnect:
                        break
                    remaining = deadline - time.monotonic()
                    if remaining > 0:
                        stop.wait(min(1.0, remaining))
            finally:
                if raw_file:
                    raw_file.close()
                event(alias, "capture_end", f"bytes={st['bytes']} lines={st['lines']}")

    threads = [threading.Thread(target=worker, args=p, name=p[0], daemon=False) for p in args.port]
    for thread in threads:
        thread.start()
    try:
        while any(t.is_alive() for t in threads) and time.monotonic() < deadline:
            stop.wait(min(0.25, max(0, deadline - time.monotonic())))
    except KeyboardInterrupt:
        event("capture", "interrupted")
    finally:
        stop.set()
        for thread in threads:
            thread.join()
        event_file.close()
    metadata.update(ended_utc=utc_now(), elapsed_s=round(time.monotonic() - start_mono, 3), stats=stats)
    metadata["files"] = [{"name": p.name, "bytes": p.stat().st_size,
                           "sha256": file_hash(p)}
                          for p in wanted if p.is_file() and p.name != "capture.json"]
    (out / "capture.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    print("Capture finished.")
    # A capture with no received bytes cannot support a successful test conclusion.
    return 0 if all(s["bytes"] > 0 for s in stats.values()) else 2


if __name__ == "__main__":
    raise SystemExit(main())
