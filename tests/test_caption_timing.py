"""Field 2 is sent first, the way live ATSC does, and the English line still shows with the picture.

A decoder that latches onto field 2, or that waits for the next caption to learn the
length of this one, shows the line several seconds late. This plays a real filtered
transport stream in mpv and checks the clock, not a mock of the filter.
"""

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
sys.path.insert(0, ROOT)

from engine.cc_field import CaptionFieldFilter  # noqa: E402
from tests.test_hud_captions import _odd, _text_pairs  # noqa: E402


def _frames(label, fps, secs):
    frames = []
    for _ in range(fps * secs):
        frames.append((bytes([_odd(0x01), _odd(0x05)]), bytes([0x80, 0x80])))
    seq = [bytes([_odd(0x14), _odd(0x20)]), bytes([_odd(0x14), _odd(0x2E)]),
           bytes([_odd(0x14), _odd(0x70)])] + _text_pairs(label) + [bytes([_odd(0x14), _odd(0x2F)])]
    t = fps
    eoc = None
    for i, pair in enumerate(seq):
        if t < len(frames):
            frames[t] = (bytes([_odd(0x01), _odd(0x05)]), pair)
            if i == len(seq) - 1:
                eoc = t / fps
        t += 1
    return frames, eoc


def _inject(es, frames):
    out = bytearray()
    i, n = 0, 0
    while True:
        j = es.find(b"\x00\x00\x01\x00", i)
        if j < 0:
            out += es[i:]
            break
        out += es[i:j + 4]
        k = es.find(b"\x00\x00\x01", j + 4)
        out += es[j + 4:k]
        field2, field1 = frames[n % len(frames)]
        n += 1
        out += b"\x00\x00\x01" + bytes([
            0xB2, 0x47, 0x41, 0x39, 0x34, 0x03, 0xC2, 0xFF,
            0xFD, field2[0], field2[1],
            0xFC, field1[0], field1[1],
            0xFF,
        ])
        i = k
    return bytes(out)


def _filtered_ts(path):
    """The follower's first read can be a short unaligned slice. Filter it that way."""
    with open(path, "rb") as handle:
        raw = handle.read()
    blob = b"\x00\x11" + raw
    filt = CaptionFieldFilter()
    out = filt.feed(blob[:20])
    pos = 20
    while pos < len(blob):
        out += filt.feed(blob[pos:pos + 188 * 40])
        pos += 188 * 40
    out += filt.feed(b"")
    return out


def _ipc(sock, *args):
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(2)
        s.connect(sock)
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


@unittest.skipUnless(shutil.which("mpv") and shutil.which("ffmpeg"), "no mpv or ffmpeg")
class TestLiveCaptionTiming(unittest.TestCase):
    def test_field2_first_captions_show_with_the_picture(self):
        work = tempfile.mkdtemp(prefix="yagi-cc-time-")
        self.addCleanup(shutil.rmtree, work, True)
        secs = 5
        frames, eoc = _frames("ON TIME", 30, secs)
        self.assertIsNotNone(eoc)
        es = subprocess.run(
            ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=30",
             "-t", str(secs), "-c:v", "mpeg2video", "-g", "15", "-b:v", "400k", "-f", "mpeg2video", "-"],
            capture_output=True, check=True, timeout=60,
        ).stdout
        raw = os.path.join(work, "a.m2v")
        with open(raw, "wb") as handle:
            handle.write(_inject(es, frames))
        src = os.path.join(work, "a.ts")
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-fflags", "+genpts", "-i", raw, "-f", "lavfi",
             "-i", f"sine=frequency=440:duration={secs}", "-c:v", "copy", "-c:a", "ac3", "-shortest", src],
            capture_output=True, check=True, timeout=60,
        )
        played = os.path.join(work, "played.ts")
        with open(played, "wb") as handle:
            handle.write(_filtered_ts(src))
        sock = os.path.join(work, "mpv.sock")
        proc = subprocess.Popen(
            ["mpv", "--no-config", "--vo=null", "--ao=null", "--hwdec=no",
             "--sub-create-cc-track=yes", "--sid=1", f"--input-ipc-server={sock}", played],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        def _stop():
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)

        self.addCleanup(_stop)
        deadline = time.time() + 3
        while time.time() < deadline and not os.path.exists(sock):
            time.sleep(0.05)
        seen = None
        end = time.time() + 6
        while time.time() < end:
            pos = _ipc(sock, "get_property", "time-pos")
            text = (_ipc(sock, "get_property", "sub-text") or "").replace("\n", " ")
            audio = _ipc(sock, "get_property", "audio-pts")
            if "ON TIME" in text and pos is not None:
                seen = (float(pos), float(audio) if audio is not None else None, text)
                break
            time.sleep(0.1)
        self.assertIsNotNone(seen, "caption never showed")
        self.assertLessEqual(seen[0], eoc + 0.75, f"caption at {seen[0]:.2f}s, cue ended at {eoc:.2f}s")
        self.assertGreaterEqual(seen[0], eoc - 0.5, f"caption early at {seen[0]:.2f}s, cue ended at {eoc:.2f}s")
        self.assertIsNotNone(seen[1], "audio clock missing")
        self.assertLess(abs(seen[1] - seen[0]), 0.4, f"audio {seen[1]:.2f}s vs picture {seen[0]:.2f}s")
