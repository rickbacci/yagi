"""A captured child must not be able to signal the caller's process group."""

import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from engine.procio import _kill_group, _proc_ids, capture

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))


class TestProcessGroup(unittest.TestCase):
    def test_a_child_that_stayed_in_our_group_is_not_killpgd(self):
        child = subprocess.Popen(["sleep", "30"])
        sibling = subprocess.Popen(["sleep", "30"])
        try:
            self.assertEqual(os.getpgid(child.pid), os.getpgrp())
            with mock.patch("engine.procio.os.killpg") as killpg:
                _kill_group(child)
            killpg.assert_not_called()
            sibling.wait(timeout=0.2)
        except subprocess.TimeoutExpired:
            pass
        else:
            self.fail("a sibling in our group died with the child")
        finally:
            for proc in (child, sibling):
                try:
                    proc.kill()
                    proc.wait(timeout=2)
                except OSError:
                    pass

    def test_a_new_session_is_killed_and_our_group_is_not(self):
        sibling = subprocess.Popen(["sleep", "30"])
        try:
            with self.assertRaises(subprocess.TimeoutExpired):
                capture(
                    ["python3", "-c", "import time; time.sleep(30)"],
                    max_bytes=8,
                    timeout=0.4,
                )
            os.kill(sibling.pid, 0)
        finally:
            try:
                sibling.kill()
                sibling.wait(timeout=2)
            except OSError:
                pass

    def test_a_descendant_in_the_new_session_dies(self):
        sleep_pid = None
        script = (
            "#!/bin/sh\n"
            "set +m\n"
            "python3 -c 'import os,time; open(os.environ[\"P\"],\"w\").write(str(os.getpid())); time.sleep(30)' &\n"
            "i=0\n"
            "while [ ! -s \"$P\" ]; do i=$((i+1)); [ \"$i\" -gt 200 ] && exit 1; sleep 0.01; done\n"
            "python3 -c 'import sys,time; sys.stdout.buffer.write(b\"z\"*64); sys.stdout.buffer.flush(); time.sleep(30)'\n"
        )
        import stat
        import tempfile
        try:
            with tempfile.TemporaryDirectory() as folder:
                path = os.path.join(folder, "pid")
                exe = os.path.join(folder, "producer")
                with open(exe, "w", encoding="utf-8") as handle:
                    handle.write(script)
                os.chmod(exe, stat.S_IRWXU)
                env = dict(os.environ)
                env["P"] = path
                capture([exe], max_bytes=32, timeout=2, env=env)
                with open(path, encoding="utf-8") as handle:
                    sleep_pid = int(handle.read().strip())
                deadline = time.monotonic() + 1.0
                while time.monotonic() < deadline:
                    try:
                        os.kill(sleep_pid, 0)
                    except ProcessLookupError:
                        break
                    time.sleep(0.05)
                else:
                    os.kill(sleep_pid, signal.SIGKILL)
                    self.fail("descendant was still running")
        finally:
            if sleep_pid:
                try:
                    os.kill(sleep_pid, signal.SIGKILL)
                except OSError:
                    pass


