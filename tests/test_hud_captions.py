"""Captions stay on this station's own CC track when toggled or when the station changes.

Live TV plays the whole tower, and mpv makes one CEA-608 track per station.
The real tv_hud.lua runs in headless mpv and is driven through its IPC socket.
"""

import json
import os
import shutil
import sys
import socket
import subprocess
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
sys.path.insert(0, ROOT)

from player.controller import flatten_editions_args  # noqa: E402


def _capture_debug():
    from player import controller
    try:
        res = controller.capture(["mpv", "--list-options"], max_bytes=1024 * 1024, timeout=5, text=True, errors="replace")
        return (res.returncode, "--flatten-editions" in (res.stdout or ""), len(res.stdout or ""), controller._flatten_editions)
    except Exception as exc:
        return repr(exc)


def _probe_debug():
    try:
        res = subprocess.run(["mpv", "--list-options"], capture_output=True, text=True, timeout=10)
        hits = [line for line in (res.stdout + res.stderr).splitlines() if "flatten" in line]
        return (res.returncode, hits, len(res.stdout), len(res.stderr))
    except Exception as exc:
        return repr(exc)

LUA = os.path.join(ROOT, "player", "scripts", "tv_hud.lua")


def _odd(x):
    return x | (0x80 if bin(x).count("1") % 2 == 0 else 0)


def _text_pairs(s):
    s = s.upper()
    if len(s) % 2:
        s += " "
    return [bytes([_odd(ord(s[i])), _odd(ord(s[i + 1]))]) for i in range(0, len(s), 2)]


def _cc_stream(label, fps=30, secs=20):
    """Pop-on captions: RCL, ENM, a row, the text, EOC, a new caption every ~3 s."""
    frames = [None] * (fps * secs)
    seq = [bytes([_odd(0x14), _odd(0x20)]), bytes([_odd(0x14), _odd(0x2E)]),
           bytes([_odd(0x14), _odd(0x70)])] + _text_pairs(label) + [bytes([_odd(0x14), _odd(0x2F)])]
    t, k = 0, 0
    while t < len(frames):
        for p in seq:
            if t < len(frames):
                frames[t] = p
            t += 1
        t += fps * 3
        k += 1
        seq = [bytes([_odd(0x14), _odd(0x20)]), bytes([_odd(0x14), _odd(0x2E)]),
               bytes([_odd(0x14), _odd(0x70)])] + _text_pairs(f"{label} {k}") + [bytes([_odd(0x14), _odd(0x2F)])]
    return [f if f else bytes([0x80, 0x80]) for f in frames]


def _inject(es, frames):
    """Put one CEA-608 pair in each picture's ATSC user data (GA94, type 3)."""
    out = bytearray()
    i, n = 0, 0
    while True:
        j = es.find(b"\x00\x00\x01\x00", i)
        if j < 0:
            out += es[i:]
            break
        out += es[i:j + 4]
        k = es.find(b"\x00\x00\x01", j + 4)
        e = es.find(b"\x00\x00\x01\xb5", j + 4)
        if e < 0 or e > k:
            out += es[j + 4:k]
            rest = b""
        else:
            e2 = es.find(b"\x00\x00\x01", e + 4)
            out += es[j + 4:e2]
            rest = es[e2:k] if e2 <= k else b""
        p = frames[n % len(frames)]
        n += 1
        out += b"\x00\x00\x01" + bytes([0xB2, 0x47, 0x41, 0x39, 0x34, 0x03, 0xC1, 0xFF, 0xFC, p[0], p[1], 0xFF])
        out += rest
        i = k
    return bytes(out)


def _station(label, out_ts):
    es = subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30", "-t", "20",
         "-c:v", "mpeg2video", "-g", "15", "-b:v", "800k", "-f", "mpeg2video", "-"],
        capture_output=True, check=True, timeout=120,
    ).stdout
    raw = out_ts + ".m2v"
    with open(raw, "wb") as f:
        f.write(_inject(es, _cc_stream(label)))
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-fflags", "+genpts", "-i", raw, "-f", "lavfi", "-i",
         "sine=frequency=440:duration=20", "-c:v", "copy", "-c:a", "ac3", "-shortest", out_ts],
        capture_output=True, check=True, timeout=120,
    )


class Mpv:
    debug = None

    def __init__(self, sock):
        self.sock = sock

    def cmd(self, *args):
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(5)
            s.connect(self.sock)
            s.sendall((json.dumps({"command": list(args)}) + "\n").encode())
            buf = b""
            while b"\n" not in buf:
                chunk = s.recv(65536)
                if not chunk:
                    break
                buf += chunk
            for line in buf.split(b"\n"):
                if line:
                    msg = json.loads(line)
                    if "error" in msg:
                        return msg.get("data")
        return None

    def state(self):
        sid = self.cmd("get_property", "sid")
        text = (self.cmd("get_property", "sub-text") or "").replace("\n", " / ")
        st = (self.cmd("get_property", "vid"), ("no" if sid in (False, None) else sid), text)
        if st[0] != 2 and self.debug is not None:
            tracks = self.cmd("get_property", "track-list") or []
            st = st + (self.cmd("get_property", "path"), flatten_editions_args(), _probe_debug(), _capture_debug(), self.debug(),
                       [(t["type"], t["id"], t.get("program-id")) for t in tracks])
        return st

    def wait_text(self, prefix, timeout=8):
        end = time.time() + timeout
        while time.time() < end:
            st = self.state()
            if st[2].startswith(prefix):
                return st
            time.sleep(0.2)
        return self.state()


