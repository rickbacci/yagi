"""Field 2 captions are blanked in place, and a short unaligned read is not emitted raw."""

import os
import tempfile
import unittest

from engine.cc_field import CC_HEADER, TS_PACKET, CaptionFieldFilter
from engine.follow_ts import TsFollower


def _odd(value):
    return value | (0x80 if bin(value).count("1") % 2 == 0 else 0)


def _packet(payload, pid=0x21):
    pkt = bytearray(TS_PACKET)
    pkt[0] = 0x47
    pkt[1] = (pid >> 8) & 0x1F
    pkt[2] = pid & 0xFF
    pkt[3] = 0x10
    pkt[4:4 + len(payload)] = payload
    return bytes(pkt)


def _caption_packet():
    """One field 2 pair, then one field 1 pair, inside ATSC user data."""
    field2 = bytes([0xFD, _odd(0x01), _odd(0x05)])
    field1 = bytes([0xFC, _odd(ord("H")), _odd(ord("I"))])
    payload = CC_HEADER + bytes([0xC2, 0xFF]) + field2 + field1 + bytes([0xFF])
    return _packet(payload)


class TestCaptionFieldFilter(unittest.TestCase):
    def test_field2_is_blanked_and_field1_is_kept(self):
        out = CaptionFieldFilter().feed(_caption_packet())
        self.assertEqual(len(out), TS_PACKET)
        self.assertNotIn(b"\xfd", out)
        marker = out.find(bytes([0xFA, 0x00, 0x00]))
        self.assertGreater(marker, 0)
        self.assertEqual(out[marker] & 0x07, 0x02)
        field1 = bytes([0xFC, _odd(ord("H")), _odd(ord("I"))])
        self.assertIn(field1, out)

    def test_an_invalid_field2_filler_is_blanked_too(self):
        """0xF9 is field 2 with the valid bit already clear. It still latches the decoder."""
        field2 = bytes([0xF9, 0x01, 0x05])
        field1 = bytes([0xFC, _odd(ord("H")), _odd(ord("I"))])
        payload = CC_HEADER + bytes([0xC2, 0xFF]) + field2 + field1 + bytes([0xFF])
        out = CaptionFieldFilter().feed(_packet(payload))
        self.assertEqual(len(out), TS_PACKET)
        self.assertNotIn(b"\xf9", out)
        marker = out.find(bytes([0xFA, 0x00, 0x00]))
        self.assertGreater(marker, 0)
        self.assertEqual(out[marker] & 0x07, 0x02)
        self.assertIn(field1, out)

    def test_a_short_leading_junk_chunk_is_held_until_the_boundary_is_known(self):
        blob = b"\x00\x11" + _caption_packet() + _caption_packet()
        filt = CaptionFieldFilter()
        self.assertEqual(filt.feed(blob[:20]), b"")
        self.assertTrue(filt.carry)
        out = filt.feed(blob[20:])
        self.assertEqual(filt.carry, b"")
        self.assertNotIn(b"\xfd", out)
        self.assertIn(bytes([0xFA, 0x00, 0x00]), out)
        self.assertIn(bytes([0xFC, _odd(ord("H")), _odd(ord("I"))]), out)
        whole = CaptionFieldFilter().feed(blob)
        self.assertEqual(out, whole)

    def test_aligned_packets_are_not_held(self):
        blob = _caption_packet() * 30
        out = CaptionFieldFilter().feed(blob)
        self.assertEqual(len(out), len(blob))
        self.assertNotIn(b"\xfd", out)
        self.assertIn(bytes([0xFA, 0x00, 0x00]), out)

    def test_a_long_buffer_that_is_not_mpegts_passes_through(self):
        junk = bytes(range(256)) * 2
        self.assertGreaterEqual(len(junk), TS_PACKET * 2)
        self.assertEqual(CaptionFieldFilter().feed(junk), junk)

    def test_one_non_ts_packet_is_not_held(self):
        packet = b"A" * TS_PACKET
        self.assertEqual(CaptionFieldFilter().feed(packet), packet)

    def test_there_is_no_timed_flush(self):
        self.assertFalse(hasattr(CaptionFieldFilter(), "flush"))


class TestFailedWriteResetsCaptions(unittest.TestCase):
    def test_a_failed_player_write_parses_the_retry_from_scratch(self):
        pkt = _caption_packet()
        fresh = CaptionFieldFilter().feed(pkt)
        follower = TsFollower("/tmp/yagi-no-such.ts", 0, "/tmp/yagi-no-such.sock")
        follower.pos = len(pkt) + 50
        held = follower._captions.feed(b"\x11\x22" + pkt[:40])
        self.assertEqual(held, b"")
        self.assertTrue(follower._captions.carry)
        follower._abandon_write(len(pkt), True)
        self.assertEqual(follower._captions.carry, b"")
        self.assertEqual(follower._captions.streams, {})
        self.assertEqual(follower.pos, 50)
        self.assertTrue(follower._break)
        self.assertEqual(follower._captions.feed(pkt), fresh)

    def test_a_replaced_file_drops_a_tail_kept_for_alignment(self):
        with tempfile.TemporaryDirectory() as tmp:
            live = os.path.join(tmp, "live.ts")
            with open(live, "wb") as handle:
                handle.write(b"\x47" + b"\x00" * 187)
            follower = TsFollower(live, 0, os.path.join(tmp, "s.sock"))
            follower._open_file()
            follower._captions.carry = b"\x11\x22old"
            follower._break = False
            os.rename(live, live + ".old")
            with open(live, "wb") as handle:
                handle.write(b"\x47" * TS_PACKET)
            follower._maybe_reopen()
            self.assertTrue(follower._break)
            follower._running = False
            if follower._fd is not None:
                os.close(follower._fd)
                follower._fd = None
