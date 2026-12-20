"""Keep CEA-608 field 1 captions readable in the live picture.

Some stations send station data (XDS), not captions, on CEA-608 field 2, and
send it before field 1 in each frame. mpv's caption decoder shows the first
field it sees, so on those stations it shows the field 2 data as garbled text
instead of the field 1 captions.

This rewrites field 2 caption pairs as CEA-708 data pairs in the bytes handed
to mpv, so the decoder sees only field 1. A station whose field 2 carries real
captions (CC3/CC4, for example Spanish) repeats its CC3/CC4 channel code.
Field 2 pairs are held back only until a video stream shows that repeat or
HOLD_SECONDS of stream time pass. With the repeat, the held pairs are released
unchanged and later ones pass through. Without it, held and later field 2
pairs are rewritten.

Only caption type bits change. Packet sizes, timing, audio and video stay the
same, and the saved stream on disk is not touched.
"""

from __future__ import annotations

from typing import Dict, List, Optional, Tuple

TS_PACKET = 188
CC_HEADER = b"\x00\x00\x01\xb2GA94\x03"
# ponytail: fixed 1.5 s hold; raise it if a CC3 station starts its repeats later.
HOLD_SECONDS = 1.5
CC3_REPEATS_FOR_CAPTIONS = 2
PCR_HZ = 90000


class _Stream:
    def __init__(self) -> None:
        self.tail = b""
        self.need = 0
        self.header = True  # next cc bytes are the 2-byte cc_data header
        self.triplets_left = 0
        self.partial = bytearray()
        self.partial_pos: List[int] = []
        self.last_cc3: Optional[Tuple[int, int]] = None
        self.cc3_repeats = 0
        self.mode = "hold"  # hold, hide, keep
        self.hold_start: Optional[int] = None
        self.clock: Optional[int] = None


class CaptionFieldFilter:
    """Buffers whole TS packets while a stream's field 2 is unclassified."""

    def __init__(self) -> None:
        self.streams: Dict[int, _Stream] = {}
        self._held_streams: list = []
        self.carry = b""
        self.pending = bytearray()  # packets held back, rewritten on release

    def reset(self) -> None:
        self.streams.clear()
        self.carry = b""
        self.pending = bytearray()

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
        lead = buf[:start]
        base = len(self.pending)
        self.pending += buf[start:end]
        for off in range(base, len(self.pending), TS_PACKET):
            self._packet(off)
        if any(st.mode == "hold" and st.hold_start is not None for st in self.streams.values()):
            return lead
        out = self._release()
        return lead + out

    def flush(self) -> bytes:
        for pos, b0, st in self._held_streams:
            if st.mode != "keep":
                self.pending[pos] = (b0 & 0xFC) | 0x02
        return self._release() + self.carry

    def _release(self) -> bytes:
        out = bytes(self.pending)
        self.pending = bytearray()
        return out

    @staticmethod
    def _find_sync(buf: bytes) -> int:
        for i in range(0, max(0, len(buf) - TS_PACKET)):
            if buf[i] == 0x47 and buf[i + TS_PACKET] == 0x47:
                return i
        return -1

    def _packet(self, off: int) -> None:
        out = self.pending
        if out[off] != 0x47 or out[off + 1] & 0x80:
            return
        pid = ((out[off + 1] & 0x1F) << 8) | out[off + 2]
        afc = (out[off + 3] >> 4) & 0x3
        pos = off + 4
        if afc in (2, 3):
            afl = out[off + 4]
            if afl >= 7 and out[off + 5] & 0x10:
                pcr = (out[off + 6] << 25) | (out[off + 7] << 17) | (out[off + 8] << 9) | (out[off + 9] << 1) | (out[off + 10] >> 7)
                st = self.streams.get(pid)
                if st is None:
                    st = self.streams[pid] = _Stream()
                st.clock = pcr
                self._check_hold(st)
            pos = off + 5 + afl
        if afc not in (1, 3) or pos >= off + TS_PACKET:
            return
        st = self.streams.get(pid)
        if out[off + 1] & 0x40 and out[pos:pos + 3] == b"\x00\x00\x01" and pos + 9 <= off + TS_PACKET:
            pos += 9 + out[pos + 8]
            if st is not None:
                st.tail = b""
                st.need = 0
                st.partial = bytearray()
                st.partial_pos = []
        if pos >= off + TS_PACKET:
            return
        if st is None:
            st = self.streams[pid] = _Stream()
        for i in range(pos, off + TS_PACKET):
            self._byte(i, st)

    def _byte(self, i: int, st: _Stream) -> None:
        out = self.pending
        b = out[i]
        if st.need:
            st.partial.append(b)
            st.partial_pos.append(i)
            st.need -= 1
            if st.need == 0:
                self._cc_bytes(st)
            return
        window = st.tail + bytes([b])
        if window.endswith(CC_HEADER):
            st.need = 2
            st.header = True
            st.partial = bytearray()
            st.partial_pos = []
            st.tail = b""
            return
        st.tail = window[-(len(CC_HEADER) - 1):]

    def _cc_bytes(self, st: _Stream) -> None:
        data = bytes(st.partial)
        if st.header:
            st.header = False
            st.triplets_left = data[0] & 0x1F
            if st.triplets_left:
                st.need = 3
                st.partial = bytearray()
                st.partial_pos = []
            return
        st.triplets_left -= 1
        b0, b1, b2 = data
        pos0 = st.partial_pos[0]
        if st.triplets_left:
            st.need = 3
            st.partial = bytearray()
            st.partial_pos = []
        if (b0 >> 2) & 1 and (b0 & 3) == 1:
            self._field2(st, pos0, b0, b1, b2)

    def _check_hold(self, st: _Stream) -> None:
        if st.mode != "hold" or st.hold_start is None or st.clock is None:
            return
        if ((st.clock - st.hold_start) % (1 << 33)) / PCR_HZ >= HOLD_SECONDS:
            st.mode = "hide"
            self._rewrite_held()

    def _rewrite_held(self) -> None:
        # Rewrite held pairs of every stream now classed hide; drop them from held.
        keep = []
        for pos, b0, st in getattr(self, "_held_streams", []):
            if st.mode == "hide":
                self.pending[pos] = (b0 & 0xFC) | 0x02
            elif st.mode == "hold":
                keep.append((pos, b0, st))
        self._held_streams = keep

    def _field2(self, st: _Stream, pos: int, b0: int, b1: int, b2: int) -> None:
        a, c = b1 & 0x7F, b2 & 0x7F
        repeated = False
        if b1 != 0x80 and a in (0x15, 0x1D):
            repeated = st.last_cc3 == (a, c)
            st.last_cc3 = (a, c)
        elif b1 != 0x80:
            st.last_cc3 = None
        if repeated:
            st.cc3_repeats += 1
        if st.cc3_repeats >= CC3_REPEATS_FOR_CAPTIONS and st.mode != "keep":
            st.mode = "keep"
            self._rewrite_held()
        if st.mode == "keep":
            return
        if st.mode == "hide":
            self.pending[pos] = (b0 & 0xFC) | 0x02
            return
        if st.hold_start is None and st.clock is not None:
            st.hold_start = st.clock
        self._held_streams.append((pos, b0, st))
        self._check_hold(st)
