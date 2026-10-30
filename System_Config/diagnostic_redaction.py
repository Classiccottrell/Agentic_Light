"""Bounded diagnostic redaction before output reaches any persistent sink.

This is pattern-based diagnostic hygiene, not a general secret detector. Private
machine protocols must use their own bounded channel rather than this writer.
"""
import codecs
import re

MAX_RECORD_BYTES = 65536
_MARKER = re.compile(r"-----((?:BEGIN)|(?:END)) (?:[A-Z0-9 ]{1,32} )?PRIVATE KEY-----")
_TOKEN = re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9_]{16,}|github_pat_[A-Za-z0-9_]{16,}|sk-[A-Za-z0-9_-]{12,}|(?:AKIA|ASIA)[A-Z0-9]{16})\b")
_AUTH = re.compile(r"\b(Bearer|Basic)[ \t]+[^\s,;]+", re.IGNORECASE)
_KEY_NAME = r"(?:password|passwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token|client[_-]?secret|token)"
_ASSIGNMENT = re.compile(
    r"((?:\"" + _KEY_NAME + r"\"|'" + _KEY_NAME + r"'|\b" + _KEY_NAME + r")[ \t]*[:=][ \t]*)"
    r"(?:\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|\"[^\n]*$|'[^\n]*$|[^\s,;]+)", re.IGNORECASE)
_URL_CREDENTIAL = re.compile(r"\b([a-z][a-z0-9+.-]*://)[^\s/]*@", re.IGNORECASE)


def _redact_record(text):
    text = _TOKEN.sub("[REDACTED TOKEN]", text)
    text = _AUTH.sub(lambda match: match.group(1) + " [REDACTED]", text)
    text = _URL_CREDENTIAL.sub(lambda match: match.group(1) + "[REDACTED]@", text)
    return _ASSIGNMENT.sub(lambda match: match.group(1) + "[REDACTED]", text)


class RedactingWriter:
    """Emit only sanitized UTF-8 complete lines to ``write_bytes_callback``.

    Partial records remain in memory until newline/finish, capped at 64 KiB.
    Overlong records are omitted and scanned with bounded lookbehind to keep
    multiline private-key suppression correct. ``flush`` never releases an
    incomplete record. Call ``finish`` exactly when the child/stream is closed.
    Instances are intended for one ordered stream; do not share across threads.
    """
    def __init__(self, write_bytes_callback):
        self._write = write_bytes_callback
        self._pending = bytearray()
        self._discarding = False
        self._private_key = False
        self._marker_tail = ""
        self._discard_decoder = None
        self._terminal_state = "text"
        self._terminal_string = ""
        self._finished = False

    def _strip_terminal(self, text):
        """Consume terminal commands with constant state, including OSC52.

        Normalize before secret recognition so ANSI styling cannot split a
        shaped token or private-key marker. No escape payload is emitted even
        when a command spans records or never supplies its terminator.
        """
        output = []
        for character in text:
            code = ord(character)
            state = self._terminal_state
            if state in ("string", "string_escape"):
                if character == "\x9c" or (character == "\x07" and self._terminal_string == "osc"):
                    self._terminal_state = "text"
                elif state == "string_escape" and character == "\\":
                    self._terminal_state = "text"
                elif character == "\x1b":
                    self._terminal_state = "string_escape"
                else:
                    self._terminal_state = "string"
                    if character == "\n":
                        output.append(character)
                continue
            if state == "escape":
                if character == "[":
                    self._terminal_state = "csi"
                elif character in ("]", "P", "X", "^", "_"):
                    self._terminal_state = "string"
                    self._terminal_string = "osc" if character == "]" else "st"
                elif 0x20 <= code <= 0x2f:
                    pass  # ESC intermediate bytes; await the final byte.
                elif character == "\x1b":
                    pass
                else:
                    self._terminal_state = "text"
                    if character == "\n":
                        output.append(character)
                continue
            if state == "csi":
                if 0x40 <= code <= 0x7e:
                    self._terminal_state = "text"
                elif character == "\x1b":
                    self._terminal_state = "escape"
                elif character == "\n":
                    output.append(character)
                continue
            if character == "\x1b":
                self._terminal_state = "escape"
            elif character == "\x9b":
                self._terminal_state = "csi"
            elif character in ("\x90", "\x98", "\x9d", "\x9e", "\x9f"):
                self._terminal_state = "string"
                self._terminal_string = "osc" if character == "\x9d" else "st"
            elif character in ("\n", "\t") or (code >= 0x20 and not 0x7f <= code <= 0x9f):
                output.append(character)
        return "".join(output)

    def _emit(self, raw):
        text = self._strip_terminal(raw.decode("utf-8", errors="replace"))
        pieces = []
        cursor = 0
        for marker in _MARKER.finditer(text):
            if not self._private_key:
                pieces.append(_redact_record(text[cursor:marker.start()]))
            if marker.group(1) == "BEGIN":
                if not self._private_key:
                    pieces.append("[REDACTED PRIVATE KEY]")
                self._private_key = True
            else:
                self._private_key = False
            cursor = marker.end()
        if not self._private_key:
            pieces.append(_redact_record(text[cursor:]))
        rendered = "".join(pieces)
        if rendered:
            self._write((rendered.rstrip("\n") + "\n").encode("utf-8"))

    def _scan_discarded(self, raw):
        # Never concatenate a caller's arbitrarily large chunk into our buffer.
        for offset in range(0, len(raw), 4096):
            text = self._discard_decoder.decode(raw[offset:offset + 4096], final=False)
            scanned = self._marker_tail + self._strip_terminal(text)
            for marker in _MARKER.finditer(scanned):
                self._private_key = marker.group(1) == "BEGIN"
            self._marker_tail = scanned[-128:]

    def write(self, data):
        if self._finished:
            raise ValueError("diagnostic writer is finished")
        if not isinstance(data, bytes):
            raise TypeError("diagnostic writer requires bytes")
        offset = 0
        view = memoryview(data)
        while offset < len(data):
            end = data.find(b"\n", offset)
            stop = len(data) if end < 0 else end + 1
            part = view[offset:stop]
            if self._discarding:
                self._scan_discarded(part)
            elif len(self._pending) + len(part) > MAX_RECORD_BYTES:
                self._discard_decoder = codecs.getincrementaldecoder("utf-8")("replace")
                self._scan_discarded(self._pending)
                self._pending.clear()
                self._scan_discarded(part)
                self._write(b"[DIAGNOSTIC RECORD OMITTED: exceeds 65536 bytes]\n")
                self._discarding = True
            else:
                self._pending.extend(part)
            if end >= 0:
                if not self._discarding:
                    self._emit(bytes(self._pending))
                self._pending.clear()
                self._discarding = False
                self._marker_tail = ""
                self._discard_decoder = None
            offset = stop
        return len(data)

    def flush(self):
        """Keep incomplete tokens private; the callback owns sink flushing."""

    def finish(self):
        if self._finished:
            return
        self._finished = True
        if self._pending and not self._discarding:
            self._emit(bytes(self._pending))
        self._pending.clear()
        self._marker_tail = ""
        self._discard_decoder = None


def redact_text(text):
    """Return sanitized diagnostic text, ending any final record with newline."""
    output = []
    writer = RedactingWriter(output.append)
    writer.write(text.encode("utf-8", errors="replace"))
    writer.finish()
    return b"".join(output).decode("utf-8")