@unittest.skipUnless(shutil.which("mpv") and shutil.which("ffmpeg"), "no mpv or ffmpeg")
class TestHudCaptions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.media = tempfile.mkdtemp(prefix="yagi-cc-")
        a = os.path.join(cls.media, "a.ts")
        b = os.path.join(cls.media, "b.ts")
        _station("AAA ONE", a)
        _station("BBB TWO", b)
        cls.single = a
        cls.tower = os.path.join(cls.media, "tower.ts")
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-i", a, "-i", b, "-map", "0", "-map", "1", "-c", "copy",
             "-program", "program_num=1:st=0:st=1", "-program", "program_num=2:st=2:st=3", cls.tower],
            capture_output=True, check=True, timeout=120,
        )

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.media, ignore_errors=True)

    def play(self, tower, station=None):
        """Start mpv with the HUD. With a station, play the tower as live TV on it."""
        d = tempfile.mkdtemp(prefix="yagi-cc-run-")
        self.addCleanup(shutil.rmtree, d, True)
        env = dict(os.environ, XDG_CONFIG_HOME=os.path.join(d, "config"),
                   XDG_CACHE_HOME=os.path.join(d, "cache"), XDG_RUNTIME_DIR=d)
        path = tower
        if station is not None:
            os.makedirs(os.path.join(d, "config", "yagi"))
            os.makedirs(os.path.join(d, "cache", "yagi", "timeshift"))
            path = os.path.join(d, "cache", "yagi", "timeshift", "live.ts")
            shutil.copy(tower, path)
            self.state_path = os.path.join(d, "config", "yagi", "timeshift_active.json")
            self.set_station(station)
        sock = os.path.join(d, "m.sock")
        log = open(os.path.join(d, "mpv.log"), "w")
        self.addCleanup(log.close)
        self.log_path = os.path.join(d, "mpv.log")
        proc = subprocess.Popen(
            ["mpv", "--no-config", "--vo=null", "--ao=null", "--hwdec=no", "--sub-create-cc-track=yes",
             "--slang=eng", "--subs-fallback=yes", *flatten_editions_args(), f"--script={LUA}", f"--input-ipc-server={sock}", path],
            env=env, stdout=log, stderr=log,
        )

        def stop():
            proc.kill()
            proc.wait()
        self.addCleanup(stop)
        for _ in range(100):
            if os.path.exists(sock):
                break
            time.sleep(0.1)
        mpv = Mpv(sock)
        def debug():
            with open(self.log_path, encoding="utf-8", errors="replace") as f:
                return f.read()[-3000:]
        mpv.debug = debug
        for _ in range(100):
            if mpv.cmd("get_property", "vid") not in (None, "auto"):
                break
            time.sleep(0.1)
        return mpv

    def set_station(self, station):
        with open(self.state_path, "w", encoding="utf-8") as f:
            json.dump({"full_mux": True, "service_id": station, "view": "live", "paused": False}, f)

    def test_a_station_two_off_then_on_returns_to_its_own_track(self):
        mpv = self.play(self.tower, station=2)
        start = mpv.wait_text("BBB TWO")
        self.assertEqual(start[0], 2, start)
        own = start[1]
        tracks = mpv.cmd("get_property", "track-list")
        subs = {t["id"]: t.get("program-id") for t in tracks if t["type"] == "sub"}
        self.assertEqual(subs.get(own), 2, subs)

        mpv.cmd("keypress", "c")
        time.sleep(0.5)
        self.assertEqual(mpv.state()[1], "no", "first c should turn captions off")
        mpv.cmd("keypress", "c")
        back = mpv.wait_text("BBB TWO", timeout=6)
        self.assertEqual(back[1], own, f"second c should return to station 2's track: {back}")
        self.assertTrue(back[2].startswith("BBB TWO"), back)

    def test_b_station_change_moves_captions_to_the_new_station(self):
        mpv = self.play(self.tower, station=1)
        start = mpv.wait_text("AAA ONE")
        self.assertEqual((start[0], start[1]), (1, 1), start)
        self.set_station(2)
        mpv.cmd("script-message", "tv-program")
        time.sleep(1.0)
        after = mpv.state()
        self.assertEqual(after[0], 2, after)
        tracks = mpv.cmd("get_property", "track-list")
        own = [t["id"] for t in tracks if t["type"] == "sub" and t.get("program-id") == 2]
        self.assertEqual([after[1]], own, f"sid should be station 2's CC track: {after}")
        self.assertNotIn("AAA", after[2], f"station 1's caption is still on screen: {after}")
        later = mpv.wait_text("BBB TWO", timeout=6)
        self.assertTrue(later[2].startswith("BBB TWO"), later)

    def test_c_single_station_still_toggles_off_and_on(self):
        mpv = self.play(self.single)
        start = mpv.wait_text("AAA ONE")
        self.assertEqual(start[1], 1, start)
        mpv.cmd("keypress", "c")
        time.sleep(0.5)
        self.assertEqual(mpv.state()[1], "no", "c should turn captions off")
        mpv.cmd("keypress", "c")
        back = mpv.wait_text("AAA ONE", timeout=6)
        self.assertEqual(back[1], 1, back)
        self.assertTrue(back[2].startswith("AAA ONE"), back)


if __name__ == "__main__":
    unittest.main()
