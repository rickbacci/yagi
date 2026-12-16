"""Changing to another station on the same tower changes the picture and the sound.

Live TV plays the whole tower and the HUD picks this station's tracks, so
8.2 and 8.3 are a track change, not a retune. mpv 0.42 groups an MPEG-TS
tower's stations into editions and lists only one station's tracks unless
it is told to flatten them, so the HUD could not find 8.2 or 8.3 at all.

This runs real mpv with the options Yagi launches it with and the real
tv_hud.lua. Each station has its own picture size and audio layout, so the
test can tell which station is actually playing.
"""

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import MagicMock, patch

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
sys.path.insert(0, ROOT)

# program number -> (picture size, audio channels, tone)
STATIONS = {1: ((320, 180), 2, 440), 2: ((480, 270), 1, 660), 3: ((640, 360), 6, 880)}


def _yagi_mpv_options(tmp):
    """The mpv options launch_file uses for a recording, with its --script-opts, minus the window, socket and file."""
    from player import controller
    controller._flatten_editions = None
    rec = os.path.join(tmp, "show.ts")
    with open(rec, "wb") as f:
        f.write(b"x" * (256 * 1024))
    player = controller.MpvController(socket_path=os.path.join(tmp, "probe.sock"))
    # Only the player start is faked. The mpv option probe runs for real.
    fake = types.SimpleNamespace(**{k: getattr(subprocess, k) for k in dir(subprocess) if not k.startswith("__")})
    popen = MagicMock(return_value=MagicMock(pid=1, poll=MagicMock(return_value=None)))
    fake.Popen = popen
    with patch.object(controller, "subprocess", fake), \
            patch.object(controller.MpvController, "is_running", return_value=False), \
            patch.object(controller.MpvController, "_reap_stale_window"), \
            patch("player.controller.update_player_state"):
        if not player.launch_file(rec):
            raise AssertionError("launch_file refused a recording")
    argv = next(list(c.args[0]) for c in popen.call_args_list if c.args and "mpv" in c.args[0])
    argv = argv[argv.index("mpv") + 1:-1]
    drop = ("--input-ipc-server=", "--log-file=", "--hwdec=", "--force-window=")
    return [a for a in argv if not a.startswith(drop)]


class Mpv:
    def __init__(self, sock):
        self.sock = sock

    def get(self, prop):
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(5)
            s.connect(self.sock)
            s.sendall((json.dumps({"command": ["get_property", prop]}) + "\n").encode())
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

    def send(self, *args):
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(5)
            s.connect(self.sock)
            s.sendall((json.dumps({"command": list(args)}) + "\n").encode())
            s.recv(65536)


@unittest.skipUnless(shutil.which("mpv") and shutil.which("ffmpeg"), "no mpv or ffmpeg")
class TestSubchannelSwitch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.media = tempfile.mkdtemp(prefix="yagi-sub-")
        ins, maps, progs = [], [], []
        for n, ((w, h), ch, hz) in STATIONS.items():
            path = os.path.join(cls.media, f"s{n}.ts")
            subprocess.run(
                ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size={w}x{h}:rate=30",
                 "-f", "lavfi", "-i", f"sine=frequency={hz}", "-t", "30", "-c:v", "mpeg2video", "-g", "15",
                 "-b:v", "600k", "-c:a", "ac3", "-ac", str(ch), path],
                capture_output=True, check=True, timeout=120,
            )
            ins += ["-i", path]
            maps += ["-map", str(n - 1)]
            progs += ["-program", f"program_num={n}:st={2 * (n - 1)}:st={2 * (n - 1) + 1}"]
        cls.tower = os.path.join(cls.media, "tower.ts")
        subprocess.run(["ffmpeg", "-v", "error", "-y", *ins, *maps, "-c", "copy", *progs, cls.tower],
                       capture_output=True, check=True, timeout=120)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.media, ignore_errors=True)

    def set_station(self, n):
        with open(self.state_path, "w", encoding="utf-8") as f:
            json.dump({"full_mux": True, "service_id": n, "view": "live", "paused": False}, f)

    def watch(self, station):
        """Yagi's mpv and HUD playing the tower as live TV, tuned to station."""
        d = tempfile.mkdtemp(prefix="yagi-sub-run-")
        self.addCleanup(shutil.rmtree, d, True)
        options = _yagi_mpv_options(d)
        env = dict(os.environ, XDG_CONFIG_HOME=os.path.join(d, "config"),
                   XDG_CACHE_HOME=os.path.join(d, "cache"), XDG_RUNTIME_DIR=d)
        os.makedirs(os.path.join(d, "config", "yagi"))
        os.makedirs(os.path.join(d, "cache", "yagi", "timeshift"))
        live = os.path.join(d, "cache", "yagi", "timeshift", "live.ts")
        shutil.copy(self.tower, live)
        self.state_path = os.path.join(d, "config", "yagi", "timeshift_active.json")
        self.set_station(station)
        sock = os.path.join(d, "m.sock")
        self.log_path = os.path.join(d, "mpv.log")
        proc = subprocess.Popen(
            ["mpv", "--no-config", "--vo=null", "--ao=null", "--hwdec=no", *options,
             f"--input-ipc-server={sock}", f"--log-file={self.log_path}", live],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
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
        for _ in range(100):
            if (mpv.get("video-params") or {}).get("w"):
                break
            time.sleep(0.1)
        return mpv

    def assert_playing(self, mpv, station):
        """The picture and the sound are this station's, and both are moving."""
        (w, h), channels, _ = STATIONS[station]
        end = time.time() + 6
        while time.time() < end:
            if ((mpv.get("video-params") or {}).get("w"), (mpv.get("audio-params") or {}).get("channel-count")) == (w, channels):
                break
            time.sleep(0.2)
        frame, audio = mpv.get("estimated-frame-number"), mpv.get("audio-pts")
        time.sleep(1.0)
        seen = {
            "picture": ((mpv.get("video-params") or {}).get("w"), (mpv.get("video-params") or {}).get("h")),
            "audio channels": (mpv.get("audio-params") or {}).get("channel-count"),
            "frames moved": (mpv.get("estimated-frame-number") or 0) - (frame or 0),
            "audio moved": round((mpv.get("audio-pts") or 0) - (audio or 0), 2),
            "tracks": [(t["type"], t["id"], t.get("program-id"), t.get("selected"))
                       for t in mpv.get("track-list") or [] if t["type"] != "sub"],
        }
        self.assertEqual(seen["picture"], (w, h), f"station {station} picture is not showing: {seen}")
        self.assertEqual(seen["audio channels"], channels, f"station {station} sound is not playing: {seen}")
        self.assertGreater(seen["frames moved"], 10, f"station {station} picture is frozen: {seen}")
        self.assertGreater(seen["audio moved"], 0.5, f"station {station} sound stopped: {seen}")

    def test_switching_stations_changes_picture_and_sound(self):
        mpv = self.watch(1)
        self.assert_playing(mpv, 1)
        for station in (2, 3, 1, 2):
            self.set_station(station)
            mpv.send("script-message", "tv-program")
            self.assert_playing(mpv, station)

    def test_opening_on_a_subchannel_plays_that_subchannel(self):
        mpv = self.watch(2)
        self.assert_playing(mpv, 2)


if __name__ == "__main__":
    unittest.main()
