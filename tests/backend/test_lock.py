"""WI-0084: `_locked` locks where `fcntl` is missing, as on every Windows install.

Windows is stood in for here: `fcntl` is hidden, and an `msvcrt` with
`locking`'s non-blocking semantics, built on POSIX record locks, is installed.
A real Windows run waits for a Windows CI runner.
"""

from __future__ import annotations

import subprocess
import sys
import textwrap

CHILD = textwrap.dedent('''
    import fcntl as _posix, os, sys, time, types
    msvcrt = types.SimpleNamespace(LK_UNLCK=0, LK_NBLCK=2)
    def locking(fd, mode, nbytes):
        op = _posix.LOCK_UN if mode == msvcrt.LK_UNLCK else _posix.LOCK_EX | _posix.LOCK_NB
        _posix.lockf(fd, op, nbytes, 0, os.SEEK_CUR)
    msvcrt.locking = locking
    sys.modules["fcntl"], sys.modules["msvcrt"] = None, msvcrt
    from szsdlc.backend import _locked
    with _locked(sys.argv[1]):
        print("in", time.monotonic(), flush=True)
        time.sleep(1)
        print("out", time.monotonic(), flush=True)
''')


def test_two_processes_never_hold_the_lock_at_once_without_fcntl(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / ".claude"))
    store = str(tmp_path / "store")
    procs = [subprocess.Popen([sys.executable, "-c", CHILD, store], stdout=subprocess.PIPE, text=True)
             for _ in range(2)]
    spans = []
    for proc in procs:
        out, _ = proc.communicate(timeout=30)
        assert proc.returncode == 0
        times = dict(line.split() for line in out.splitlines())
        spans.append((float(times["in"]), float(times["out"])))
    first, second = sorted(spans)
    assert second[0] >= first[1], f"both held the lock at once: {spans}"
