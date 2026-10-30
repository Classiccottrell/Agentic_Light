"""Private bounded append for diagnostic logs (POSIX, Python 3.9+).

An 8 MiB cumulative limit bounds retained diagnostics; a 256 KiB write limit
accommodates the wrapper's <=64 KiB chunks without accepting unbounded writes.
Full logs require deliberate manual archival; this module never rotates or
truncates. Open the log before launching a provider. All appenders must use this
helper for the cooperative size lock to apply. Descriptor/path checks reduce
alias and replacement races; they do not isolate an unrestricted same-user
attacker between the final check and a filesystem syscall.
"""
import os
import stat
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAX_LOG_BYTES = 8 * 1024 * 1024
MAX_LOG_WRITE_BYTES = 256 * 1024


class LogSafetyError(ValueError):
    """The log cannot safely accept the requested append."""


def _identity(info):
    return info.st_dev, info.st_ino


class _SafeAppend:
    """Unbuffered writer; raw descriptors are deliberately not exposed."""

    def __init__(self, path, mode):
        self._fd = None
        self._parent_fd = None
        self._lock = threading.RLock()
        self._binary = mode == "ab"
        if mode not in ("a", "ab"):
            raise ValueError("safe log supports only 'a' and 'ab'")
        if (os.name != "posix" or not hasattr(os, "O_NOFOLLOW")
                or not hasattr(os, "O_NONBLOCK") or not hasattr(os, "O_DIRECTORY")):
            raise LogSafetyError("safe log append requires POSIX nofollow descriptor checks")
        # Import remains safe on unsupported hosts; those hosts refuse above.
        import fcntl
        self._flock = fcntl.flock
        self._lock_ex = fcntl.LOCK_EX | fcntl.LOCK_NB
        self._lock_un = fcntl.LOCK_UN
        requested = Path(path)
        if ".." in requested.parts:
            raise LogSafetyError("ambiguous log parent traversal refused")
        self._requested = Path(os.path.abspath(requested))
        self._name = self._requested.name
        if self._name in ("", ".", ".."):
            raise LogSafetyError("unsafe log filename refused")
        try:
            self._parent = self._checked_parent_path()
            flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK
            self._parent_fd = os.open(self._parent, flags | getattr(os, "O_CLOEXEC", 0))
            os.set_inheritable(self._parent_fd, False)
            self._parent_identity = _identity(os.fstat(self._parent_fd))
            self._check_parent()
            flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
            self._fd = os.open(self._name, flags | getattr(os, "O_CLOEXEC", 0),
                               0o600, dir_fd=self._parent_fd)
            os.set_inheritable(self._fd, False)
            self._file_identity = _identity(os.fstat(self._fd))
            self._flock(self._fd, self._lock_ex)
            try:
                # Require capacity before any provider or mode change. Never
                # chmod an alias, special file, foreign owner or oversized log.
                self._check(1, private=False)
                os.fchmod(self._fd, 0o600)
                self._check(1)
            finally:
                self._flock(self._fd, self._lock_un)
        except BaseException as exc:
            self.close()
            if isinstance(exc, (OSError, RuntimeError)):
                raise LogSafetyError("unsafe or unavailable log refused") from exc
            raise

    def _checked_parent_path(self):
        # Audit the lexical chain before resolving it. Only these exact,
        # root-owned macOS aliases are accepted; workspace/user aliases refuse.
        system_aliases = {Path("/tmp"): Path("/private/tmp"),
                          Path("/var"): Path("/private/var")} if sys.platform == "darwin" else {}
        current = Path(self._requested.anchor)
        for part in self._requested.parent.parts[1:]:
            current = current / part
            info = current.lstat()
            if stat.S_ISLNK(info.st_mode):
                expected = system_aliases.get(current)
                if (expected is None or info.st_uid != 0
                        or current.resolve(strict=True) != expected):
                    raise LogSafetyError("log parent symlink refused")
            elif not stat.S_ISDIR(info.st_mode):
                raise LogSafetyError("non-directory log parent refused")
        return self._requested.parent.resolve(strict=True)

    def _check_parent(self):
        canonical = self._checked_parent_path()
        pinned = os.fstat(self._parent_fd)
        named = os.stat(self._parent, follow_symlinks=False)
        requested = self._requested.parent.stat()
        if (not stat.S_ISDIR(pinned.st_mode) or pinned.st_uid != os.getuid()
                or not stat.S_ISDIR(named.st_mode)
                or _identity(pinned) != self._parent_identity
                or _identity(named) != self._parent_identity
                or _identity(requested) != self._parent_identity
                or canonical != self._parent):
            raise LogSafetyError("log parent identity changed or is unsafe")

    def _check(self, pending, private=True):
        self._check_parent()
        named = os.stat(self._name, dir_fd=self._parent_fd, follow_symlinks=False)
        opened = os.fstat(self._fd)
        for info in (named, opened):
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or info.st_uid != os.getuid()
                    or _identity(info) != self._file_identity):
                raise LogSafetyError("log alias, owner or identity refused")
            if private and stat.S_IMODE(info.st_mode) != 0o600:
                raise LogSafetyError("log permissions changed; private mode required")
        if opened.st_size < 0 or opened.st_size + pending > MAX_LOG_BYTES:
            raise LogSafetyError("log cumulative byte limit exceeded; archive manually")

    @property
    def closed(self):
        return self._fd is None

    @property
    def encoding(self):
        return None if self._binary else "utf-8"

    def write(self, data):
        if self._binary:
            if not isinstance(data, (bytes, bytearray, memoryview)):
                raise TypeError("binary log write requires bytes")
            size = memoryview(data).nbytes
        else:
            if not isinstance(data, str):
                raise TypeError("text log write requires str")
            # Bound the UTF-8 allocation even before encoding multibyte text.
            if len(data) > MAX_LOG_WRITE_BYTES:
                raise LogSafetyError("log per-write byte limit exceeded")
            size = len(data.encode("utf-8"))
        if size > MAX_LOG_WRITE_BYTES:
            raise LogSafetyError("log per-write byte limit exceeded")
        payload = bytes(data) if self._binary else data.encode("utf-8")
        with self._lock:
            if self.closed:
                raise ValueError("write to closed log")
            try:
                self._flock(self._fd, self._lock_ex)
            except OSError as exc:
                raise LogSafetyError("log append lock unavailable") from exc
            try:
                remaining = memoryview(payload)
                # Empty writes still validate the destination.
                self._check(size)
                while remaining:
                    self._check(len(remaining))
                    written = os.write(self._fd, remaining)
                    if written <= 0:
                        raise LogSafetyError("log append made no progress")
                    remaining = remaining[written:]
                    self._check(0)
            except OSError as exc:
                raise LogSafetyError("log append identity or filesystem check failed") from exc
            finally:
                self._flock(self._fd, self._lock_un)
        return size if self._binary else len(data)

    def flush(self):
        # Writes are unbuffered. A flush never defers data past its checks.
        with self._lock:
            if self.closed:
                raise ValueError("flush of closed log")
            try:
                self._check(0)
            except OSError as exc:
                raise LogSafetyError("log flush identity check failed") from exc

    def close(self):
        with self._lock:
            try:
                if self._fd is not None:
                    os.close(self._fd)
            finally:
                self._fd = None
                if self._parent_fd is not None:
                    os.close(self._parent_fd)
                    self._parent_fd = None

    def __enter__(self):
        if self.closed:
            raise ValueError("entering closed log")
        return self

    def __exit__(self, *_exc):
        self.close()


def open_log(path, mode="ab"):
    """Eagerly validate/open an existing-parent log; mode 'a' uses UTF-8/LF.

    New files are 0600. Safe existing owned regular single-link files are
    tightened to 0600 after descriptor and identity validation. Symlinked file
    entries, special files, aliases, foreign owners and full logs fail closed.
    Parent/ancestor symlinks refuse, except exact root-owned macOS /tmp and /var
    aliases to /private/tmp and /private/var. Parents remain pinned by identity.
    """
    return _SafeAppend(path, mode)
