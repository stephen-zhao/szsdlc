"""WI-0084: `_locked` locks where `fcntl` is missing, as on every Windows install.

On Windows the child uses the real `msvcrt`. Elsewhere Windows is stood in for:
`fcntl` is hidden, and an `msvcrt` with `locking`'s non-blocking semantics,
built on POSIX record locks, is installed.
"""

from __future__ import annotations

import subprocess
import sys
import textwrap

CHILD = textwrap.dedent('''
    import errno, os, sys, time, types
    try:
        import msvcrt  # Windows: the real thing
    except ImportError:
        import fcntl as _posix
        msvcrt = types.SimpleNamespace(LK_UNLCK=0, LK_NBLCK=2)
        def locking(fd, mode, nbytes):
            if mode == msvcrt.LK_UNLCK:
                return _posix.lockf(fd, _posix.LOCK_UN, nbytes, 0, os.SEEK_CUR)
            try:
                _posix.lockf(fd, _posix.LOCK_EX | _posix.LOCK_NB, nbytes, 0, os.SEEK_CUR)
            except BlockingIOError:
                raise OSError(errno.EACCES, "held") from None  # what msvcrt raises
        msvcrt.locking = locking
    sys.modules["fcntl"], sys.modules["msvcrt"] = None, msvcrt
    from szsdlc.backend import _locked
    print("trying", time.monotonic(), flush=True)
    with _locked(sys.argv[1]):
        print("in", time.monotonic(), flush=True)
        time.sleep(1)
        print("out", time.monotonic(), flush=True)
''')


def child(store: str) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-c", CHILD, store], stdout=subprocess.PIPE, text=True)


def test_two_processes_never_hold_the_lock_at_once_without_fcntl(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / ".claude"))
    store = str(tmp_path / "store")
    first = child(store)
    lines = [first.stdout.readline(), first.stdout.readline()]
    assert lines[1].startswith("in "), lines  # the first holds the lock
    second = child(store)  # and only now does the second try for it
    spans = []
    for proc, before in ((first, lines), (second, [])):
        out, _ = proc.communicate(timeout=30)
        assert proc.returncode == 0
        times = {key: float(at) for key, at in (line.split() for line in [*before, *out.splitlines()])}
        spans.append(times)
    assert spans[1]["trying"] < spans[0]["out"], "the second tried only after the first let go"
    assert spans[1]["in"] >= spans[0]["out"], f"both held the lock at once: {spans}"
