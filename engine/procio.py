"""Run a child and keep its output, and its descendants, inside a bound.

subprocess.run(capture_output=True) reads until the pipe closes, then a
timeout kills only the process it started. A shell that still has a writer
in the background keeps the pipe open and keeps the bytes coming. Callers
pass a byte cap. This reads at most that many bytes plus one, so it can see
that the child had more, and then signals the whole process group.
"""

from __future__ import annotations

import ctypes
import os
import select
import signal
import subprocess
import time
from typing import Mapping, Optional, Sequence

# Orphaned descendants are reparented here instead of to PID 1, so capture
# can wait for the zombies it just killed. A container's PID 1 often does not.
_PR_SET_CHILD_SUBREAPER = 36


def capture(
    argv: Sequence[str],
    *,
    max_bytes: int,
    timeout: float,
    text: bool = False,
    errors: str = "strict",
    env: Optional[Mapping[str, str]] = None,
    pass_fds: Sequence[int] = (),
    check: bool = False,
) -> subprocess.CompletedProcess:
    """Stdout and stderr each stop at max_bytes. timeout kills the group."""
    limit = max(0, int(max_bytes))
    # One extra byte shows the stream did not end inside the cap.
    stop_at = limit + 1
    proc = subprocess.Popen(
        list(argv),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
        start_new_session=True,
        env=None if env is None else dict(env),
        pass_fds=tuple(pass_fds),
    )
    try:
        proc._yagi_sid = os.getsid(proc.pid)  # type: ignore[attr-defined]
    except OSError:
        proc._yagi_sid = None  # type: ignore[attr-defined]
    stdout = bytearray()
    stderr = bytearray()
    deadline = time.monotonic() + max(0.0, float(timeout))
    timed_out = False
    for pipe in (proc.stdout, proc.stderr):
        if pipe is None:
            continue
        try:
            os.set_blocking(pipe.fileno(), False)
        except OSError:
            pass
    try:
        pipes = [proc.stdout, proc.stderr]
        while pipes:
            if time.monotonic() >= deadline:
                timed_out = True
                break
            if len(stdout) >= stop_at or len(stderr) >= stop_at:
                break
            wait = min(0.05, max(0.0, deadline - time.monotonic()))
            readable, _, _ = select.select(pipes, [], [], wait)
            if not readable:
                if proc.poll() is not None:
                    # The child is gone. A descendant may still hold the write
                    # end, so this drain stops at the same deadline.
                    late = _drain(proc.stdout, stdout, stop_at, deadline)
                    late = _drain(proc.stderr, stderr, stop_at, deadline) or late
                    if late:
                        timed_out = True
                    break
                continue
            for pipe in readable:
                buf = stdout if pipe is proc.stdout else stderr
                if len(buf) >= stop_at:
                    if pipe in pipes:
                        pipes.remove(pipe)
                    continue
                try:
                    chunk = os.read(pipe.fileno(), 65536)
                except BlockingIOError:
                    continue
                except OSError:
                    chunk = b""
                if not chunk:
                    if pipe in pipes:
                        pipes.remove(pipe)
                    continue
                room = stop_at - len(buf)
                if room > 0:
                    buf.extend(chunk[:room])
                if len(buf) >= stop_at and pipe in pipes:
                    pipes.remove(pipe)
        overflow = len(stdout) > limit or len(stderr) > limit
        # A child that already exited keeps its status. Kill only sweeps
        # descendants, or a child that is still producing bytes.
        # The wait is capped by the same deadline as the drain.
        if not timed_out and not overflow and proc.poll() is None:
            remaining = deadline - time.monotonic()
            if remaining > 0:
                try:
                    proc.wait(timeout=min(0.2, remaining))
                except subprocess.TimeoutExpired:
                    pass
    finally:
        # Close our pipe ends even when stopping the group fails, so a bad
        # process name cannot leave the read side open or skip the reap.
        _set_subreaper(True)
        killed = []
        try:
            killed = _kill_group(proc)
        finally:
            for pipe in (proc.stdout, proc.stderr):
                if pipe is not None:
                    try:
                        pipe.close()
                    except OSError:
                        pass
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                killed.extend(_kill_group(proc))
                try:
                    proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    pass
            # The direct child is reaped above. Its descendants are zombies
            # parented to us now, and kill(pid, 0) is still true until we wait.
            _reap(killed)
            _set_subreaper(False)

    out = bytes(stdout[:limit])
    err = bytes(stderr[:limit])
    if text:
        out = out.decode("utf-8", errors)
        err = err.decode("utf-8", errors)
    if timed_out:
        raise subprocess.TimeoutExpired(list(argv), timeout, output=out, stderr=err)
    result = subprocess.CompletedProcess(list(argv), proc.returncode if proc.returncode is not None else -1, out, err)
    if check and result.returncode:
        raise subprocess.CalledProcessError(result.returncode, list(argv), out, err)
    return result


