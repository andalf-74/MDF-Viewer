"""Tests for model/blf_reader.py and model/bus_frames.py (#199 M1)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import numpy as np
import pytest

from mdf_viewer.errors import BlfReadCancelled, BlfReadError, MdfLoadError
from mdf_viewer.model.blf_reader import read_blf
from mdf_viewer.model.bus_frames import RawFrameKey

from tests.model.blf_writer import (
    app_text,
    bam_transfer,
    can_fd_message,
    can_fd_message_64,
    can_message,
    frames_to_objects,
    raw_object,
    write_blf,
)

ID_A = 0x0CF00400
ID_B = 0x18FEF100


def _frames(n: int, *, channel: int = 1, can_id: int = ID_A, start: float = 10.0, step: float = 0.01):
    return [
        can_message(start + i * step, channel, can_id, bytes([i % 256, 1, 2, 3, 4, 5, 6, 7]))
        for i in range(n)
    ]


# -- basic reading ------------------------------------------------------------


@pytest.mark.requirement("REQ-BUS-010")
@pytest.mark.requirement("REQ-BUS-011")
def test_reads_classical_can_frames_per_key(tmp_path: Path):
    path = write_blf(tmp_path / "a.blf", _frames(5) + _frames(3, channel=2, can_id=ID_B))
    rec = read_blf(path)
    store = rec.store
    assert store.total_frames() == 8
    assert store.channels() == [1, 2]
    key_a = RawFrameKey(1, ID_A, True, False)
    ts, payloads, lengths = store.frames(key_a)
    assert store.count(key_a) == 5
    assert payloads.shape == (5, 8)
    assert list(payloads[:, 0]) == [0, 1, 2, 3, 4]
    assert list(lengths) == [8] * 5
    assert ts[0] == pytest.approx(10.0)


@pytest.mark.requirement("REQ-BUS-081")
def test_timestamps_are_seconds_since_header_start(tmp_path: Path):
    path = write_blf(tmp_path / "a.blf", [
        can_message(1315.0605, 1, ID_A, b"\x01"),
        can_message(1315.5, 1, ID_A, b"\x02", ten_mics=True),
    ])
    ts, _, _ = read_blf(path).store.frames(RawFrameKey(1, ID_A, True, False))
    assert ts[0] == pytest.approx(1315.0605)
    assert ts[1] == pytest.approx(1315.5)


def test_header_start_time_and_application(tmp_path: Path):
    path = write_blf(tmp_path / "a.blf", _frames(1), application=(2, 17, 3, 0))
    rec = read_blf(path)
    assert rec.start_time == datetime(2026, 11, 25, 12, 21, 23, 882000)
    assert rec.application == "CANoe 17.3.0"


def test_unknown_application_id_is_described_neutrally(tmp_path: Path):
    path = write_blf(tmp_path / "a.blf", _frames(1), application=(148, 55, 77, 0))
    assert read_blf(path).application == "application id 148, version 55.77.0"


def test_header_size_larger_than_struct_is_honoured(tmp_path: Path):
    path = write_blf(tmp_path / "a.blf", _frames(4), header_size=200)
    assert read_blf(path).store.total_frames() == 4


def test_standard_ids_and_can_message_v1_type_and_header_v2(tmp_path: Path):
    path = write_blf(tmp_path / "a.blf", [
        can_message(1.0, 1, 0x123, b"\xAA\xBB", extended=False, message2=False),
        can_message(2.0, 1, 0x123, b"\xCC\xDD", extended=False, header_version=2),
    ])
    store = read_blf(path).store
    key = RawFrameKey(1, 0x123, False, False)
    ts, payloads, lengths = store.frames(key)
    assert list(ts) == [1.0, 2.0]
    assert payloads.tolist() == [[0xAA, 0xBB], [0xCC, 0xDD]]
    assert list(lengths) == [2, 2]


def test_short_frames_keep_their_real_length(tmp_path: Path):
    path = write_blf(tmp_path / "a.blf", [
        can_message(1.0, 1, ID_A, b"\x01\x02\x03"),
        can_message(2.0, 1, ID_A, b"\x01\x02\x03\x04"),
    ])
    _, payloads, lengths = read_blf(path).store.frames(RawFrameKey(1, ID_A, True, False))
    assert list(lengths) == [3, 4]
    assert payloads.shape == (2, 4)
    assert payloads[0].tolist() == [1, 2, 3, 0]


def test_classical_dlc_above_8_is_clamped(tmp_path: Path):
    path = write_blf(tmp_path / "a.blf", [can_message(1.0, 1, ID_A, b"\x01" * 8, dlc=15)])
    _, _, lengths = read_blf(path).store.frames(RawFrameKey(1, ID_A, True, False))
    assert list(lengths) == [8]


@pytest.mark.requirement("REQ-BUS-013")
def test_remote_frames_are_skipped(tmp_path: Path):
    path = write_blf(tmp_path / "a.blf", [
        can_message(1.0, 1, ID_A, b"\x01", remote=True),
        can_message(2.0, 1, ID_A, b"\x02"),
        can_fd_message(3.0, 1, ID_B, b"\x03", remote=True),
        can_fd_message_64(4.0, 1, ID_B, b"\x04", remote=True),
    ])
    assert read_blf(path).store.total_frames() == 1


def test_objects_straddling_container_boundaries(tmp_path: Path):
    path = write_blf(tmp_path / "a.blf", _frames(500), container_size=37)
    rec = read_blf(path)
    ts, payloads, _ = rec.store.frames(RawFrameKey(1, ID_A, True, False))
    assert len(ts) == 500
    assert list(payloads[:, 0]) == [i % 256 for i in range(500)]
    assert rec.damage is None


def test_uncompressed_containers(tmp_path: Path):
    path = write_blf(tmp_path / "a.blf", _frames(50), compress=False, container_size=300)
    assert read_blf(path).store.total_frames() == 50


def test_out_of_order_timestamps_are_sorted_per_key(tmp_path: Path):
    path = write_blf(tmp_path / "a.blf", [
        can_message(3.0, 1, ID_A, b"\x03"),
        can_message(1.0, 1, ID_A, b"\x01"),
        can_message(2.0, 1, ID_A, b"\x02"),
    ])
    ts, payloads, _ = read_blf(path).store.frames(RawFrameKey(1, ID_A, True, False))
    assert list(ts) == [1.0, 2.0, 3.0]
    assert list(payloads[:, 0]) == [1, 2, 3]


# -- CAN FD -------------------------------------------------------------------


@pytest.mark.requirement("REQ-BUS-011")
def test_can_fd_message_with_edl(tmp_path: Path):
    data = bytes(range(20))
    path = write_blf(tmp_path / "a.blf", [can_fd_message(1.0, 2, ID_B, data)])
    key = RawFrameKey(2, ID_B, True, True)
    _, payloads, lengths = read_blf(path).store.frames(key)
    assert list(lengths) == [20]
    assert payloads[0].tolist() == list(range(20))


def test_can_fd_object_carrying_a_classical_frame(tmp_path: Path):
    path = write_blf(tmp_path / "a.blf", [can_fd_message(1.0, 1, ID_A, b"\x09\x08", edl=False)])
    store = read_blf(path).store
    assert store.keys() == [RawFrameKey(1, ID_A, True, False)]
    assert store.frames(store.keys()[0])[1].tolist() == [[9, 8]]


def test_can_fd_message_64(tmp_path: Path):
    data = bytes(range(64))
    path = write_blf(tmp_path / "a.blf", [can_fd_message_64(1.0, 3, ID_B, data)])
    _, payloads, lengths = read_blf(path).store.frames(RawFrameKey(3, ID_B, True, True))
    assert list(lengths) == [64]
    assert payloads[0].tolist() == list(range(64))


def test_can_fd_message_64_valid_bytes_beyond_data_field(tmp_path: Path):
    path = write_blf(tmp_path / "a.blf", [can_fd_message_64(1.0, 1, ID_B, b"\x01\x02", valid=12)])
    _, payloads, lengths = read_blf(path).store.frames(RawFrameKey(1, ID_B, True, True))
    assert list(lengths) == [2]
    assert payloads[0].tolist() == [1, 2]


# -- other objects --------------------------------------------------------------


@pytest.mark.requirement("REQ-BUS-012")
def test_other_bus_frames_are_counted_by_family(tmp_path: Path):
    path = write_blf(tmp_path / "a.blf", _frames(2) + [
        raw_object(11), raw_object(57), raw_object(29), raw_object(71), raw_object(120),
    ])
    rec = read_blf(path)
    assert rec.skipped_by_bus == {"LIN": 2, "FlexRay": 1, "Ethernet": 2}
    assert rec.store.total_frames() == 2


@pytest.mark.requirement("REQ-BUS-013")
def test_statistics_and_unknown_objects_are_skipped_silently(tmp_path: Path):
    path = write_blf(tmp_path / "a.blf", [
        raw_object(4), raw_object(31), raw_object(999), raw_object(128, header_version=3),
    ] + _frames(3))
    rec = read_blf(path)
    assert rec.store.total_frames() == 3
    assert rec.skipped_by_bus == {}
    assert rec.damage is None


@pytest.mark.requirement("REQ-BUS-102")
def test_only_source_0_text_objects_become_annotations(tmp_path: Path):
    path = write_blf(tmp_path / "a.blf", [
        app_text("D:\\dbc\\powertrain.dbc", source=1),
        app_text("<?xml version='1.0'?><general/>", source=2),
        app_text("Hill climb, run 3", source=0),
        app_text("Comment", source=0, utf16=True),
    ] + _frames(1))
    assert read_blf(path).annotations == ["Hill climb, run 3", "Comment"]


def test_first_and_last_frame(tmp_path: Path):
    path = write_blf(tmp_path / "a.blf", _frames(3, start=5.0) + _frames(2, channel=2, start=9.0))
    rec = read_blf(path)
    assert rec.first_frame_s == pytest.approx(5.0)
    assert rec.last_frame_s == pytest.approx(9.01)


# -- errors, damage, cancel ---------------------------------------------------


@pytest.mark.requirement("REQ-BUS-111")
def test_not_a_blf_file_raises_blf_read_error(tmp_path: Path):
    path = tmp_path / "x.blf"
    path.write_bytes(b"MDF     " + b"\0" * 300)
    with pytest.raises(BlfReadError):
        read_blf(path)


@pytest.mark.requirement("REQ-BUS-111")
def test_too_short_file_raises_blf_read_error(tmp_path: Path):
    path = tmp_path / "x.blf"
    path.write_bytes(b"LOGG")
    with pytest.raises(BlfReadError):
        read_blf(path)


def test_missing_file_raises_blf_read_error_which_is_an_mdf_load_error(tmp_path: Path):
    with pytest.raises(MdfLoadError):
        read_blf(tmp_path / "missing.blf")


def _container_starts(raw: bytes, header_size: int = 144) -> list[int]:
    """Byte offsets of the top-level containers, walked independently of the reader."""
    starts, pos = [], header_size
    while pos + 16 <= len(raw):
        starts.append(pos)
        obj_size = int.from_bytes(raw[pos + 8:pos + 12], "little")
        pos += obj_size + obj_size % 4
    return starts


@pytest.mark.requirement("REQ-BUS-112")
def test_truncated_file_keeps_frames_read_before_the_damage(tmp_path: Path):
    path = write_blf(tmp_path / "a.blf", _frames(400), container_size=512)
    raw = path.read_bytes()
    starts = _container_starts(raw)
    # Cut partway into a container in the second half, never on a boundary
    # (where the cut falls must not depend on how well zlib compresses).
    cut = starts[len(starts) * 2 // 3] + 40
    path.write_bytes(raw[:cut])
    rec = read_blf(path)
    assert rec.damage is not None
    assert "damaged" in rec.damage
    assert 0 < rec.store.total_frames() < 400


@pytest.mark.requirement("REQ-BUS-112")
def test_file_cut_exactly_between_containers_is_reported_as_damaged(tmp_path: Path):
    path = write_blf(tmp_path / "a.blf", _frames(400), container_size=512)
    raw = path.read_bytes()
    starts = _container_starts(raw)
    path.write_bytes(raw[:starts[len(starts) * 2 // 3]])
    rec = read_blf(path)
    assert rec.damage is not None
    assert "damaged" in rec.damage
    assert "shorter than its header records" in rec.damage
    assert 0 < rec.store.total_frames() < 400
    assert f"{rec.store.total_frames():,} frames were read" in rec.damage


@pytest.mark.requirement("REQ-BUS-112")
def test_fewer_objects_than_the_header_records_is_reported_as_damaged(tmp_path: Path):
    path = write_blf(tmp_path / "a.blf", _frames(400), container_size=512, object_count=450)
    rec = read_blf(path)
    assert rec.damage is not None
    assert "450 objects" in rec.damage
    assert "only 400 were found" in rec.damage
    assert rec.store.total_frames() == 400


def test_more_objects_than_the_header_records_is_not_damage(tmp_path: Path):
    # Real Vector files hold a few objects their header doesn't count.
    path = write_blf(tmp_path / "a.blf", _frames(400), container_size=512, object_count=393)
    rec = read_blf(path)
    assert rec.damage is None
    assert rec.store.total_frames() == 400


def test_header_object_count_includes_skipped_and_text_objects(tmp_path: Path):
    objects = _frames(10) + [raw_object(11), app_text("note")]
    path = write_blf(tmp_path / "a.blf", objects, container_size=128)
    rec = read_blf(path)
    assert rec.damage is None


def test_unfinalized_file_with_zero_header_counts_is_not_checked(tmp_path: Path):
    # A logger that never closed the file leaves size and count at 0.
    path = write_blf(tmp_path / "a.blf", _frames(400), container_size=512,
                     object_count=0, file_size=0)
    raw = path.read_bytes()
    path.write_bytes(raw[:_container_starts(raw)[3]])
    rec = read_blf(path)
    assert rec.damage is None
    assert 0 < rec.store.total_frames() < 400


@pytest.mark.requirement("REQ-BUS-112")
def test_corrupt_compressed_block_keeps_frames_read_before_it(tmp_path: Path):
    path = write_blf(tmp_path / "a.blf", _frames(400), container_size=512)
    raw = bytearray(path.read_bytes())
    # Corrupt the zlib stream of a container near the end of the file.
    start = raw.rfind(b"LOBJ")
    for i in range(start + 40, min(start + 80, len(raw))):
        raw[i] ^= 0xFF
    path.write_bytes(bytes(raw))
    rec = read_blf(path)
    assert rec.damage is not None
    assert 0 < rec.store.total_frames() < 400


def test_progress_is_reported_up_to_the_file_size(tmp_path: Path):
    path = write_blf(tmp_path / "a.blf", _frames(300), container_size=256)
    calls: list[tuple[int, int]] = []
    read_blf(path, progress=lambda done, total: calls.append((done, total)))
    assert len(calls) > 1
    assert calls[-1][0] == calls[-1][1] == path.stat().st_size


def test_cancel_raises_blf_read_cancelled_which_is_not_a_load_error(tmp_path: Path):
    path = write_blf(tmp_path / "a.blf", _frames(300), container_size=256)
    polls = []

    def is_cancelled() -> bool:
        polls.append(1)
        return len(polls) > 2

    with pytest.raises(BlfReadCancelled) as info:
        read_blf(path, is_cancelled=is_cancelled)
    assert not isinstance(info.value, MdfLoadError)


# -- memory -------------------------------------------------------------------


@pytest.mark.requirement("REQ-BUS-120")
@pytest.mark.requirement("REQ-NFR-061")
def test_frame_store_memory_per_classical_frame(tmp_path: Path):
    path = write_blf(tmp_path / "a.blf", _frames(2000) + _frames(1000, can_id=ID_B))
    store = read_blf(path).store
    assert store.nbytes() / store.total_frames() <= 32
    # Payload width is trimmed to the longest frame seen per key.
    for key in store.keys():
        assert store.frames(key)[1].shape[1] == 8
    assert all(np.all(np.diff(store.frames(k)[0]) >= 0) for k in store.keys())


# -- J1939 transport protocol (#203) --------------------------------------------


@pytest.mark.requirement("REQ-BUS-160")
def test_transport_protocol_transfers_are_reassembled_after_reading(tmp_path: Path):
    data = bytes(range(20))
    objects = _frames(5) + frames_to_objects(bam_transfer(10.0, 1, 0x21, 0xFECA, data))
    rec = read_blf(write_blf(tmp_path / "a.blf", objects))
    assert (rec.transport.completed, rec.transport.incomplete) == (1, 0)
    (key,) = rec.transport.store.keys()
    assert key.transport
    # The raw store keeps the TP frames themselves; the decode store has both.
    assert not any(k.transport for k in rec.store.keys())
    assert rec.store.total_frames() == 5 + 4
    assert rec.decode_store.total_frames() == 5 + 4 + 1
    assert set(rec.decode_store.keys()) == set(rec.store.keys()) | {key}
    _ts, payloads, lengths = rec.decode_store.frames(key)
    assert bytes(payloads[0, :lengths[0]]) == data


@pytest.mark.requirement("REQ-BUS-110")
def test_a_reassembly_failure_still_opens_the_file(tmp_path: Path, monkeypatch):
    from mdf_viewer.model import j1939_tp

    def boom(*_args, **_kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(j1939_tp, "reassemble", boom)
    objects = _frames(5) + frames_to_objects(bam_transfer(10.0, 1, 0x21, 0xFECA, bytes(20)))
    rec = read_blf(write_blf(tmp_path / "a.blf", objects))
    assert rec.store.total_frames() == 9
    assert rec.transport.completed == 0 and rec.transport.store.keys() == []


def test_close_releases_raw_and_reassembled_frames(tmp_path: Path):
    objects = frames_to_objects(bam_transfer(10.0, 1, 0x21, 0xFECA, bytes(20)))
    rec = read_blf(write_blf(tmp_path / "a.blf", objects))
    rec.close()
    rec.close()
    assert rec.store.keys() == [] and rec.transport.store.keys() == []