class TestDrainDeadline(unittest.TestCase):
    # Seconds capture may run past its own deadline while it kills and reaps.
    # A read blocked on a pipe a grandchild still holds misses this by a lot.
    TOLERANCE = 1.0

    def test_drain_returns_by_deadline_when_grandchild_holds_the_pipe(self):
        timeout = 1.0
        # The shell exits at once. sleep inherits the pipes and outlives the deadline.
        hold = "#!/bin/sh\nsleep 30 &\necho $! > \"$1\"\nexit 0\n"
        harness = (
            "import sys, time, subprocess\n"
            "root, script, pid_path, timeout_s, result_path = sys.argv[1:6]\n"
            "sys.path.insert(0, root)\n"
            "from engine.procio import capture\n"
            "timeout = float(timeout_s)\n"
            "started = time.monotonic()\n"
            "try:\n"
            "    capture([script, pid_path], max_bytes=64, timeout=timeout)\n"
            "except subprocess.TimeoutExpired:\n"
            "    elapsed = time.monotonic() - started\n"
            "    with open(result_path, 'w', encoding='ascii') as handle:\n"
            "        handle.write('timeout %.6f\\n' % elapsed)\n"
            "    raise SystemExit(0)\n"
            "except Exception as exc:\n"
            "    with open(result_path, 'w', encoding='ascii') as handle:\n"
            "        handle.write('error %s: %s\\n' % (type(exc).__name__, exc))\n"
            "    raise SystemExit(1)\n"
            "else:\n"
            "    elapsed = time.monotonic() - started\n"
            "    with open(result_path, 'w', encoding='ascii') as handle:\n"
            "        handle.write('returned %.6f\\n' % elapsed)\n"
            "    raise SystemExit(1)\n"
        )
        with tempfile.TemporaryDirectory() as folder:
            script = os.path.join(folder, "hold.sh")
            harness_path = os.path.join(folder, "harness.py")
            pid_path = os.path.join(folder, "grandchild")
            result_path = os.path.join(folder, "result")
            with open(script, "w", encoding="utf-8") as handle:
                handle.write(hold)
            os.chmod(script, 0o700)
            with open(harness_path, "w", encoding="utf-8") as handle:
                handle.write(harness)
            proc = subprocess.Popen(
                [sys.executable, harness_path, PROJECT_ROOT, script, pid_path, str(timeout), result_path],
                cwd=PROJECT_ROOT,
                start_new_session=True,
            )
            try:
                proc.wait(timeout=timeout + self.TOLERANCE + 2)
            except subprocess.TimeoutExpired:
                self.fail(
                    "drain blocked past the deadline "
                    f"(limit is the {timeout:.1f}s timeout plus {self.TOLERANCE:.1f}s)"
                )
            finally:
                if proc.poll() is None:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except OSError:
                        pass
                    try:
                        proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        pass
                self._stop_pid(pid_path)
            with open(result_path, encoding="ascii") as handle:
                kind, detail = handle.read().split(None, 1)
            self.assertEqual(proc.returncode, 0, f"{kind} {detail.strip()}")
            elapsed = float(detail)
            self.assertEqual(kind, "timeout")
            self.assertGreaterEqual(elapsed, timeout - 0.05)
            self.assertLessEqual(elapsed, timeout + self.TOLERANCE)

    @staticmethod
    def _stop_pid(path):
        try:
            with open(path, encoding="ascii") as handle:
                pid = int(handle.read().strip())
        except (OSError, ValueError):
            return
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


class TestCleanupNames(unittest.TestCase):
    def test_cleanup_finishes_when_process_name_is_not_utf8(self):
        script = (
            "import ctypes, time\n"
            "libc = ctypes.CDLL(None, use_errno=True)\n"
            "name = b'\\xff\\xfe\\x80\\x81'\n"
            "if libc.prctl(15, name, 0, 0, 0) != 0:\n"
            "    raise SystemExit(1)\n"
            "time.sleep(60)\n"
        )
        proc = subprocess.Popen([sys.executable, "-c", script])
        try:
            raw = b""
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                try:
                    with open(f"/proc/{proc.pid}/stat", "rb") as handle:
                        raw = handle.read()
                except OSError:
                    raw = b""
                if b"\xff\xfe\x80\x81" in raw:
                    break
                if proc.poll() is not None:
                    self.fail(f"name helper exited {proc.returncode} with {raw!r}")
                time.sleep(0.02)
            else:
                self.fail(f"process name was not invalid UTF-8: {raw!r}")
            rows = _proc_ids()
            self.assertIn(proc.pid, [row[0] for row in rows])
            result = capture(
                [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'ok')"],
                max_bytes=32,
                timeout=2,
            )
            self.assertEqual(result.returncode, 0)
            self.assertEqual(result.stdout, b"ok")
        finally:
            try:
                proc.kill()
            except OSError:
                pass
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass


if __name__ == "__main__":
    unittest.main()
