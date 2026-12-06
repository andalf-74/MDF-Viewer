"""Reader for Vector BLF (binary logging format) bus recordings (#199).

Pure model code: no Qt, no DBC knowledge. `read_blf()` streams the file one
compressed container at a time and hands each container's CAN frames to a
`FrameStoreBuilder`, so memory holds the frame data itself rather than the
decompressed file (REQ-BUS-120).

Layouts follow Vector's binlog object definitions, cross-checked against
python-can's `BLFReader` (used only as a format reference; it is not a
dependency). Per container, only the object headers are walked in Python;
the CAN frame fields are then gathered for all frames at once with numpy
(REQ-NFR-060).

Error handling (REQ-BUS-110–112):
- A file whose header can't be read raises `BlfReadError`.
- Damage partway through (truncation, a corrupt compressed block, a broken
  object chain) stops the read and returns every frame read before it, with
  `BlfRecording.damage` describing what happened.
- A file that reads cleanly but is shorter than, or holds fewer objects
  than, its header records (e.g. cut exactly between two containers) is
  reported as damaged the same way.
- `is_cancelled()` returning True raises `BlfReadCancelled`.
- After reading, J1939 transport-protocol transfers are reassembled
  (`j1939_tp`, #203). A failure there is logged and leaves the recording
  without reassembled messages; it never stops the file from opening.
- Anything unexpected is converted into one of the above; nothing else
  escapes.
"""

from __future__ import annotations

import logging
import struct
import zlib
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import numpy as np

from mdf_viewer.errors import BlfReadCancelled, BlfReadError
from mdf_viewer.model import j1939_tp
from mdf_viewer.model.bus_frames import (
    BlfRecording,
    FrameStore,
    FrameStoreBuilder,
    TransportResult,
)

logger = logging.getLogger(__name__)

# --- File and object headers ------------------------------------------------

_FILE_HEADER = struct.Struct("<4sLBBBBBBBBQQLL8H8H")
_OBJ_BASE = struct.Struct("<4sHHLL")  # signature, header_size, header_version, obj_size, obj_type
_CONTAINER = struct.Struct("<H6xL4x")  # compression method, uncompressed size

_LOBJ = b"LOBJ"

# --- Object types -----------------------------------------------------------

LOG_CONTAINER = 10
CAN_MESSAGE = 1
CAN_MESSAGE2 = 86
CAN_FD_MESSAGE = 100
CAN_FD_MESSAGE_64 = 101
APP_TEXT = 65

#: Frame objects of other bus types: skipped, but counted by bus family
#: (REQ-BUS-012). Non-frame objects of any bus (statistics, errors, status)
#: are not listed here and are skipped silently (REQ-BUS-013).
_OTHER_BUS_FRAMES: dict[int, str] = {
    11: "LIN",        # LIN_MESSAGE
    57: "LIN",        # LIN_MESSAGE2
    29: "FlexRay",    # FLEXRAY_DATA
    66: "FlexRay",    # FR_RCVMESSAGE
    71: "Ethernet",   # ETHERNET_FRAME
    120: "Ethernet",  # ETHERNET_FRAME_EX
}

_COMPRESSION_NONE = 0
_COMPRESSION_ZLIB = 2

_TIME_TEN_MICS = 1
_CAN_EXT_BIT = 0x80000000
_REMOTE_FLAG = 0x80        # CAN_MESSAGE / CAN_MESSAGE2 / CAN_FD_MESSAGE flags byte
_FD_EDL = 0x01             # CAN_FD_MESSAGE fd_flags byte
_FD64_REMOTE = 0x0010      # CAN_FD_MESSAGE_64 flags
_FD64_EDL = 0x1000

_CAN_FD_MSG_DATA_OFFSET = 20   # channel H, flags B, dlc B, id L, frame len L, bitcount B, fd flags B, valid B, 5 reserved
_CAN_FD_64_DATA_OFFSET = 40

#: Application IDs Vector assigns in the BLF header, for the "Format" row.
_APPLICATIONS = {
    1: "CANalyzer", 2: "CANoe", 3: "CANstress", 4: "CANlog", 5: "CANape",
    6: "CANcaseXL log", 7: "Vector Logger Configurator", 200: "Porsche Logger",
    201: "CAETEC Logger", 202: "Vector Network Simulator", 203: "IPETRONIK Logger",
    204: "RT PK", 205: "PikeTec", 206: "Sparks",
}


