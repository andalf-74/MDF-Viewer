"""Raw CAN frames read from a bus recording, grouped per raw frame key (#199).

Pure data: no Qt, no DBC knowledge. `FrameStore` is the seam between reading
a recording and decoding it: everything above it (matching, decoding,
`BlfLoader`) only asks "give me this key's timestamps and payloads". The
in-memory implementation here is the first one; a streaming store for very
large recordings (#201) or a J1939 transport-protocol reassembly layer
(#203) can be swapped in behind the same protocol.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import NamedTuple, Protocol

import numpy as np


class RawFrameKey(NamedTuple):
    """Identifies one stream of frames: same bus channel, same CAN ID.

    *channel* is 1-based, as BLF numbers it. *fd* is the frame's EDL flag
    (a CAN FD frame), not the BLF object type it was stored in.
    """

    channel: int
    can_id: int
    extended: bool
    fd: bool


class FrameStore(Protocol):
    """Read access to raw frames, per key."""

    def keys(self) -> list[RawFrameKey]: ...

    def count(self, key: RawFrameKey) -> int: ...

    def frames(self, key: RawFrameKey) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """(timestamps float64[n], payloads uint8[n, width], lengths uint8[n]).

        Timestamps are seconds since the recording's header start time and
        ascending (stable-sorted at build time). Payload rows are padded with
        zeros beyond each frame's own length.
        """
        ...

    def channels(self) -> list[int]: ...

    def total_frames(self) -> int: ...

    def nbytes(self) -> int:
        """Memory held for frame data, for REQ-NFR-061/REQ-BUS-120."""
        ...


class InMemoryFrameStore:
    """FrameStore holding every frame in memory, built by `FrameStoreBuilder`."""

    def __init__(
        self, data: dict[RawFrameKey, tuple[np.ndarray, np.ndarray, np.ndarray]]
    ) -> None:
        self._data = data

    def keys(self) -> list[RawFrameKey]:
        return sorted(self._data)

    def count(self, key: RawFrameKey) -> int:
        entry = self._data.get(key)
        return 0 if entry is None else len(entry[0])

    def frames(self, key: RawFrameKey) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        entry = self._data.get(key)
        if entry is None:
            return (
                np.empty(0, dtype=np.float64),
                np.empty((0, 0), dtype=np.uint8),
                np.empty(0, dtype=np.uint8),
            )
        return entry

    def channels(self) -> list[int]:
        return sorted({k.channel for k in self._data})

    def total_frames(self) -> int:
        return sum(len(entry[0]) for entry in self._data.values())

    def nbytes(self) -> int:
        return sum(t.nbytes + p.nbytes + n.nbytes for t, p, n in self._data.values())

    def close(self) -> None:
        self._data = {}


class FrameStoreBuilder:
    """Accumulates frames chunk by chunk (one chunk per BLF container).

    Chunks are kept per key and joined once in `build()`, so memory never
    holds more than the frames themselves plus one container's worth of
    temporaries, and there is no growth slack left over afterwards
    (REQ-NFR-061). `build()` also trims each key's payload width to the
    longest frame actually seen and stable-sorts each key by time, since a
    BLF file does not guarantee time order across channels (#199 review).
    """

    def __init__(self) -> None:
        self._chunks: dict[RawFrameKey, list[tuple[np.ndarray, np.ndarray, np.ndarray]]] = {}

    def add_chunk(
        self,
        timestamps: np.ndarray,
        channels: np.ndarray,
        can_ids: np.ndarray,
        extended: np.ndarray,
        fd: np.ndarray,
        payloads: np.ndarray,
        lengths: np.ndarray,
    ) -> None:
        """Add one batch of frames; all arrays share the first dimension."""
        if len(timestamps) == 0:
            return
        codes = (
            (channels.astype(np.uint64) << np.uint64(34))
            | (fd.astype(np.uint64) << np.uint64(33))
            | (extended.astype(np.uint64) << np.uint64(32))
            | can_ids.astype(np.uint64)
        )
        unique_codes, inverse = np.unique(codes, return_inverse=True)
        if len(unique_codes) == 1:
            groups = [np.arange(len(codes))]
        else:
            order = np.argsort(inverse, kind="stable")
            bounds = np.searchsorted(inverse[order], np.arange(1, len(unique_codes)))
            groups = np.split(order, bounds)
        for code, rows in zip(unique_codes.tolist(), groups):
            key = RawFrameKey(
                channel=code >> 34,
                can_id=code & 0xFFFFFFFF,
                extended=bool((code >> 32) & 1),
                fd=bool((code >> 33) & 1),
            )
            self._chunks.setdefault(key, []).append(
                (timestamps[rows], payloads[rows], lengths[rows])
            )

    def build(self) -> InMemoryFrameStore:
        data: dict[RawFrameKey, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
        for key, chunks in self._chunks.items():
            ts = np.concatenate([c[0] for c in chunks]).astype(np.float64, copy=False)
            lengths = np.concatenate([c[2] for c in chunks]).astype(np.uint8, copy=False)
            width = int(lengths.max()) if len(lengths) else 0
            payloads = np.concatenate([c[1][:, :width] for c in chunks])
            if len(ts) > 1 and np.any(np.diff(ts) < 0):
                order = np.argsort(ts, kind="stable")
                ts, payloads, lengths = ts[order], payloads[order], lengths[order]
            data[key] = (ts, np.ascontiguousarray(payloads), lengths)
        self._chunks = {}
        return InMemoryFrameStore(data)


@dataclass
class BlfRecording:
    """Everything read from a BLF file before any DBC is applied."""

    path: str
    start_time: datetime | None
    application: str
    store: FrameStore
    file_size: int
    #: Frames of other bus types that were skipped, by bus family (REQ-BUS-012).
    skipped_by_bus: dict[str, int] = field(default_factory=dict)
    #: User text annotations (APP_TEXT, source 0), in recorded order (REQ-BUS-102).
    annotations: list[str] = field(default_factory=list)
    #: Set when the file was damaged partway through (REQ-BUS-112).
    damage: str | None = None

    @property
    def first_frame_s(self) -> float | None:
        firsts = [self.store.frames(k)[0][0] for k in self.store.keys() if self.store.count(k)]
        return float(min(firsts)) if firsts else None

    @property
    def last_frame_s(self) -> float | None:
        lasts = [self.store.frames(k)[0][-1] for k in self.store.keys() if self.store.count(k)]
        return float(max(lasts)) if lasts else None
