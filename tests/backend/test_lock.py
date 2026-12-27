"""WI-0084: `_locked` locks where `fcntl` is missing, as on every Windows install.

On Windows the child uses the real `msvcrt`. Elsewhere Windows is stood in for:
`fcntl` is hidden, and an `msvcrt` with `locking`'s non-blocking semantics,
built on POSIX record locks, is installed.
"""

from __future__ import annotations

import subprocess
import sys
import textwrap

from .conftest import run, write_settings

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


def lock_attempts(monkeypatch, thread):
    """An event set when `thread` is about to wait for a lock file."""
    import threading

    from szsdlc import backend

    trying, real = threading.Event(), backend._lock_file

    def lock_file(handle):
        if threading.current_thread() is thread:
            trying.set()
        return real(handle)

    monkeypatch.setattr(backend, "_lock_file", lock_file)
    return trying


def test_a_thread_that_holds_the_lock_takes_it_again(tmp_path, isolated_settings, monkeypatch):
    """A mutation syncs inside itself (WI-0085). The inner exit must not let go."""
    import threading

    from szsdlc.backend import _locked

    entered = threading.Event()

    def other():
        with _locked(tmp_path):
            entered.set()

    waiting = threading.Thread(target=other, daemon=True)
    with _locked(tmp_path):
        with _locked(tmp_path):
            pass
        trying = lock_attempts(monkeypatch, waiting)
        waiting.start()
        assert trying.wait(10), "the other thread never tried for the lock"
        assert not entered.wait(0.3), "another thread got in while the lock was held"
    assert entered.wait(10)
    waiting.join(10)


def test_the_store_lock_is_the_one_a_sync_takes(configured, workdir, monkeypatch):
    """From the asset root and from inside the store alike, before and after it exists."""
    from szsdlc import backend

    taken = []
    real = backend._locked
    monkeypatch.setattr(backend, "_locked", lambda path: (taken.append(path), real(path))[1])
    with backend.store_lock(workdir):  # nothing cloned yet
        pass
    assert taken == [configured.project_sdlc_store_dir]
    run("init")
    for start in (workdir, configured.project_sdlc_root):
        for take in (lambda at: backend.store_lock(at),
                     lambda at: backend.sync_at(at, "a hook")):
            taken.clear()
            take(start)
            assert taken == [configured.project_sdlc_store_dir]


def test_settings_that_name_no_backend_lock_nothing_and_still_refuse(user, workdir):
    import pytest

    from szsdlc import backend, ops

    write_settings(user, {"SZSDLC_BACKEND": "nonsense"})
    with backend.store_lock(workdir):
        pass
    with pytest.raises(ops.ConfigError):
        ops.call("capture", {"text": "x"}, str(workdir))
