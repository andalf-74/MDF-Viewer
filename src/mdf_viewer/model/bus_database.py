"""DBC databases, converted into our own frozen types (#199).

canmatrix does the parsing; nothing outside this module sees a canmatrix
type. `canmatrix.formats.dbc` is imported directly rather than through
`canmatrix.formats.loadp`, which loads every format's parser via importlib
(PyInstaller can't see those imports, and arxml/xlsx parsing is slow and not
needed).

Bit positions are kept exactly as canmatrix stores them internally, since
`bus_decode` follows canmatrix's own decoding rules:
- little-endian (Intel): `start_bit` is the least significant bit, counted
  LSB-first across the payload read as a little-endian integer;
- big-endian (Motorola): `start_bit` is the most significant bit, counted
  MSB-first from the first payload byte.
"""

from __future__ import annotations

import contextlib
import io
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

from mdf_viewer.errors import DbcLoadError

_CACHE_LIMIT = 8
_cache: dict[tuple[str, int, int], "BusDatabase"] = {}


@dataclass(frozen=True)
class BusSignal:
    name: str
    start_bit: int
    length: int
    little_endian: bool
    signed: bool
    is_float: bool
    factor: float
    offset: float
    unit: str = ""
    comment: str = ""
    value_table: dict[int, str] = field(default_factory=dict)
    minimum: float | None = None
    maximum: float | None = None
    spn: int | None = None
    is_multiplexer: bool = False
    #: Name of the multiplexer selecting this signal; None if not multiplexed.
    multiplexer: str | None = None
    #: Raw multiplexer value ranges (inclusive) selecting this signal.
    mux_ranges: tuple[tuple[int, int], ...] = ()


@dataclass(frozen=True)
class BusMessage:
    name: str
    frame_id: int
    extended: bool
    is_j1939: bool
    size: int
    comment: str
    signals: tuple[BusSignal, ...]
    #: J1939 parameter group number (priority and PDU1 destination excluded).
    pgn: int | None = None
    #: J1939 source address the DBC defines the message for.
    source_address: int | None = None


@dataclass(frozen=True)
class BusDatabase:
    path: str
    messages: tuple[BusMessage, ...]
    #: Messages or signals that could not be read and were skipped (REQ-BUS-114).
    malformed: int = 0


def j1939_pgn(can_id: int) -> int:
    """PGN of a 29-bit J1939 ID: priority excluded, and for PDU1 (PF < 240)
    the destination address too — the same rule as canmatrix's
    `ArbitrationId.pgn`."""
    pf = (can_id >> 16) & 0xFF
    ps = (can_id >> 8) & 0xFF
    dp = (can_id >> 24) & 0x3  # data page + extended data page
    return (dp << 16) | (pf << 8) | (ps if pf >= 240 else 0)


def load_dbc(path: str | Path) -> BusDatabase:
    """Parse the DBC file at *path*; raises DbcLoadError naming the file.

    Results are cached by (path, mtime, size), so the database dialog's live
    preview and the final build share one parse.
    """
    path = Path(path)
    try:
        st = os.stat(path)
    except OSError as exc:
        raise DbcLoadError(f"Cannot read '{path.name}': {exc.strerror or exc}") from exc
    key = (str(path.resolve()), st.st_mtime_ns, st.st_size)
    cached = _cache.get(key)
    if cached is not None:
        return cached
    database = _parse(path)
    if len(_cache) >= _CACHE_LIMIT:
        _cache.pop(next(iter(_cache)))
    _cache[key] = database
    return database


class _CountingHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.ERROR)
        self.count = 0

    def emit(self, record: logging.LogRecord) -> None:
        self.count += 1