def read_blf(
    path: str | Path,
    progress: Callable[[int, int], None] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
) -> BlfRecording:
    """Read every CAN frame of the BLF file at *path*.

    *progress* is called with (bytes read, file size) after each container.
    *is_cancelled* is polled at the same points; when it returns True the
    read stops with `BlfReadCancelled`.
    """
    path = Path(path)
    try:
        return _Reader(path, progress, is_cancelled).run()
    except (BlfReadError, BlfReadCancelled):
        raise
    except OSError as exc:
        raise BlfReadError(f"Cannot read '{path.name}': {exc}") from exc
    except Exception as exc:  # noqa: BLE001 — never let a malformed file crash the app
        raise BlfReadError(f"Cannot read '{path.name}': unexpected content ({exc})") from exc


class _Reader:
    def __init__(
        self,
        path: Path,
        progress: Callable[[int, int], None] | None,
        is_cancelled: Callable[[], bool] | None,
    ) -> None:
        self._path = path
        self._progress = progress
        self._is_cancelled = is_cancelled
        self._builder = FrameStoreBuilder()
        self._skipped: dict[str, int] = {}
        self._annotations: list[str] = []
        self._frames_read = 0
        self._objects_found = 0  # complete logged objects, containers not counted
        self._header_file_size = 0
        self._header_object_count = 0

    # -- top level -----------------------------------------------------------

    def run(self) -> BlfRecording:
        with open(self._path, "rb") as f:
            file_size = f.seek(0, 2)
            f.seek(0)
            start_time, application, header_size = self._read_file_header(f)
            f.seek(header_size)
            damage = self._read_objects(f, file_size)
        if damage is None:
            damage = self._check_against_header(file_size)
        store = self._builder.build()
        return BlfRecording(
            path=str(self._path),
            start_time=start_time,
            application=application,
            store=store,
            file_size=file_size,
            skipped_by_bus=self._skipped,
            annotations=self._annotations,
            damage=damage,
            transport=self._reassemble(store),
        )

    def _reassemble(self, store: FrameStore) -> TransportResult:
        try:
            return j1939_tp.reassemble(store, self._is_cancelled)
        except BlfReadCancelled:
            raise
        except Exception:  # noqa: BLE001 — reassembly must never stop a file from opening
            logger.exception("J1939 transport-protocol reassembly of '%s' failed", self._path.name)
            return TransportResult.empty()

    def _read_file_header(self, f) -> tuple[datetime | None, str, int]:
        raw = f.read(_FILE_HEADER.size)
        if len(raw) < _FILE_HEADER.size:
            raise BlfReadError(f"'{self._path.name}' is not a BLF file (header too short).")
        fields = _FILE_HEADER.unpack(raw)
        if fields[0] != b"LOGG":
            raise BlfReadError(f"'{self._path.name}' is not a BLF file.")
        header_size = fields[1]
        if header_size < _FILE_HEADER.size:
            raise BlfReadError(f"'{self._path.name}' has an invalid BLF header.")
        app_id, major, minor, build = fields[2], fields[3], fields[4], fields[5]
        name = _APPLICATIONS.get(app_id)
        version = f"{major}.{minor}.{build}"
        if name is None:
            application = f"application id {app_id}, version {version}"
        else:
            application = f"{name} {version}" if (major or minor or build) else name
        self._header_file_size = fields[10]
        self._header_object_count = fields[12]
        return _systemtime(fields[14:22]), application, header_size

    def _check_against_header(self, file_size: int) -> str | None:
        """Catch damage the object walk can't see, e.g. a cut exactly between containers.

        The logging tool records the file size and the number of logged
        objects in the header when it closes the file; 0 means it never
        finalized the file, so there is nothing to check against. Real
        Vector files contain a few more objects than the header counts, so
        only a shortfall is damage.
        """
        if self._header_file_size and file_size < self._header_file_size:
            return self._damage_summary(
                f"it is shorter than its header records "
                f"({file_size:,} of {self._header_file_size:,} bytes)"
            )
        if self._header_object_count and self._objects_found < self._header_object_count:
            return self._damage_summary(
                f"its header records {self._header_object_count:,} objects, "
                f"but only {self._objects_found:,} were found"
            )
        return None

    def _damage_summary(self, what: str) -> str:
        return f"The file is damaged: {what}. {self._frames_read:,} frames were read."

    def _read_objects(self, f, file_size: int) -> str | None:
        """Read top-level objects until EOF; return a damage description or None."""
        tail = b""
        while True:
            if self._is_cancelled is not None and self._is_cancelled():
                raise BlfReadCancelled()
            pos = f.tell()
            base = f.read(_OBJ_BASE.size)
            if not base:
                break
            if len(base) < _OBJ_BASE.size:
                return self._damage("the file ends partway through an object", pos)
            signature, _hsize, _hver, obj_size, obj_type = _OBJ_BASE.unpack(base)
            if signature != _LOBJ or obj_size < _OBJ_BASE.size:
                return self._damage("an object header is corrupt", pos)
            body = f.read(obj_size - _OBJ_BASE.size)
            if len(body) < obj_size - _OBJ_BASE.size:
                return self._damage("the file ends partway through an object", pos)
            f.read(obj_size % 4)  # padding between top-level objects

            if obj_type == LOG_CONTAINER:
                if len(body) < _CONTAINER.size:
                    return self._damage("a compressed block is corrupt", pos)
                method, _ = _CONTAINER.unpack_from(body)
                payload = body[_CONTAINER.size:]
                if method == _COMPRESSION_ZLIB:
                    try:
                        payload = zlib.decompress(payload)
                    except zlib.error:
                        return self._damage("a compressed block is corrupt", pos)
                elif method != _COMPRESSION_NONE:
                    return self._damage("a block uses an unknown compression method", pos)
                data = tail + payload if tail else payload
                consumed, broken = self._parse_objects(data)
                if broken:
                    return self._damage("an object inside a compressed block is corrupt", pos)
                tail = data[consumed:]
            else:
                # An uncompressed top-level object: parse it on its own.
                _, broken = self._parse_objects(base + body)
                if broken:
                    return self._damage("an object header is corrupt", pos)

            if self._progress is not None:
                self._progress(f.tell(), file_size)
        return None

    def _damage(self, what: str, pos: int) -> str:
        return f"The file is damaged: {what} at byte {pos:,}. {self._frames_read:,} frames were read before it."

    # -- objects inside a container -----------------------------------------

    def _parse_objects(self, data: bytes) -> tuple[int, bool]:
        """Parse every complete object in *data*.

        Returns (bytes consumed, broken). An object that runs past the end
        of *data* is left unconsumed for the next container. "Broken" means
        no object signature was found where the next object must start.
        """
        n = len(data)
        pos = 0
        unpack_base = _OBJ_BASE.unpack_from
        can_pos: list[int] = []
        fd_pos: list[int] = []
        fd64_pos: list[int] = []
        while pos + _OBJ_BASE.size <= n:
            if data[pos:pos + 4] != _LOBJ:
                found = data.find(_LOBJ, pos, pos + 8)
                if found < 0:
                    if pos + 8 > n:
                        break  # padding or a partial header: continues in the next container
                    return pos, True
                pos = found
                if pos + _OBJ_BASE.size > n:
                    break
            _sig, header_size, header_version, obj_size, obj_type = unpack_base(data, pos)
            if obj_size < header_size or header_size < _OBJ_BASE.size:
                return pos, True
            if pos + obj_size > n:
                break  # continues in the next container
            if header_version in (1, 2):
                if obj_type in (CAN_MESSAGE, CAN_MESSAGE2):
                    can_pos.append(pos)
                elif obj_type == CAN_FD_MESSAGE:
                    fd_pos.append(pos)
                elif obj_type == CAN_FD_MESSAGE_64:
                    fd64_pos.append(pos)
                elif obj_type == APP_TEXT:
                    self._read_app_text(data, pos, header_size, obj_size)
                else:
                    family = _OTHER_BUS_FRAMES.get(obj_type)
                    if family is not None:
                        self._skipped[family] = self._skipped.get(family, 0) + 1
            self._objects_found += 1
            pos += obj_size

        if can_pos or fd_pos or fd64_pos:
            buf = np.frombuffer(data, dtype=np.uint8)
            if can_pos:
                self._gather_can(buf, np.asarray(can_pos, dtype=np.int64))
            if fd_pos:
                self._gather_fd(buf, np.asarray(fd_pos, dtype=np.int64))
            if fd64_pos:
                self._gather_fd64(buf, np.asarray(fd64_pos, dtype=np.int64))
        return pos, False

    def _read_app_text(self, data: bytes, pos: int, header_size: int, obj_size: int) -> None:
        body = pos + header_size
        if body + 16 > pos + obj_size:
            return
        source, _reserved, text_length = struct.unpack_from("<LLL", data, body)
        if source != 0:
            return  # text the logging tool writes for its own use (REQ-BUS-102)
        start = body + 16
        end = min(start + text_length, pos + obj_size)
        text = _decode_text(data[start:end])
        if text:
            self._annotations.append(text)

    # -- vectorised field gathering -----------------------------------------

    @staticmethod
    def _u(buf: np.ndarray, offs: np.ndarray, width: int) -> np.ndarray:
        """Little-endian unsigned integers of *width* bytes at each offset."""
        out = np.zeros(len(offs), dtype=np.uint64)
        for i in range(width):
            out |= buf[offs + i].astype(np.uint64) << np.uint64(8 * i)
        return out

    def _timestamps(self, buf: np.ndarray, starts: np.ndarray) -> np.ndarray:
        # Object header v1 and v2 both place flags at +16 and the timestamp at +24.
        flags = self._u(buf, starts + 16, 4)
        raw = self._u(buf, starts + 24, 8).astype(np.float64)
        return np.where(flags == _TIME_TEN_MICS, raw * 1e-5, raw * 1e-9)

    def _body(self, buf: np.ndarray, starts: np.ndarray) -> np.ndarray:
        return starts + self._u(buf, starts + 4, 2).astype(np.int64)  # header_size

    def _gather_payload(
        self, buf: np.ndarray, data_offs: np.ndarray, lengths: np.ndarray, width: int
    ) -> np.ndarray:
        idx = data_offs[:, None] + np.arange(width, dtype=np.int64)[None, :]
        np.clip(idx, 0, len(buf) - 1, out=idx)
        payload = buf[idx]
        payload[np.arange(width)[None, :] >= lengths[:, None]] = 0
        return payload

    def _emit(self, ts, channels, raw_ids, fd, payload, lengths, keep) -> None:
        if not np.any(keep):
            return
        ids = raw_ids[keep]
        self._builder.add_chunk(
            timestamps=ts[keep],
            channels=channels[keep],
            can_ids=ids & np.uint64(0x1FFFFFFF),
            extended=(ids & np.uint64(_CAN_EXT_BIT)) != 0,
            fd=fd[keep],
            payloads=payload[keep],
            lengths=lengths[keep],
        )
        self._frames_read += int(np.count_nonzero(keep))

    def _gather_can(self, buf: np.ndarray, starts: np.ndarray) -> None:
        body = self._body(buf, starts)
        channels = self._u(buf, body, 2)
        flags = buf[body + 2]
        dlc = np.minimum(buf[body + 3], 8).astype(np.uint8)
        raw_ids = self._u(buf, body + 4, 4)
        payload = self._gather_payload(buf, body + 8, dlc, 8)
        keep = (flags & _REMOTE_FLAG) == 0
        fd = np.zeros(len(starts), dtype=bool)
        self._emit(self._timestamps(buf, starts), channels, raw_ids, fd, payload, dlc, keep)

    def _gather_fd(self, buf: np.ndarray, starts: np.ndarray) -> None:
        body = self._body(buf, starts)
        channels = self._u(buf, body, 2)
        flags = buf[body + 2]
        raw_ids = self._u(buf, body + 4, 4)
        fd = (buf[body + 13] & _FD_EDL) != 0
        valid = buf[body + 14].astype(np.uint8)
        lengths = np.where(fd, np.minimum(valid, 64), np.minimum(valid, 8)).astype(np.uint8)
        payload = self._gather_payload(buf, body + _CAN_FD_MSG_DATA_OFFSET, lengths, 64)
        keep = (flags & _REMOTE_FLAG) == 0
        self._emit(self._timestamps(buf, starts), channels, raw_ids, fd, payload, lengths, keep)

    def _gather_fd64(self, buf: np.ndarray, starts: np.ndarray) -> None:
        header_size = self._u(buf, starts + 4, 2).astype(np.int64)
        obj_size = self._u(buf, starts + 8, 4).astype(np.int64)
        body = starts + header_size
        channels = buf[body].astype(np.uint64)
        valid = buf[body + 2].astype(np.int64)
        raw_ids = self._u(buf, body + 4, 4)
        flags = self._u(buf, body + 12, 4)
        ext_offset = buf[body + 35].astype(np.int64)
        # The data field may be shorter than valid_bytes claims (python-can #1905).
        end = np.where(ext_offset > 0, ext_offset, obj_size)
        available = np.maximum(end - header_size - _CAN_FD_64_DATA_OFFSET, 0)
        fd = (flags & np.uint64(_FD64_EDL)) != 0
        limit = np.where(fd, 64, 8)
        lengths = np.minimum(np.minimum(valid, available), limit).astype(np.uint8)
        payload = self._gather_payload(buf, body + _CAN_FD_64_DATA_OFFSET, lengths, 64)
        keep = (flags & np.uint64(_FD64_REMOTE)) == 0
        self._emit(self._timestamps(buf, starts), channels, raw_ids, fd, payload, lengths, keep)


def _decode_text(raw: bytes) -> str:
    """Decode an APP_TEXT string: UTF-16LE when it looks like it (CANoe
    writes user comments that way), otherwise cp1252. Stops at the first
    NUL character."""
    if len(raw) >= 2 and raw[1:2] == b"\x00":
        text = raw.decode("utf-16-le", errors="replace")
    else:
        text = raw.decode("cp1252", errors="replace")
    return text.split("\x00", 1)[0].strip()


def _systemtime(fields: tuple[int, ...]) -> datetime | None:
    """A Windows SYSTEMTIME (year, month, weekday, day, h, m, s, ms), as written."""
    year, month, _weekday, day, hour, minute, second, ms = fields
    try:
        return datetime(year, month, day, hour, minute, second, ms * 1000)
    except ValueError:
        return None
