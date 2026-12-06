"""J1939 transport-protocol reassembly for bus recordings (#203).

A J1939 message longer than 8 bytes travels as a transfer: a TP.CM frame
(PGN 0xEC00) announces it, TP.DT frames (PGN 0xEB00) carry it 7 bytes at a
time, either broadcast (BAM) or in a connection with the receiver (RTS/CTS).
`reassemble()` turns every complete transfer of a recording into one
message under a synthetic transport key, independently of any DBC, so
matching and decoding treat reassembled messages like any other frames.

Rules (bus-recordings.md, "J1939 Transport Protocol"):
- TP.CM byte map: byte 0 control (0x20 BAM, 0x10 RTS, 0x11 CTS, 0x13
  EndOfMsgAck, 0xFF Abort); bytes 1–2 size (little-endian); byte 3 packet
  count; bytes 5–7 PGN (little-endian, 18 bits). TP.DT: byte 0 sequence
  number (1-based), bytes 1–7 data.
- Transfers are kept apart by (bus channel, sender, destination)
  (REQ-BUS-164). The receiver's CTS/EndOfMsgAck are looked up with the
  addresses swapped; an Abort in both directions; all three must name the
  transfer's PGN, so transfers running in opposite directions never touch
  each other. These frames belong to the transfer (REQ-BUS-166).
- Complete when packets 1..n have arrived: the message is their data cut to
  the announced size, stamped with the last packet (REQ-BUS-160/161).
- Incomplete (REQ-BUS-171/172): more than 0.75 s (BAM) or 1.25 s (RTS/CTS)
  between consecutive frames of the transfer from either side; a new
  BAM/RTS from the same sender to the same destination; an Abort; still open
  at the end of the recording; a sequence number of 0 or above n; a size of
  0 or a packet count other than ceil(size / 7). Sizes of 8 bytes or fewer
  are accepted (REQ-BUS-174).
- TP frames shorter than 8 bytes, and frames belonging to no transfer
  (strays), are attributed to nothing.
- An unexpected error on one bus channel is logged and that channel gets no
  transfers; the other channels go on.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

import numpy as np

from mdf_viewer.errors import BlfReadCancelled
from mdf_viewer.model.bus_frames import (
    FrameStore,
    InMemoryFrameStore,
    RawFrameKey,
    TransportResult,
)

logger = logging.getLogger(__name__)

TP_CM_PF = 0xEC
TP_DT_PF = 0xEB

BAM = 0x20
RTS = 0x10
CTS = 0x11
END_OF_MSG_ACK = 0x13
ABORT = 0xFF

#: Longest gap between two consecutive frames of a transfer (REQ-BUS-171).
BAM_TIMEOUT_S = 0.75
RTS_TIMEOUT_S = 1.25

_CANCEL_POLL_EVENTS = 4096


def is_tp_key(key: RawFrameKey) -> bool:
    """True for a raw key carrying TP.CM or TP.DT frames."""
    return (
        key.extended
        and not key.fd
        and not key.transport
        and ((key.can_id >> 16) & 0xFF) in (TP_CM_PF, TP_DT_PF)
    )


def transport_can_id(priority: int, pgn: int, source: int, destination: int) -> int:
    """Synthetic 29-bit ID of a reassembled message.

    Carries the TP.CM frame's priority, the announced PGN and the sender's
    address; for a PDU1 PGN (PF < 0xF0) the PS byte is the transfer's
    destination, as it would be in a single frame.
    """
    pf = (pgn >> 8) & 0xFF
    ps = destination if pf < 0xF0 else pgn & 0xFF
    return ((priority & 0x7) << 26) | (((pgn & 0x3FF00) | ps) << 8) | (source & 0xFF)


def reassemble(
    store: FrameStore, is_cancelled: Callable[[], bool] | None = None
) -> TransportResult:
    """Reassemble every J1939 transport-protocol transfer in *store*.

    Raises BlfReadCancelled when *is_cancelled* returns True.
    """
    by_channel: dict[int, list[RawFrameKey]] = {}
    for key in store.keys():
        if is_tp_key(key):
            by_channel.setdefault(key.channel, []).append(key)

    messages: dict[RawFrameKey, list[tuple[float, bytes]]] = {}
    attributions: dict[RawFrameKey, dict[RawFrameKey, int]] = {}
    completed = incomplete = 0
    for channel in sorted(by_channel):
        _check_cancel(is_cancelled)
        state = _Channel(channel, is_cancelled)
        try:
            state.run(store, by_channel[channel])
        except BlfReadCancelled:
            raise
        except Exception:  # noqa: BLE001 — one channel's error must not cost the others
            logger.exception("J1939 transport-protocol reassembly failed on CAN%d", channel)
            continue
        completed += state.completed
        incomplete += state.incomplete
        for tkey, items in state.messages.items():
            messages.setdefault(tkey, []).extend(items)
        for raw, per_transport in state.attributions.items():
            target = attributions.setdefault(raw, {})
            for tkey, count in per_transport.items():
                target[tkey] = target.get(tkey, 0) + count

    return TransportResult(
        store=_build_store(messages),
        completed=completed,
        incomplete=incomplete,
        attributions=attributions,
    )


def _check_cancel(is_cancelled: Callable[[], bool] | None) -> None:
    if is_cancelled is not None and is_cancelled():
        raise BlfReadCancelled()


def _build_store(messages: dict[RawFrameKey, list[tuple[float, bytes]]]) -> InMemoryFrameStore:
    data: dict[RawFrameKey, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
    for tkey, items in messages.items():
        items.sort(key=lambda item: item[0])
        width = max(len(payload) for _ts, payload in items)
        ts = np.array([t for t, _p in items], dtype=np.float64)
        payloads = np.zeros((len(items), width), dtype=np.uint8)
        for row, (_t, payload) in enumerate(items):
            payloads[row, :len(payload)] = np.frombuffer(payload, dtype=np.uint8)
        lengths = np.array([len(p) for _t, p in items], dtype=np.uint16)
        data[tkey] = (ts, payloads, lengths)
    return InMemoryFrameStore(data)


class _Transfer:
    __slots__ = (
        "mode", "pgn", "size", "count", "tkey", "packets", "last_ts",
        "frames", "complete", "bad",
    )

    def __init__(self, mode: int, pgn: int, size: int, count: int,
                 tkey: RawFrameKey, ts: float) -> None:
        self.mode = mode
        self.pgn = pgn
        self.size = size
        self.count = count
        self.tkey = tkey
        self.packets: dict[int, bytes] = {}
        self.last_ts = ts
        self.frames: dict[RawFrameKey, int] = {}
        self.complete = False
        #: The transfer can no longer complete (REQ-BUS-172); it stays open
        #: so its remaining frames are still attributed to it.
        self.bad = not (size >= 1 and count == -(-size // 7))

    def expired(self, ts: float) -> bool:
        limit = BAM_TIMEOUT_S if self.mode == BAM else RTS_TIMEOUT_S
        return ts - self.last_ts > limit

    def attribute(self, raw: RawFrameKey, ts: float) -> None:
        self.frames[raw] = self.frames.get(raw, 0) + 1
        self.last_ts = ts


class _Channel:
    """The state machine for one bus channel."""

    def __init__(self, channel: int, is_cancelled: Callable[[], bool] | None) -> None:
        self.channel = channel
        self.is_cancelled = is_cancelled
        #: Open transfers by (sender, destination).
        self.open: dict[tuple[int, int], _Transfer] = {}
        self.messages: dict[RawFrameKey, list[tuple[float, bytes]]] = {}
        self.attributions: dict[RawFrameKey, dict[RawFrameKey, int]] = {}
        self.completed = 0
        self.incomplete = 0

    def run(self, store: FrameStore, keys: list[RawFrameKey]) -> None:
        events: list[tuple[float, int, RawFrameKey, list[int]]] = []
        for key in keys:
            ts, payloads, lengths = store.frames(key)
            if payloads.ndim != 2 or payloads.shape[1] < 8:
                continue
            keep = lengths >= 8
            kind = 0 if ((key.can_id >> 16) & 0xFF) == TP_CM_PF else 1
            rows = payloads[keep, :8].tolist()
            for t, row in zip(ts[keep].tolist(), rows):
                events.append((t, kind, key, row))
        # TP.CM before TP.DT at equal timestamps; stable otherwise.
        events.sort(key=lambda e: (e[0], e[1]))

        for i, (ts, kind, key, data) in enumerate(events):
            if i % _CANCEL_POLL_EVENTS == 0:
                _check_cancel(self.is_cancelled)
            source = key.can_id & 0xFF
            destination = (key.can_id >> 8) & 0xFF
            if kind == 0:
                self._control(ts, key, source, destination, data)
            else:
                self._data(ts, key, source, destination, data)
        for transfer in list(self.open.values()):
            self._finish(transfer)
        self.open.clear()

    # -- frames ----------------------------------------------------------------

    def _control(self, ts: float, key: RawFrameKey, source: int, destination: int,
                 data: list[int]) -> None:
        control = data[0]
        pgn = (data[5] | (data[6] << 8) | (data[7] << 16)) & 0x3FFFF
        if control in (BAM, RTS):
            self._close(source, destination)
            priority = (key.can_id >> 26) & 0x7
            tkey = RawFrameKey(
                channel=self.channel,
                can_id=transport_can_id(priority, pgn, source, destination),
                extended=True,
                fd=False,
                transport=True,
            )
            transfer = _Transfer(control, pgn, data[1] | (data[2] << 8), data[3], tkey, ts)
            transfer.attribute(key, ts)
            self.open[(source, destination)] = transfer
        elif control in (CTS, END_OF_MSG_ACK):
            transfer = self.open.get((destination, source))
            if transfer is None or transfer.mode != RTS or transfer.pgn != pgn:
                return
            if transfer.expired(ts):
                self._close(destination, source)
                return
            transfer.attribute(key, ts)
            if control == END_OF_MSG_ACK:
                self._close(destination, source)
        elif control == ABORT:
            for sender in ((destination, source), (source, destination)):
                transfer = self.open.get(sender)
                if transfer is not None and transfer.pgn == pgn:
                    transfer.attribute(key, ts)
                    self._close(*sender)
                    return

    def _data(self, ts: float, key: RawFrameKey, source: int, destination: int,
              data: list[int]) -> None:
        transfer = self.open.get((source, destination))
        if transfer is None or transfer.complete:
            return
        if transfer.expired(ts):
            self._close(source, destination)
            return
        transfer.attribute(key, ts)
        sequence = data[0]
        if sequence == 0 or sequence > transfer.count:
            transfer.bad = True
        if transfer.bad:
            return
        transfer.packets[sequence] = bytes(data[1:8])
        if len(transfer.packets) == transfer.count:
            payload = b"".join(transfer.packets[i] for i in range(1, transfer.count + 1))
            self.messages.setdefault(transfer.tkey, []).append((ts, payload[:transfer.size]))
            transfer.complete = True
            self.completed += 1
            if transfer.mode == BAM:
                self._close(source, destination)

    # -- bookkeeping -------------------------------------------------------------

    def _close(self, source: int, destination: int) -> None:
        transfer = self.open.pop((source, destination), None)
        if transfer is not None:
            self._finish(transfer)

    def _finish(self, transfer: _Transfer) -> None:
        if not transfer.complete:
            self.incomplete += 1
        for raw, count in transfer.frames.items():
            per_transport = self.attributions.setdefault(raw, {})
            per_transport[transfer.tkey] = per_transport.get(transfer.tkey, 0) + count
