"""Vectorised decoding of DBC signals from raw CAN payloads (#199).

Bit layouts follow canmatrix's own decoder (see bus_database's module
docstring): Intel signals read the payload as a little-endian integer with
`start_bit` as the least significant bit; Motorola signals read it
MSB-first with `start_bit` as the most significant bit. Each signal lies in
a window of at most 9 bytes; windows up to 8 bytes are extracted with uint64
arithmetic, a 9-byte window (a signal of 58+ bits that isn't byte-aligned)
falls back to Python integers.
"""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np

from mdf_viewer.model.bus_database import BusSignal
from mdf_viewer.model.bus_frames import FrameStore, RawFrameKey

#: Highest valid raw value per J1939 bit-length class, after SAE J1939-71 as
#: applied by asammdf's MAX_VALID_J1939. A signal's length is rounded up to
#: the next class; there is deliberately no 1-/2-bit class (asammdf #1237:
#: 2-bit status fields use all four values), so lengths up to 3 bits never
#: hit the 4-bit limit (REQ-BUS-094).
_J1939_MAX_VALID: tuple[tuple[int, int], ...] = (
    (4, 0xA),
    (8, 0xFA),
    (10, 0x3FA),
    (12, 0xFAF),
    (16, 0xFAFF),
    (20, 0xFAFFF),
    (24, 0xFAFFFF),
    (28, 0xFAFFFFF),
    (32, 0xFAFFFFFF),
    (64, 0xFFFFFFFFFFFFFFFF),
)


def j1939_max_valid(length: int) -> int | None:
    """Highest valid raw value for a J1939 signal of *length* bits, or None."""
    for size, max_valid in _J1939_MAX_VALID:
        if length <= size:
            return max_valid
    return None


def signal_bytes(signal: BusSignal) -> tuple[int, int]:
    """(first byte, last byte) of the payload window holding *signal*."""
    first = signal.start_bit // 8
    last = (signal.start_bit + signal.length - 1) // 8
    return first, last


