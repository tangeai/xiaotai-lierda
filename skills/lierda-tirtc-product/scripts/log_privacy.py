"""Best-effort filtering for local diagnostic output. Review before sharing."""
from __future__ import annotations

import re


MASK = "<redacted>"
FIELDS = (r"access[_-]?token|refresh[_-]?token|mqtt[_-]?token|temporary[_-]?token|token|"
          r"password|passwd|pwd|secret|key|api[_-]?key|app[_-]?key|device[_-]?key|"
          r"device[_-]?secret|client[_-]?secret|app[_-]?secret|private[_-]?key|"
          r"binding[_-]?code|bind[_-]?code|user(?:[_-]?name)?|account|device[_-]?id|"
          r"openid|unionid|imei|imsi|iccid|cgsn|cimi|ccid|qccid|msisdn|phone|"
          r"serial[_-]?number|chip[_-]?(?:uid|id)|usb[_-]?serial|session[_-]?token|"
          r"id[_-]?token|access[_-]?key[_-]?id|secret[_-]?access[_-]?key")
PAIR = re.compile(
    rf"""(?ix)(["']?\b(?:{FIELDS})["']?\s*[:=]\s*)"""
    r'''("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[^\s,;}]+)'''
)
HEADER = re.compile(r"""(?i)(\b(?:authorization|proxy-authorization|cookie|set-cookie)["']?\s*[:=]\s*)[^\r\n]+""")
FLAG = re.compile(rf"(?i)--(?:{FIELDS}|authorization|cookie)")
FLAG_VALUE = re.compile(rf'''(?i)(--(?:{FIELDS})\s+)("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\S+)''')
PEM_BEGIN = re.compile(r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----")
PEM_END = re.compile(r"-----END (?:[A-Z0-9 ]+ )?PRIVATE KEY-----")
URL = re.compile(r"""(?i)\b(?:https?|wss?|mqtts?|rtsp|ssh|git)://[^\s<>"'{}]+""")
SCP_REMOTE = re.compile(r"""[\w.-]+@[\w.-]+:[^\s<>"']+""")
EMAIL = re.compile(r"[\w.+%-]+@[\w.-]+\.[a-zA-Z]{2,}")


# An escaped structured field may have nested quotes, spaces or arrays. Hiding
# that record avoids exposing an unparsed continuation of a sensitive value.
ESCAPED_FIELD = re.compile(
    rf"""(?i)\\+["'](?:{FIELDS}|authorization|cookie)\\+["']\s*[:=]"""
)
PRIVATE_IPV4 = re.compile(r"(?<![\w.])(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01])|169\.254)"
                          r"(?:\.\d{1,3}){2}(?![\w.])")
LOCAL_IPV6 = re.compile(r"(?i)(?<![a-z0-9:])(?:f[cd][a-f0-9]{2}|fe[89ab][a-f0-9]):"
                        r"[a-f0-9:]+(?:%[a-z0-9._-]+)?(?![a-z0-9:])")
# Unquoted Windows paths can contain spaces. Stop before the next log field.
PATH_END = r"""(?=\s+\w+[:=]|[\r\n"'<>|,;]|$)"""
UNC_PATH = re.compile(r"""(?<![\\/\w])(?:\\\\|//)[\w.-]+[\\/][^\r\n"'<>|,;]+?""" + PATH_END)
USER_PATH = re.compile(r"""(?i)([a-z]:[\\/]users[\\/]|/(?:home|users)/)[^/\\\r\n"'<>|,;]+?"""
                       + r"""(?=[\\/]|\s+\w+[:=]|[\r\n"'<>|,;]|$)""")
KEY_PREFIX = re.compile(r"\b(?:gh[pousr]_|github_pat_|glpat-|sk-(?:proj-)?|xox[baprs]-)"
                        r"[A-Za-z0-9_-]{8,}|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")
ID_COMMAND = re.compile(r"(?i)^\s*AT\+(?:CGSN|GSN|CIMI|CCID|QCCID)(?:[=?]\d*)?\s*$")
METRIC_PREFIX = re.compile(r"""(?ix)\b(?:timestamp|time|ts|ticks?|packets|frames|samples|bytes)
                           (?:[_-](?:ns|us|ms|total))?["']?\s*[:=]\s*["']?$""")
LONG_NUMBER = re.compile(r"(?<!\d)\d{18,22}(?!\d)")


def redact_line(text: str) -> str:
    if ESCAPED_FIELD.search(text):
        return MASK
    text = HEADER.sub(r"\1" + MASK, text)
    text = re.sub(r"""(?i)\b(?:Basic|Bearer)\s+[a-z0-9+/_.=~-]+""", MASK, text)
    text = URL.sub("<url>", text)
    text = SCP_REMOTE.sub("<remote>", text)
    text = EMAIL.sub("<email>", text)
    text = USER_PATH.sub(r"\1<user>", text)
    text = UNC_PATH.sub("<network-path>", text)
    text = PRIVATE_IPV4.sub("<local-ip>", text)
    text = LOCAL_IPV6.sub("<local-ip>", text)
    text = PAIR.sub(lambda m: m[1] + MASK, text)
    text = FLAG_VALUE.sub(lambda m: m[1] + MASK, text)
    text = re.sub(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b", MASK, text)
    text = KEY_PREFIX.sub(MASK, text)
    text = re.sub(r"\b(?:TIR[A-Z0-9]{9,}|sn_[A-Za-z0-9_-]{8,})\b", "<device-id>", text)
    def mask_long_number(match: re.Match[str]) -> str:
        prefix = text[max(0, match.start() - 40):match.start()]
        return match[0] if METRIC_PREFIX.search(prefix) else "<long-id>"

    return LONG_NUMBER.sub(mask_long_number, text)


class LogRedactor:
    """Keep key-block and modem-identity state for one input stream."""

    def __init__(self):
        self.in_private_key = False
        self.awaiting_modem_id = False

    def line(self, text: str) -> str:
        if self.in_private_key or PEM_BEGIN.search(text):
            self.in_private_key = not bool(PEM_END.search(text))
            return MASK
        if ID_COMMAND.fullmatch(text):
            self.awaiting_modem_id = True
        elif self.awaiting_modem_id and text.strip():
            self.awaiting_modem_id = False
            if re.fullmatch(r'\s*"?\d{14,22}"?\s*', text):
                return MASK
        return redact_line(text)


def redact(text: str) -> str:
    redactor = LogRedactor()
    return "\n".join(redactor.line(line) for line in text.split("\n"))


def port_overview(row: dict) -> dict:
    """Keep only the generic port name and vendor/product IDs for terminal output."""
    name = row["port"]
    if not re.fullmatch(r"(?i)COM\d+|/dev/tty(?:S|USB|ACM)\d+", name):
        name = "<local port>"
    # Both public CLIs retain their original vendor/product field names.
    return {"port": name, **{k: row[k] for k in ("vid", "pid", "usb_vid", "usb_pid") if k in row}}


def display_argv(argv: list[str]) -> list[str]:
    """Preserve flags for plan review, keeping credential values out of its file."""
    output = []
    hide_next = False
    for arg in argv:
        output.append(MASK if hide_next else redact(arg))
        hide_next = not hide_next and FLAG.fullmatch(arg) is not None
    return output