def _parse(path: Path) -> BusDatabase:
    try:
        from canmatrix.formats import dbc
    except ImportError as exc:  # pragma: no cover — canmatrix ships with asammdf
        raise DbcLoadError("DBC support is not available (canmatrix is missing).") from exc

    counter = _CountingHandler()
    canmatrix_logger = logging.getLogger("canmatrix")
    canmatrix_logger.addHandler(counter)
    try:
        # canmatrix reports some unparseable lines with print() rather than
        # logging; capture them so they can be counted (REQ-BUS-114) and
        # don't end up on the application's console.
        captured = io.StringIO()
        with open(path, "rb") as f, contextlib.redirect_stdout(captured):
            matrix = dbc.load(f)
    except OSError as exc:
        raise DbcLoadError(f"Cannot read '{path.name}': {exc.strerror or exc}") from exc
    except Exception as exc:  # noqa: BLE001 — any parser failure is the file's fault
        raise DbcLoadError(f"'{path.name}' is not a valid DBC file: {exc}") from exc
    finally:
        canmatrix_logger.removeHandler(counter)

    malformed = counter.count + captured.getvalue().count("error with line no")
    global_j1939 = str(matrix.attributes.get("ProtocolType", "")).strip('"').upper() == "J1939"
    messages: list[BusMessage] = []
    for frame in matrix.frames:
        try:
            messages.append(_convert_frame(frame, matrix, global_j1939))
        except Exception:  # noqa: BLE001 — skip one bad message, keep the rest (REQ-BUS-114)
            malformed += 1
    if not messages and malformed == 0 and not _looks_like_dbc(path):
        raise DbcLoadError(f"'{path.name}' is not a valid DBC file.")
    return BusDatabase(path=str(path), messages=tuple(messages), malformed=malformed)


def _looks_like_dbc(path: Path) -> bool:
    try:
        head = path.read_bytes()[:4096]
    except OSError:
        return False
    return b"BO_ " in head or b"VERSION" in head or b"NS_" in head


def _convert_frame(frame, matrix, global_j1939: bool) -> BusMessage:
    arb = frame.arbitration_id
    frame_id = int(arb.id)
    extended = bool(arb.extended)
    vformat = str(frame.attribute("VFrameFormat", matrix) or "")
    is_j1939 = extended and (
        bool(frame.is_j1939) or "J1939PG" in vformat or global_j1939
    )
    multiplexer = next((s.name for s in frame.signals if _is_multiplexer(s)), None)
    signals = tuple(_convert_signal(s, multiplexer) for s in frame.signals)
    return BusMessage(
        name=str(frame.name),
        frame_id=frame_id,
        extended=extended,
        is_j1939=is_j1939,
        size=int(frame.size),
        comment=str(frame.comment or ""),
        signals=signals,
        pgn=j1939_pgn(frame_id) if is_j1939 else None,
        source_address=(frame_id & 0xFF) if is_j1939 else None,
    )


def _is_multiplexer(signal) -> bool:
    return signal.multiplex == "Multiplexor" or bool(getattr(signal, "is_multiplexer", False))


def _convert_signal(signal, frame_multiplexer: str | None) -> BusSignal:
    mux_ranges: tuple[tuple[int, int], ...] = ()
    multiplexer: str | None = None
    mux_value = signal.multiplex if isinstance(signal.multiplex, int) else None
    if signal.mux_val_grp:
        mux_ranges = tuple((int(lo), int(hi)) for lo, hi in signal.mux_val_grp)
    elif mux_value is not None:
        mux_ranges = ((mux_value, mux_value),)
    if mux_ranges:
        multiplexer = signal.muxer_for_signal or frame_multiplexer
    spn = None
    try:
        spn_value = signal.spn
        spn = int(spn_value) if spn_value not in (None, "") else None
    except (TypeError, ValueError, AttributeError):
        spn = None
    return BusSignal(
        name=str(signal.name),
        start_bit=int(signal.start_bit),
        length=int(signal.size),
        little_endian=bool(signal.is_little_endian),
        signed=bool(signal.is_signed),
        is_float=bool(signal.is_float),
        factor=float(signal.factor),
        offset=float(signal.offset),
        unit=str(signal.unit or ""),
        comment=str(signal.comment or ""),
        value_table={int(k): str(v) for k, v in (signal.values or {}).items()},
        minimum=_opt_float(signal.min),
        maximum=_opt_float(signal.max),
        spn=spn,
        is_multiplexer=_is_multiplexer(signal),
        multiplexer=multiplexer,
        mux_ranges=mux_ranges,
    )


def _opt_float(value) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None
