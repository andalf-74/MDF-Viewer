"""Test-side writer for synthetic BLF files (#199).

The real example recording can't be committed, so reader tests build their
own BLF files from these object builders. Layouts mirror Vector's binlog
objects (and python-can's writer), independently of the reader under test.
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

LOG_CONTAINER = 10

_FILE_HEADER = struct.Struct("<4sLBBBBBBBBQQLL8H8H")


def _obj(obj_type: int, body: bytes, timestamp_ns: int = 0, *,
         header_version: int = 1, ten_mics: bool = False) -> bytes:
    """One LOBJ object (base header + v1/v2 header + body + padding)."""
    flags = 1 if ten_mics else 2
    ts = timestamp_ns // 10_000 if ten_mics else timestamp_ns
    if header_version == 1:
        ext = struct.pack("<LHHQ", flags, 0, 0, ts)
    elif header_version == 2:
        ext = struct.pack("<LBxHQ8x", flags, 0, 0, ts)
    else:
        ext = struct.pack("<LHHQ", flags, 0, 0, ts) + b"\0" * 16
    header_size = 16 + len(ext)
    obj_size = header_size + len(body)
    base = struct.pack("<4sHHLL", b"LOBJ", header_size, header_version, obj_size, obj_type)
    return base + ext + body + b"\0" * (obj_size % 4)


def can_message(t: float, channel: int, can_id: int, data: bytes, *, extended: bool = True,
                remote: bool = False, message2: bool = True, header_version: int = 1,
                ten_mics: bool = False, dlc: int | None = None) -> bytes:
    raw_id = can_id | (0x80000000 if extended else 0)
    body = struct.pack("<HBBL8s", channel, 0x80 if remote else 0,
                       len(data) if dlc is None else dlc, raw_id, data.ljust(8, b"\0"))
    if message2:
        body += struct.pack("<LBBH", 0, 0, 0, 0)
    return _obj(86 if message2 else 1, body, round(t * 1e9),
                header_version=header_version, ten_mics=ten_mics)


def can_fd_message(t: float, channel: int, can_id: int, data: bytes, *, extended: bool = True,
                   edl: bool = True, remote: bool = False) -> bytes:
    raw_id = can_id | (0x80000000 if extended else 0)
    body = struct.pack("<HBBLLBBB5x64s", channel, 0x80 if remote else 0, 0, raw_id, 0, 0,
                       0x1 if edl else 0, len(data), data.ljust(64, b"\0"))
    return _obj(100, body, round(t * 1e9))


def can_fd_message_64(t: float, channel: int, can_id: int, data: bytes, *, extended: bool = True,
                      edl: bool = True, remote: bool = False, valid: int | None = None) -> bytes:
    raw_id = can_id | (0x80000000 if extended else 0)
    flags = (0x1000 if edl else 0) | (0x0010 if remote else 0)
    head = struct.pack("<BBBBLLLLLLLHBBL", channel, 0, len(data) if valid is None else valid, 0,
                       raw_id, 0, flags, 0, 0, 0, 0, 0, 0, 0, 0)
    return _obj(101, head + data, round(t * 1e9))


# --- J1939 transport protocol (#203) ----------------------------------------
#
# Frames are (time s, channel, 29-bit CAN ID, payload) tuples, so tests can
# feed them to a FrameStoreBuilder directly (`frames_to_store`) or write
# them into a BLF file (`frames_to_objects`).

TpFrame = tuple[float, int, int, bytes]


def tp_cm_id(source: int, destination: int, priority: int = 7) -> int:
    return (priority << 26) | (0xEC << 16) | (destination << 8) | source


def tp_dt_id(source: int, destination: int, priority: int = 7) -> int:
    return (priority << 26) | (0xEB << 16) | (destination << 8) | source


def tp_cm_data(control: int, pgn: int, size: int = 0, count: int = 0, byte4: int = 0xFF) -> bytes:
    """TP.CM payload: control, size (LE), packet count, byte 4, PGN (LE)."""
    return bytes([control, size & 0xFF, size >> 8, count, byte4,
                  pgn & 0xFF, (pgn >> 8) & 0xFF, (pgn >> 16) & 0xFF])


def tp_cts_data(pgn: int, packets: int, next_sequence: int) -> bytes:
    """TP.CM CTS payload: packets to send, next sequence number, PGN (LE)."""
    return bytes([0x11, packets, next_sequence, 0xFF, 0xFF,
                  pgn & 0xFF, (pgn >> 8) & 0xFF, (pgn >> 16) & 0xFF])


def tp_dt_data(sequence: int, chunk: bytes) -> bytes:
    return bytes([sequence]) + chunk.ljust(7, bytes([0xFF]))


def tp_packets(data: bytes) -> list[bytes]:
    return [data[i:i + 7] for i in range(0, len(data), 7)]


def bam_transfer(t0: float, channel: int, source: int, pgn: int, data: bytes, *,
                 gap: float = 0.05, priority: int = 7, size: int | None = None,
                 count: int | None = None) -> list[TpFrame]:
    """A BAM transfer: TP.CM BAM at *t0*, then one TP.DT every *gap* seconds."""
    packets = tp_packets(data)
    size = len(data) if size is None else size
    count = len(packets) if count is None else count
    frames = [(t0, channel, tp_cm_id(source, 0xFF, priority),
               tp_cm_data(0x20, pgn, size, count))]
    for i, chunk in enumerate(packets, start=1):
        frames.append((t0 + i * gap, channel, tp_dt_id(source, 0xFF, priority),
                       tp_dt_data(i, chunk)))
    return frames


def rts_cts_transfer(t0: float, channel: int, source: int, destination: int, pgn: int,
                     data: bytes, *, per_cts: int = 2, gap: float = 0.01,
                     priority: int = 7, ack: bool = True) -> list[TpFrame]:
    """An RTS/CTS transfer: RTS, then CTS rounds of *per_cts* packets, then EndOfMsgAck."""
    packets = tp_packets(data)
    t = t0
    frames = [(t, channel, tp_cm_id(source, destination, priority),
               tp_cm_data(0x10, pgn, len(data), len(packets), per_cts))]
    seq = 1
    while seq <= len(packets):
        t += gap
        frames.append((t, channel, tp_cm_id(destination, source, priority),
                       tp_cts_data(pgn, per_cts, seq)))
        for _ in range(per_cts):
            if seq > len(packets):
                break
            t += gap
            frames.append((t, channel, tp_dt_id(source, destination, priority),
                           tp_dt_data(seq, packets[seq - 1])))
            seq += 1
    if ack:
        t += gap
        frames.append((t, channel, tp_cm_id(destination, source, priority),
                       tp_cm_data(0x13, pgn, len(data), len(packets))))
    return frames


def frames_to_store(frames: list[TpFrame]):
    """An InMemoryFrameStore holding *frames* (all extended, classical CAN)."""
    import numpy as np

    from mdf_viewer.model.bus_frames import FrameStoreBuilder

    builder = FrameStoreBuilder()
    if frames:
        n = len(frames)
        payloads = np.zeros((n, 8), dtype=np.uint8)
        for row, (_t, _ch, _id, data) in enumerate(frames):
            payloads[row, :len(data)] = np.frombuffer(data, dtype=np.uint8)
        builder.add_chunk(
            np.array([f[0] for f in frames], dtype=np.float64),
            np.array([f[1] for f in frames], dtype=np.uint64),
            np.array([f[2] for f in frames], dtype=np.uint64),
            np.ones(n, dtype=bool),
            np.zeros(n, dtype=bool),
            payloads,
            np.array([len(f[3]) for f in frames], dtype=np.uint8),
        )
    return builder.build()


def frames_to_objects(frames: list[TpFrame]) -> list[bytes]:
    """CAN_MESSAGE2 objects for *frames*, in time order."""
    return [can_message(t, ch, can_id, data) for t, ch, can_id, data in sorted(frames, key=lambda f: f[0])]


def app_text(text: str, *, source: int = 0, utf16: bool = False) -> bytes:
    raw = text.encode("utf-16-le") + b"\0\0" if utf16 else text.encode("cp1252") + b"\0"
    return _obj(65, struct.pack("<LLLL", source, 0, len(raw), 0) + raw)


def raw_object(obj_type: int, body: bytes = b"\0" * 16, *, header_version: int = 1) -> bytes:
    return _obj(obj_type, body, header_version=header_version)


def write_blf(path: Path, objects: list[bytes], *, container_size: int = 4096,
              compress: bool = True, start=(2026, 11, 25, 12, 21, 23, 882),
              application: tuple[int, int, int, int] = (2, 17, 0, 0),
              header_size: int = 144, object_count: int | None = None,
              file_size: int | None = None) -> Path:
    """Write *objects* into containers of *container_size* uncompressed bytes.

    Objects are concatenated and then cut at fixed sizes, so objects
    straddle container boundaries exactly as in real files. The header
    records the object count and the file size, as Vector's tools do;
    *object_count* / *file_size* override them (0 = an unfinalized file).
    """
    stream = b"".join(objects)
    containers = []
    for i in range(0, len(stream), container_size):
        chunk = stream[i:i + container_size]
        payload = zlib.compress(chunk) if compress else chunk
        method = 2 if compress else 0
        body = struct.pack("<H6xL4x", method, len(chunk)) + payload
        containers.append(_container(body))
    year, month, day, hour, minute, second, ms = start
    systime = (year, month, 2, day, hour, minute, second, ms)
    app_id, major, minor, build = application
    body = b"".join(containers)
    if file_size is None:
        file_size = header_size + len(body)
    if object_count is None:
        object_count = len(objects)
    header = _FILE_HEADER.pack(b"LOGG", header_size, app_id, major, minor, build,
                               4, 7, 0, 0, file_size, len(stream), object_count, 0,
                               *systime, *systime)
    header += b"\0" * (header_size - len(header))
    path.write_bytes(header + body)
    return path


def _container(body: bytes) -> bytes:
    obj_size = 16 + len(body)
    base = struct.pack("<4sHHLL", b"LOBJ", 16, 1, obj_size, LOG_CONTAINER)
    return base + body + b"\0" * (obj_size % 4)