def merged_frames(
    store: FrameStore, keys: Sequence[RawFrameKey]
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """One group's frames from all its raw keys, stable-sorted by time."""
    parts = [store.frames(k) for k in keys]
    if len(parts) == 1:
        return parts[0]
    width = max(p[1].shape[1] for p in parts)
    ts = np.concatenate([p[0] for p in parts])
    payloads = np.concatenate([
        p[1] if p[1].shape[1] == width
        else np.pad(p[1], ((0, 0), (0, width - p[1].shape[1])))
        for p in parts
    ])
    lengths = np.concatenate([p[2] for p in parts])
    order = np.argsort(ts, kind="stable")
    return ts[order], payloads[order], lengths[order]


def raw_values(
    payloads: np.ndarray, lengths: np.ndarray, signal: BusSignal, *, pad: bool = False
) -> tuple[np.ndarray, np.ndarray]:
    """Unsigned raw values of *signal*, and the mask of frames long enough to hold it.

    Returns (raw values, keep mask). By default a frame whose payload doesn't
    reach the signal's last byte gives no value (REQ-BUS-089): the raw
    values cover the kept rows only. With *pad* (J1939, REQ-BUS-095) they
    cover every row, 0 where the frame is too short, so the caller can mark
    those rows invalid instead of dropping them.
    """
    first, last = signal_bytes(signal)
    n = len(lengths)
    if payloads.ndim != 2 or payloads.shape[1] <= last:
        return np.zeros(n if pad else 0, dtype=np.uint64), np.zeros(n, dtype=bool)
    keep = lengths > last
    window = payloads[:, first:last + 1] if pad else payloads[keep, first:last + 1]
    raw = _window_values(window, signal, first, last)
    if pad:
        raw[~keep] = 0
    return raw, keep


def _window_values(window: np.ndarray, signal: BusSignal, first: int, last: int) -> np.ndarray:
    """Raw values of *signal* from its byte window, one per row."""
    nbytes = last - first + 1
    length = signal.length
    if nbytes <= 8:
        raw = np.zeros(len(window), dtype=np.uint64)
        if signal.little_endian:
            for i in range(nbytes):
                raw |= window[:, i].astype(np.uint64) << np.uint64(8 * i)
            shift = signal.start_bit % 8
        else:
            for i in range(nbytes):
                raw |= window[:, i].astype(np.uint64) << np.uint64(8 * (nbytes - 1 - i))
            shift = (last + 1) * 8 - (signal.start_bit + length)
        raw >>= np.uint64(shift)
        if length < 64:
            raw &= np.uint64((1 << length) - 1)
        return raw
    # 9-byte window: Python integers, rare (only unaligned signals of 58+ bits).
    order = "little" if signal.little_endian else "big"
    shift = signal.start_bit % 8 if signal.little_endian else (last + 1) * 8 - (signal.start_bit + length)
    mask = (1 << length) - 1
    values = [(int.from_bytes(bytes(row), order) >> shift) & mask for row in window]
    return np.array(values, dtype=np.uint64)


def physical_values(raw: np.ndarray, signal: BusSignal, *, j1939: bool) -> tuple[np.ndarray, int]:
    """Physical values (float64) for unsigned *raw*, with J1939 invalid values as NaN.

    Returns (values, number of invalid samples). The J1939 check runs on the
    unsigned raw value, before sign extension, and never for float signals
    (REQ-BUS-090–092).
    """
    length = signal.length
    if signal.is_float and length == 32:
        values = raw.astype(np.uint32).view(np.float32).astype(np.float64)
    elif signal.is_float and length == 64:
        values = raw.view(np.float64).copy()
    elif signal.signed and length > 0:
        if length == 64:
            values = raw.view(np.int64).astype(np.float64)
        else:
            sign_bit = np.uint64(1 << (length - 1))
            as_int = raw.astype(np.int64)
            values = np.where(raw & sign_bit, as_int - (1 << length), as_int).astype(np.float64)
    else:
        values = raw.astype(np.float64)
    if signal.factor != 1.0 or signal.offset != 0.0:
        values = values * signal.factor + signal.offset
    invalid = 0
    if j1939 and not signal.is_float:
        max_valid = j1939_max_valid(length)
        if max_valid is not None and max_valid < (1 << length) - 1:
            bad = raw > np.uint64(max_valid)
            invalid = int(np.count_nonzero(bad))
            if invalid:
                values = values.copy()
                values[bad] = np.nan
    return values, invalid


def mux_selected(mux_raw: np.ndarray, ranges: Sequence[tuple[int, int]]) -> np.ndarray:
    """Mask of frames whose raw multiplexer value lies in any of *ranges*."""
    selected = np.zeros(len(mux_raw), dtype=bool)
    for lo, hi in ranges:
        selected |= (mux_raw >= np.uint64(lo)) & (mux_raw <= np.uint64(hi))
    return selected


def decode_signal(
    timestamps: np.ndarray,
    payloads: np.ndarray,
    lengths: np.ndarray,
    signal: BusSignal,
    *,
    j1939: bool,
    multiplexer: BusSignal | None = None,
) -> tuple[np.ndarray, np.ndarray, int]:
    """Decode *signal* from one group's frames.

    Returns (timestamps, physical values, invalid count). A multiplexed
    signal keeps only frames whose multiplexer value selects it
    (REQ-BUS-071/073); a frame too short for the multiplexer selects nothing.
    A frame too short for the signal itself gives no sample for a non-J1939
    message (REQ-BUS-089) and an invalid (NaN) sample for a J1939 one
    (REQ-BUS-095).
    """
    rows = np.ones(len(lengths), dtype=bool)
    if multiplexer is not None and signal.mux_ranges:
        mux_raw, mux_keep = raw_values(payloads, lengths, multiplexer)
        selected = np.zeros(len(lengths), dtype=bool)
        selected[mux_keep] = mux_selected(mux_raw, signal.mux_ranges)
        rows = selected
    raw, keep = raw_values(payloads[rows], lengths[rows], signal, pad=j1939)
    values, invalid = physical_values(raw, signal, j1939=j1939)
    if not j1939:
        return timestamps[rows][keep], values, invalid
    # J1939 messages vary their length by design: a row too short for the
    # signal keeps its timestamp as an invalid sample (REQ-BUS-095).
    short = ~keep
    count = int(np.count_nonzero(short))
    if count:
        values = values.copy()
        values[short] = np.nan
        invalid += count
    return timestamps[rows], values, invalid