def _drain(pipe, buf: bytearray, stop_at: int, deadline: float) -> bool:
    """Read until EOF, the cap, or the deadline.

    True means the deadline stopped the read. The caller closes the pipe.
    A blocking read is not enough: after the direct child exits, a
    descendant can still hold the write end, and EOF never arrives.
    """
    if pipe is None or len(buf) >= stop_at:
        return False
    try:
        fd = pipe.fileno()
    except OSError:
        return False
    try:
        os.set_blocking(fd, False)
    except OSError:
        pass
    while len(buf) < stop_at:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return True
        try:
            readable, _, _ = select.select([fd], [], [], remaining)
        except InterruptedError:
            continue
        except OSError:
            return False
        if not readable:
            if time.monotonic() >= deadline:
                return True
            continue
        try:
            chunk = os.read(fd, 65536)
        except BlockingIOError:
            continue
        except InterruptedError:
            continue
        except OSError:
            return False
        if not chunk:
            return False
        room = stop_at - len(buf)
        if room > 0:
            buf.extend(chunk[:room])
    return False


def _killpg_if_not_ours(pgid: int) -> None:
    """Signal one process group, and never the caller's group.

    Signaling our own group is SIGKILL for the test runner and the CI job.
    """
    if pgid <= 1 or pgid == os.getpgrp():
        return
    try:
        os.killpg(pgid, signal.SIGKILL)
    except OSError:
        pass


def _set_subreaper(enable: bool) -> None:
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        libc.prctl(_PR_SET_CHILD_SUBREAPER, int(enable), 0, 0, 0)
    except (OSError, AttributeError):
        return


def _reap(pids) -> None:
    """Collect zombies we killed.

    SIGKILL is not instant, and the kernel reparents the child to us only
    after its parent is gone. One non-blocking wait can run before either
    of those, and the zombie then stays visible to kill(pid, 0).
    """
    pending = []
    for pid in pids:
        if pid and pid > 1 and pid != os.getpid():
            pending.append(pid)
    deadline = time.monotonic() + 0.5
    while pending:
        still = []
        for pid in pending:
            try:
                got, _status = os.waitpid(pid, os.WNOHANG)
            except OSError:
                got = -1
            if got > 0:
                continue
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                continue
            except OSError:
                still.append(pid)
                continue
            still.append(pid)
        pending = still
        if not pending or time.monotonic() >= deadline:
            break
        time.sleep(0.01)


def _kill_group(proc: subprocess.Popen) -> list:
    """Stop this child and every process it started.

    Descendants are stopped by pid first, so a background job that left
    its leader's group still dies. Other groups in the child's session
    go through _killpg_if_not_ours. A child that stayed in our session
    is stopped by pid only.
    """
    killed = []
    pid = proc.pid
    if not pid or pid <= 1 or pid == os.getpid():
        return killed
    my_sid = os.getsid(0)
    sid = getattr(proc, "_yagi_sid", None)
    if not sid:
        try:
            sid = os.getsid(pid)
        except OSError:
            sid = None
    for child in _descendants(pid):
        if child <= 1 or child == os.getpid() or child == pid:
            continue
        try:
            os.kill(child, signal.SIGKILL)
        except OSError:
            pass
        killed.append(child)
    if sid and sid > 1 and sid != my_sid:
        for _pid, _ppid, pgrp, session in _proc_ids():
            if session == sid:
                _killpg_if_not_ours(pgrp)
        for other, _ppid, pgrp, session in _proc_ids():
            if session != sid or other <= 1 or other == os.getpid() or other == pid:
                continue
            if pgrp == os.getpgrp():
                continue
            try:
                os.kill(other, signal.SIGKILL)
            except OSError:
                pass
            killed.append(other)
    _kill_pid(proc)
    return killed


def _kill_pid(proc: subprocess.Popen) -> None:
    try:
        proc.kill()
    except OSError:
        pass


def _descendants(pid: int) -> list:
    found = []
    for child in _children(pid):
        found.append(child)
        found.extend(_descendants(child))
    return found


def _children(pid: int) -> list:
    found = []
    for entry in _proc_ids():
        if entry[1] == pid:
            found.append(entry[0])
    return found


def _read_proc_file(path: str) -> bytes:
    """Read one /proc file. Its size is reported as 0, so this does not use buffered IO."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
    except OSError:
        return b""
    try:
        chunks = []
        while True:
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                return b""
            if not chunk:
                break
            chunks.append(chunk)
            if len(chunks) > 8:
                break
        return b"".join(chunks)
    finally:
        os.close(fd)


def _proc_ids():
    """pid, ppid, pgrp, session for each live process."""
    rows = []
    try:
        entries = list(os.scandir("/proc"))
    except OSError:
        return rows
    for entry in entries:
        if not entry.name.isdigit():
            continue
        stat = _read_proc_file(f"/proc/{entry.name}/stat")
        if not stat:
            continue
        # comm can contain spaces and ")". The numeric fields start after
        # the last ")". They are ASCII; the name itself is not decoded.
        end = stat.rfind(b")")
        if end < 0 or end + 2 >= len(stat):
            continue
        fields = stat[end + 2:].split()
        # state, ppid, pgrp, session
        if len(fields) < 4:
            continue
        try:
            ppid = int(fields[1])
            pgrp = int(fields[2])
            session = int(fields[3])
        except ValueError:
            continue
        rows.append((int(entry.name), ppid, pgrp, session))
    return rows
