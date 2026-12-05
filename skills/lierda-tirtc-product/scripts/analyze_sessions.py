#!/usr/bin/env python3
"""Analyze device-reported session timings, never UART timestamps as acoustic latency."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
import re
import sys


DEFAULT_CONFIG = {
    "schema_version": 1,
    "patterns": [
        {"event": "boot", "regex": r"\[BOOT\] powerup_reason=\d+"},
        {"event": "start", "regex": r"\[AI-LATENCY\] request=(?P<request>\d+) start=(?P<ms>\d+(?:\.\d+)?) ms"},
        {"event": "credential", "regex": r"\[AI-LATENCY\] token_ready=(?P<ms>\d+(?:\.\d+)?) ms"},
        {"event": "rtc", "regex": r"\[AI-LATENCY\] whip_ready=(?P<ms>\d+(?:\.\d+)?) ms"},
        {"event": "session", "regex": r"\[AI-LATENCY\] session_ready=(?P<ms>\d+(?:\.\d+)?) ms"},
        {"event": "first_submit", "regex": r"\[AI-LATENCY\] first_audio_submit=(?P<ms>\d+(?:\.\d+)?) ms"},
        {"event": "end", "regex": r"\[AI\] request=(?P<request>\d+) complete result=(?P<result>-?\d+) resources released"},
        {"event": "fault", "regex": r"\[AI\] state=\d+ error=(?P<result>-[1-9]\d*|[1-9]\d*)\b"},
        {"event": "warning", "regex": r"jitter-audio-skip|recv-old-seg"},
    ],
    "device_regex": r"^(?:\S+\s+host_mono_ms=\d+(?:\.\d+)?\s+)?device=(?P<device>[A-Za-z0-9_.-]+)\b",
    "required_events": ["start", "credential", "rtc", "session", "first_submit", "end"],
    "phase_order": ["start", "credential", "rtc", "session", "first_sdk", "first_decode", "first_submit", "audible"],
    "startup_event": "first_submit",
    "thresholds_ms": {},
    "minimum_sessions_per_device": 1,
}


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def load_config(path: Path | None) -> dict:
    config = dict(DEFAULT_CONFIG)
    if path:
        custom = json.loads(path.read_text(encoding="utf-8-sig"))
        unknown = set(custom) - set(DEFAULT_CONFIG)
        if unknown:
            raise ValueError(f"Unknown configuration keys: {', '.join(sorted(unknown))}")
        config.update(custom)
    if config["schema_version"] != 1:
        raise ValueError("Only schema_version=1 is supported")
    if not isinstance(config["patterns"], list) or not config["patterns"]:
        raise ValueError("patterns must be a nonempty list")
    compiled = []
    for item in config["patterns"]:
        if set(item) != {"event", "regex"} or not re.fullmatch(r"[a-z][a-z0-9_]*", item["event"]):
            raise ValueError("Each pattern needs exactly event (lowercase name) and regex")
        regex = re.compile(item["regex"])
        if item["event"] == "end" and "result" not in regex.groupindex:
            raise ValueError("An end pattern must capture result; an unverified end is not a successful release")
        compiled.append((item["event"], regex))
    if not isinstance(config["phase_order"], list) or not config["phase_order"] or config["phase_order"][0] != "start":
        raise ValueError("phase_order must begin with start")
    if len(set(config["phase_order"])) != len(config["phase_order"]):
        raise ValueError("phase_order must not repeat events")
    if not {"start", "end", config["startup_event"]}.issubset(config["required_events"]):
        raise ValueError("required_events must include start, end and startup_event")
    known_events = {name for name, _ in compiled}
    if not set(config["required_events"]).issubset(known_events):
        raise ValueError("Every required event must have a regex pattern")
    if config["startup_event"] not in config["phase_order"]:
        raise ValueError("startup_event must occur in phase_order")
    if not isinstance(config["minimum_sessions_per_device"], int) or config["minimum_sessions_per_device"] < 1:
        raise ValueError("minimum_sessions_per_device must be a positive integer")
    if not isinstance(config["thresholds_ms"], dict):
        raise ValueError("thresholds_ms must be an object")
    for key, value in config["thresholds_ms"].items():
        if key not in {"startup_p50", "startup_p95", "startup_max"} or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            raise ValueError("thresholds_ms supports finite, nonnegative startup_p50/startup_p95/startup_max")
    config["compiled"] = compiled
    config["compiled_device"] = re.compile(config["device_regex"]) if config["device_regex"] else None
    if config["compiled_device"] and "device" not in config["compiled_device"].groupindex:
        raise ValueError("device_regex must contain (?P<device>...)")
    return config


def input_spec(value: str) -> tuple[str | None, Path]:
    # A real path containing '=' remains a path; otherwise ALIAS=path pins identity.
    if Path(value).is_file():
        return None, Path(value).resolve()
    alias, separator, name = value.partition("=")
    if not separator or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", alias):
        raise ValueError(f"Input does not exist, or invalid ALIAS=path: {value}")
    path = Path(name).resolve()
    if not path.is_file():
        raise ValueError(f"Input does not exist: {path}")
    return alias, path


class Analyzer:
    def __init__(self, config: dict):
        self.config = config
        self.devices: dict[str, dict] = {}
        self.sessions: list[dict] = []
        self.warnings: list[dict] = []
        self.matched_events = 0

    def state(self, device: str) -> dict:
        return self.devices.setdefault(device, {"epoch": 0, "active": None, "last_tick": None, "last_request": None})

    def new_session(self, device: str, groups: dict, reference: dict, started: bool) -> dict:
        state = self.state(device)
        session = {"device": device, "epoch": state["epoch"], "sequence": len(self.sessions) + 1,
                   "request": groups.get("request"), "session": groups.get("session"), "round": groups.get("round"),
                   "events": {}, "elapsed_ms": {}, "device_ticks_ms": {}, "result": None,
                   "issues": [], "warnings": [], "source_start": reference,
                   "started": started, "ended": False}
        self.sessions.append(session)
        state["active"] = session
        return session

    def close_epoch(self, device: str, reason: str, reference: dict) -> None:
        state = self.state(device)
        for session in self.sessions:
            if session["device"] == device and session["epoch"] == state["epoch"] and not session["ended"]:
                session["issues"].append(reason)
                session["boundary"] = reference
        state["active"] = None
        state["last_tick"] = None
        state["last_request"] = None
        state["epoch"] += 1

    @staticmethod
    def matching_identity(session: dict, groups: dict) -> bool:
        return all(session.get(key) in (None, value) for key, value in groups.items()
                   if key in {"request", "session", "round"} and value is not None)

    def process(self, device: str, event: str, groups: dict, reference: dict) -> None:
        state = self.state(device)
        self.matched_events += 1
        if event == "boot":
            # Every observed boot is a new generation. Initial generation 0 may be a mid-run capture.
            self.close_epoch(device, "reboot_before_release", reference)
            return
        if groups.get("tick") is not None:
            tick = float(groups["tick"])
            if not math.isfinite(tick) or tick < 0:
                self.warnings.append({**reference, "device": device, "issue": "invalid_device_monotonic"})
                return
            if state["last_tick"] is not None and tick < state["last_tick"]:
                self.close_epoch(device, "device_monotonic_regressed_or_wrapped", reference)
            state["last_tick"] = tick
        session = state["active"]
        if event == "start":
            inferred_epoch = False
            request = groups.get("request")
            # In Lite, request increases within a boot. Missing boot logs must not
            # silently pool a later counter restart with the earlier run.
            if request and request.isdecimal() and not groups.get("session") and not groups.get("round"):
                number = int(request)
                if state["last_request"] is not None and number <= state["last_request"] and session is None:
                    self.close_epoch(device, "request_counter_reused_without_boot_marker", reference)
                    inferred_epoch = True
                state["last_request"] = number
            if session and not session["ended"]:
                session["issues"].append("new_start_before_previous_release")
            session = self.new_session(device, groups, reference, started=True)
            if inferred_epoch:
                session["issues"].append("inferred_epoch_from_request_counter")
        elif any(groups.get(k) is not None for k in ("request", "session", "round")):
            # Exact identity is preferred; multiple candidates are never silently merged.
            candidates = [s for s in self.sessions if s["device"] == device and s["epoch"] == state["epoch"]
                          and not s["ended"] and self.matching_identity(s, groups)]
            if len(candidates) == 1:
                session = candidates[0]
            elif len(candidates) > 1:
                for candidate in candidates:
                    candidate["issues"].append("ambiguous_reused_identity")
                self.warnings.append({**reference, "device": device, "issue": "ambiguous_reused_identity", "event": event})
                return
            else:
                session = None
        if session is None:
            if event in {"fault", "warning"}:
                self.warnings.append({**reference, "device": device, "issue": event})
                return
            session = self.new_session(device, groups, reference, started=False)
            session["issues"].append("event_without_start")
        for key in ("request", "session", "round"):
            if groups.get(key) is not None and session.get(key) is None:
                session[key] = groups[key]
        if event == "warning":
            session["warnings"].append(reference)
            return
        if event == "fault":
            session["issues"].append("reported_fault")
            session.setdefault("faults", []).append({**reference, "result": groups.get("result")})
            return
        if event in session["events"]:
            session["issues"].append("duplicate_event:" + event)
            return
        session["events"][event] = reference
        if groups.get("ms") is not None:
            value = float(groups["ms"])
            if value < 0 or not math.isfinite(value):
                session["issues"].append("invalid_device_elapsed:" + event)
            else:
                session["elapsed_ms"][event] = value
        if groups.get("tick") is not None:
            session["device_ticks_ms"][event] = float(groups["tick"])
        if event == "end":
            session["ended"] = True
            session["result"] = int(groups["result"])
            if state["active"] is session:
                state["active"] = None

    def read(self, alias: str | None, path: Path) -> None:
        # Each input is a self-contained timeline. Identical aliases across different files
        # form separate epochs; no guessing file order or joining partial logs.
        touched = set()
        with path.open("r", encoding="utf-8-sig", errors="replace") as stream:
            for line_no, line in enumerate(stream, 1):
                match = self.config["compiled_device"].search(line) if self.config["compiled_device"] else None
                embedded = match.group("device") if match else None
                device = alias or embedded or path.stem
                if device not in touched:
                    if device in self.devices:
                        self.close_epoch(device, "input_file_boundary", {"file": str(path), "line": line_no})
                    touched.add(device)
                ref = {"file": str(path), "line": line_no}
                if alias and embedded and alias != embedded:
                    self.warnings.append({**ref, "device": device, "issue": "embedded_device_alias_mismatch"})
                if "\ufffd" in line:
                    self.warnings.append({**ref, "device": device, "issue": "utf8_decode_replacement"})
                for event, regex in self.config["compiled"]:
                    event_match = regex.search(line)
                    if event_match:
                        self.process(device, event, event_match.groupdict(), ref)
                        break

    def finish(self) -> dict:
        required = self.config["required_events"]
        order = self.config["phase_order"]
        startup_event = self.config["startup_event"]
        for session in self.sessions:
            elapsed = session["elapsed_ms"]
            ticks = session["device_ticks_ms"]
            if "start" in ticks:
                for event, tick in ticks.items():
                    if event not in elapsed:
                        elapsed[event] = tick - ticks["start"]
            if session["started"] and "start" not in elapsed:
                # Start occurrence alone does not create a device clock measurement.
                session["issues"].append("missing_device_start_time")
            missing = [event for event in required if event not in session["events"]]
            session["missing_events"] = missing
            for event in required:
                if event in order and event in session["events"] and event not in elapsed:
                    session["issues"].append("missing_device_elapsed:" + event)
            for before, after in zip(order, order[1:]):
                if before in elapsed and after in elapsed and elapsed[after] < elapsed[before]:
                    session["issues"].append(f"elapsed_regression:{before}->{after}")
            measured = [(name, elapsed[name]) for name in order if name in elapsed]
            if any(b[1] < a[1] for a, b in zip(measured, measured[1:])):
                session["issues"].append("elapsed_order_invalid")
            session["segments_ms"] = {f"{a}_to_{b}": round(elapsed[b] - elapsed[a], 3)
                                       if a in elapsed and b in elapsed else None
                                       for a, b in zip(order, order[1:])}
            # Show the measured outer interval even when an intermediate stage is not instrumented.
            session["observed_intervals_ms"] = {f"{a[0]}_to_{b[0]}": round(b[1] - a[1], 3)
                                                for a, b in zip(measured, measured[1:])}
            session["startup_ms"] = round(elapsed[startup_event] - elapsed["start"], 3) if startup_event in elapsed and "start" in elapsed else None
            session["issues"] = sorted(set(session["issues"]))
            if session["result"] not in (0, None) or "reported_fault" in session["issues"] or any(i.startswith("elapsed_") for i in session["issues"]):
                session["status"] = "FAIL"
            elif missing or session["issues"] or session["result"] is None or session["startup_ms"] is None:
                session["status"] = "UNKNOWN"
            else:
                session["status"] = "OBSERVED_COMPLETE"
        summaries = []
        for device in sorted({s["device"] for s in self.sessions}):
            for epoch in sorted({s["epoch"] for s in self.sessions if s["device"] == device}):
                selected = [s for s in self.sessions if s["device"] == device and s["epoch"] == epoch]
                values = sorted(s["startup_ms"] for s in selected if s["status"] == "OBSERVED_COMPLETE")
                metrics = {"startup_p50": nearest_rank(values, .50), "startup_p95": nearest_rank(values, .95),
                           "startup_max": max(values) if values else None}
                checks = {key: {"actual_ms": metrics[key], "limit_ms": limit,
                                "met": metrics[key] <= limit if metrics[key] is not None else None}
                          for key, limit in self.config["thresholds_ms"].items()}
                summaries.append({"device": device, "epoch": epoch, "sessions": len(selected),
                                  "complete": len(values), "fail": sum(s["status"] == "FAIL" for s in selected),
                                  "unknown": sum(s["status"] == "UNKNOWN" for s in selected),
                                  "statistics_ms": metrics, "threshold_checks": checks})
        counts = {d: sum(s["device"] == d for s in self.sessions) for d in {s["device"] for s in self.sessions}}
        enough = bool(counts) and all(n >= self.config["minimum_sessions_per_device"] for n in counts.values())
        failed = any(s["status"] == "FAIL" for s in self.sessions) or any(c["met"] is False for g in summaries for c in g["threshold_checks"].values())
        unknown = not self.sessions or not enough or bool(self.warnings) or any(s["status"] == "UNKNOWN" for s in self.sessions)
        verdict = "FAIL" if failed else "UNKNOWN" if unknown else "PASS_TIMING_ONLY" if self.config["thresholds_ms"] else "OBSERVED"
        return {"schema_version": 1, "verdict": verdict, "scope": "configured log completeness and device elapsed timing only; not acoustic quality, SDK memory safety, or product certification",
                "startup_event": startup_event, "time_basis": "device elapsed ms or device tick differences; host UART receive times are not used",
                "quantile_method": "nearest rank: sorted[ceil(q*n)-1]; complete sessions only, grouped by device and epoch",
                "minimum_sessions_per_device": self.config["minimum_sessions_per_device"], "sample_count_met": enough,
                "matched_events": self.matched_events, "warnings": self.warnings, "by_device_epoch": summaries,
                "sessions": self.sessions}


def nearest_rank(values: list[float], quantile: float) -> float | None:
    return values[max(0, math.ceil(quantile * len(values)) - 1)] if values else None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", action="append", default=[], metavar="ALIAS=FILE", help="Repeat for ports/files. Without alias, use capture device=... or file stem")
    parser.add_argument("--config", type=Path, help="Optional schema_version=1 JSON; lists replace defaults")
    parser.add_argument("--output", type=Path, help="New report directory for sessions.json and sessions.csv")
    parser.add_argument("--print-default-config", action="store_true")
    args = parser.parse_args()
    if args.print_default_config:
        print(json.dumps(DEFAULT_CONFIG, ensure_ascii=False, indent=2))
        return 0
    if not args.input or args.output is None:
        parser.error("analysis requires --input and --output")
    try:
        config = load_config(args.config)
        specs = [input_spec(value) for value in args.input]
        if len({str(path).casefold() for _, path in specs}) != len(specs):
            raise ValueError("Do not analyze the same input file twice")
        out = args.output.resolve()
        out.mkdir(parents=True, exist_ok=True)
        if (out / "sessions.json").exists() or (out / "sessions.csv").exists():
            raise ValueError("Report already exists; choose a new --output directory")
        analyzer = Analyzer(config)
        for alias, path in specs:
            analyzer.read(alias, path)
        report = analyzer.finish()
        report["sources"] = [{"alias": alias, "file": str(path), "sha256": file_hash(path)} for alias, path in specs]
        report["config"] = {key: value for key, value in config.items() if not key.startswith("compiled")}
        (out / "sessions.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        base = ["device", "epoch", "sequence", "request", "session", "round", "status", "result", "startup_ms", "missing_events", "issues", "observed_intervals_ms"]
        segments = [f"{a}_to_{b}" for a, b in zip(config["phase_order"], config["phase_order"][1:])]
        with (out / "sessions.csv").open("x", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=base + segments)
            writer.writeheader()
            for session in report["sessions"]:
                row = {key: session[key] for key in base}
                row["missing_events"] = ";".join(row["missing_events"])
                row["issues"] = ";".join(row["issues"])
                row["observed_intervals_ms"] = json.dumps(row["observed_intervals_ms"], ensure_ascii=False)
                row.update(session["segments_ms"])
                writer.writerow(row)
        print(json.dumps({"verdict": report["verdict"], "sessions": len(report["sessions"]),
                          "by_device_epoch": report["by_device_epoch"], "output": str(out)}, ensure_ascii=False, indent=2))
        return 1 if report["verdict"] == "FAIL" else 2 if report["verdict"] == "UNKNOWN" else 0
    except (OSError, ValueError, KeyError, TypeError, re.error) as exc:
        print(f"Analysis error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
