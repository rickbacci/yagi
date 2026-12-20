"""Keep CEA-608 field 1 captions readable in the live picture.

Some stations send station data (XDS), not captions, on CEA-608 field 2, and
send it before field 1 in each frame. mpv's caption decoder shows the first
field it sees, so on those stations it shows the field 2 data as garbled text
instead of the field 1 captions.

This rewrites every field 2 caption pair as a CEA-708 data pair in the bytes
handed to mpv, so the decoder sees only field 1, the English captions. Each
pair is rewritten as soon as its first byte is read, so nothing is held back.

Only caption type bits change. Packet sizes, timing, audio and video stay the
same, and the saved stream on disk is not touched.
"""

from __future__ import annotations

from typing import Dict

TS_PACKET = 188
CC_HEADER = b"\x00\x00\x01\xb2GA94\x03"


class _Stream:
    def __init__(self) -> None:
        self.tail = b""
        self.stage = "scan"  # scan, header1, header2, triplet
        self.triplets_left = 0
        self.triplet_byte = 0

    def clear(self) -> None:
        self.tail = b""
        self.stage = "scan"
        self.triplets_left = 0
        self.triplet_byte = 0


class CaptionFieldFilter:
    """Rewrites field 2 caption pairs in place; never holds packets back."""

    def __init__(self) -> None:
        self.streams: Dict[int, _Stream] = {}
        self.carry = b""

    def reset(self) -> None:
        self.streams.clear()
        self.carry = b""

    def feed(self, data: bytes) -> bytes:
        buf = self.carry + data
        self.carry = b""
        if not buf:
            return b""
        start = 0
        if buf[0] != 0x47:
            sync = self._find_sync(buf)
            if sync < 0:
                # Not MPEG-TS: pass it through untouched.
                return buf
            start = sync
        end = start + ((len(buf) - start) // TS_PACKET) * TS_PACKET
        self.carry = buf[end:]
        out = bytearray(buf)
        for off in range(start, end, TS_PACKET):
            self._packet(out, off)
        return bytes(out[:end])

    def flush(self) -> bytes:
        return b""

    @staticmethod
    def _find_sync(buf: bytes) -> int:
        for i in range(0, max(0, len(buf) - TS_PACKET)):
            if buf[i] == 0x47 and buf[i + TS_PACKET] == 0x47:
                return i
        return -1

    def _packet(self, out: bytearray, off: int) -> None:
        if out[off] != 0x47 or out[off + 1] & 0x80:
            return
        pid = ((out[off + 1] & 0x1F) << 8) | out[off + 2]
        afc = (out[off + 3] >> 4) & 0x3
        pos = off + 4
        if afc in (2, 3):
            pos = off + 5 + out[off + 4]
        if afc not in (1, 3) or pos >= off + TS_PACKET:
            return
        st = self.streams.get(pid)
        if out[off + 1] & 0x40 and out[pos:pos + 3] == b"\x00\x00\x01" and pos + 9 <= off + TS_PACKET:
            pos += 9 + out[pos + 8]
            if st is not None:
                st.clear()
        if pos >= off + TS_PACKET:
            return
        if st is None:
            st = self.streams[pid] = _Stream()
        for i in range(pos, off + TS_PACKET):
            self._byte(out, i, st)

    def _byte(self, out: bytearray, i: int, st: _Stream) -> None:
        b = out[i]
        if st.stage == "header1":
            st.triplets_left = b & 0x1F
            st.stage = "header2"
            return
        if st.stage == "header2":
            st.stage = "triplet" if st.triplets_left else "scan"
            st.triplet_byte = 0
            return
        if st.stage == "triplet":
            if st.triplet_byte == 0 and (b >> 2) & 1 and (b & 3) == 1:
                # Field 2 pair: mark it as CEA-708 data so the decoder skips it.
                out[i] = (b & 0xFC) | 0x02
            st.triplet_byte += 1
            if st.triplet_byte == 3:
                st.triplet_byte = 0
                st.triplets_left -= 1
                if st.triplets_left == 0:
                    st.stage = "scan"
                    st.tail = b""
            return
        window = st.tail + bytes([b])
        if window.endswith(CC_HEADER):
            st.stage = "header1"
            st.tail = b""
            return
        st.tail = window[-(len(CC_HEADER) - 1):]
