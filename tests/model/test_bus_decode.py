"""Tests for model/bus_decode.py (#199 M3)."""

from __future__ import annotations

import io
from pathlib import Path

import numpy as np
import pytest

from mdf_viewer.model.bus_database import BusSignal, load_dbc
from mdf_viewer.model.bus_decode import (
    decode_signal,
    j1939_max_valid,
    merged_frames,
    physical_values,
    raw_values,
)
from mdf_viewer.model.bus_frames import InMemoryFrameStore, RawFrameKey

from tests.model.dbc_text import message, write_dbc

# Every layout class: Intel/Motorola, aligned/unaligned, signed, float,
# byte-crossing, a full 64-bit field and lengths of 1 bit.
LAYOUTS = [
    'SG_ I1 : 0|1@1+ (1,0) [0|0] "" ECU',
    'SG_ I7u : 3|7@1+ (1,0) [0|0] "" ECU',
    'SG_ I12s : 13|12@1- (0.5,-3) [0|0] "" ECU',
    'SG_ I16 : 24|16@1+ (0.125,0) [0|0] "" ECU',
    'SG_ I33s : 29|33@1- (1,0) [0|0] "" ECU',
    'SG_ M1 : 7|1@0+ (1,0) [0|0] "" ECU',
    'SG_ M9 : 5|9@0+ (2,1) [0|0] "" ECU',
    'SG_ M16s : 23|16@0- (1,0) [0|0] "" ECU',
    'SG_ M20 : 44|20@0+ (1,0) [0|0] "" ECU',
]


def _canmatrix_frame(path: Path):
    from canmatrix.formats import dbc
    with open(path, "rb") as f:
        return dbc.load(f).frames[0]


@pytest.mark.requirement("REQ-BUS-080")
def test_matches_canmatrix_on_random_payloads(tmp_path: Path):
    path = write_dbc(tmp_path / "a.dbc", message("All", 0x100, LAYOUTS, extended=False))
    ours = {s.name: s for s in load_dbc(path).messages[0].signals}
    frame = _canmatrix_frame(path)
    rng = np.random.default_rng(1234)
    payloads = rng.integers(0, 256, size=(500, 8), dtype=np.uint8)
    lengths = np.full(500, 8, np.uint8)
    for name, signal in ours.items():
        raw, keep = raw_values(payloads, lengths, signal)
        values, _ = physical_values(raw, signal, j1939=False)
        assert keep.all()
        expected = [float(frame.unpack(bytes(row))[name].phys_value) for row in payloads]
        np.testing.assert_allclose(values, expected, err_msg=name)


@pytest.mark.parametrize("layout", [
    'SG_ F32 : 8|32@1- (1,0) [0|0] "" ECU',
    'SG_ F64 : 0|64@1- (1,0) [0|0] "" ECU',
])
def test_ieee_float_signals(tmp_path: Path, layout: str):
    float_def = "SIG_VALTYPE_ 256 {name} : {kind};\n"
    name = layout.split()[1]
    kind = 1 if name == "F32" else 2
    path = write_dbc(tmp_path / "a.dbc", message("F", 0x100, [layout], extended=False),
                     trailer=float_def.format(name=name, kind=kind))
    signal = load_dbc(path).messages[0].signals[0]
    assert signal.is_float
    payload = bytearray(8)
    if name == "F32":
        payload[1:5] = np.float32(-12.5).tobytes()
    else:
        payload[:] = np.float64(3.25).tobytes()
    raw, _ = raw_values(np.array([payload], np.uint8), np.array([8], np.uint8), signal)
    values, invalid = physical_values(raw, signal, j1939=True)
    assert values[0] == (-12.5 if name == "F32" else 3.25)
    assert invalid == 0  # J1939 never marks float signals (REQ-BUS-092)


def _sig(**kw) -> BusSignal:
    base = dict(name="S", start_bit=0, length=8, little_endian=True, signed=False,
                is_float=False, factor=1.0, offset=0.0)
    base.update(kw)
    return BusSignal(**base)


@pytest.mark.requirement("REQ-BUS-089")
def test_frames_too_short_for_the_signal_give_no_sample():
    payloads = np.array([[1, 2, 3, 4], [5, 6, 0, 0], [7, 8, 9, 10]], np.uint8)
    lengths = np.array([4, 2, 4], np.uint8)
    ts = np.array([0.0, 1.0, 2.0])
    t, v, _ = decode_signal(ts, payloads, lengths, _sig(start_bit=16, length=8), j1939=False)
    np.testing.assert_array_equal(t, [0.0, 2.0])
    np.testing.assert_array_equal(v, [3.0, 9.0])


def test_signal_beyond_every_payload_decodes_to_nothing():
    payloads = np.zeros((3, 2), np.uint8)
    t, v, _ = decode_signal(np.arange(3.0), payloads, np.full(3, 2, np.uint8), _sig(start_bit=24), j1939=False)
    assert len(t) == len(v) == 0


@pytest.mark.requirement("REQ-BUS-095")
def test_j1939_frames_too_short_for_the_signal_give_an_invalid_sample():
    payloads = np.array([[1, 2, 3, 4], [5, 6, 0, 0], [7, 8, 0xFF, 10]], np.uint8)
    lengths = np.array([4, 2, 4], np.uint8)
    ts = np.array([0.0, 1.0, 2.0])
    t, v, invalid = decode_signal(ts, payloads, lengths, _sig(start_bit=16, length=8), j1939=True)
    np.testing.assert_array_equal(t, [0.0, 1.0, 2.0])
    assert v[0] == 3.0 and np.isnan(v[1]) and np.isnan(v[2])
    assert invalid == 2  # one too short, one J1939 "not available"


@pytest.mark.requirement("REQ-BUS-095")
def test_j1939_signal_beyond_every_payload_is_all_invalid():
    payloads = np.zeros((3, 2), np.uint8)
    t, v, invalid = decode_signal(np.arange(3.0), payloads, np.full(3, 2, np.uint8),
                                  _sig(start_bit=24), j1939=True)
    np.testing.assert_array_equal(t, [0.0, 1.0, 2.0])
    assert np.isnan(v).all() and invalid == 3


@pytest.mark.requirement("REQ-BUS-095")
def test_j1939_float_signal_too_short_is_invalid():
    signal = _sig(start_bit=0, length=32, is_float=True)
    payloads = np.zeros((2, 4), np.uint8)
    payloads[0] = np.frombuffer(np.float32(1.5).tobytes(), np.uint8)
    t, v, invalid = decode_signal(np.arange(2.0), payloads, np.array([4, 2], np.uint8), signal,
                                  j1939=True)
    assert v[0] == 1.5 and np.isnan(v[1]) and invalid == 1 and len(t) == 2


@pytest.mark.requirement("REQ-BUS-095")
def test_j1939_multiplexer_too_short_still_selects_nothing():
    mux = _sig(name="Sel", start_bit=16, length=8, is_multiplexer=True)
    signal = _sig(name="B", start_bit=0, multiplexer="Sel", mux_ranges=((1, 1),))
    payloads = np.array([[10, 0, 1], [11, 0, 0]], np.uint8)
    t, v, _ = decode_signal(np.arange(2.0), payloads, np.array([3, 2], np.uint8), signal,
                            j1939=True, multiplexer=mux)
    np.testing.assert_array_equal(t, [0.0])
    np.testing.assert_array_equal(v, [10.0])


def test_unaligned_signal_spanning_nine_bytes():
    signal = _sig(start_bit=4, length=64)
    payload = np.zeros((1, 9), np.uint8)
    payload[0, :] = 0xFF
    raw, keep = raw_values(payload, np.array([9], np.uint8), signal)
    assert keep.all() and int(raw[0]) == 0xFFFFFFFFFFFFFFFF


@pytest.mark.requirement("REQ-BUS-090")
@pytest.mark.requirement("REQ-BUS-091")
def test_j1939_invalid_values_become_nan_and_are_counted():
    signal = _sig(length=8, factor=0.5)
    raw = np.array([0, 0xFA, 0xFB, 0xFE, 0xFF], np.uint64)
    values, invalid = physical_values(raw, signal, j1939=True)
    np.testing.assert_array_equal(values[:2], [0.0, 125.0])
    assert np.isnan(values[2:]).all()
    assert invalid == 3


@pytest.mark.requirement("REQ-BUS-091")
def test_j1939_check_uses_unsigned_raw_value_for_signed_signals():
    signal = _sig(length=8, signed=True)
    values, invalid = physical_values(np.array([0x7F, 0xFA, 0xFF], np.uint64), signal, j1939=True)
    assert values[0] == 127.0 and values[1] == -6.0 and np.isnan(values[2]) and invalid == 1


@pytest.mark.requirement("REQ-BUS-093")
def test_non_j1939_messages_keep_all_raw_values():
    values, invalid = physical_values(np.array([0xFF], np.uint64), _sig(), j1939=False)
    assert values[0] == 255.0 and invalid == 0


@pytest.mark.requirement("REQ-BUS-094")
@pytest.mark.parametrize("length, max_valid", [
    (1, 0xA), (2, 0xA), (3, 0xA), (4, 0xA), (5, 0xFA), (8, 0xFA),
    (12, 0xFAF), (16, 0xFAFF), (32, 0xFAFFFFFF), (64, 0xFFFFFFFFFFFFFFFF),
])
def test_j1939_limit_classes(length: int, max_valid: int):
    assert j1939_max_valid(length) == max_valid


@pytest.mark.requirement("REQ-BUS-094")
def test_two_bit_status_fields_keep_all_four_values():
    values, invalid = physical_values(np.array([0, 1, 2, 3], np.uint64), _sig(length=2), j1939=True)
    assert invalid == 0 and not np.isnan(values).any()


@pytest.mark.requirement("REQ-BUS-071")
@pytest.mark.requirement("REQ-BUS-073")
def test_multiplexed_signal_keeps_only_selected_frames():
    mux = _sig(name="Sel", length=8, is_multiplexer=True)
    signal = _sig(name="B", start_bit=8, multiplexer="Sel", mux_ranges=((1, 3), (7, 7)))
    payloads = np.array([[0, 10], [1, 11], [3, 13], [4, 14], [7, 17]], np.uint8)
    t, v, _ = decode_signal(np.arange(5.0), payloads, np.full(5, 2, np.uint8), signal,
                            j1939=False, multiplexer=mux)
    np.testing.assert_array_equal(t, [1.0, 2.0, 4.0])
    np.testing.assert_array_equal(v, [11.0, 13.0, 17.0])


@pytest.mark.requirement("REQ-BUS-060")
def test_group_from_several_keys_is_merged_in_time_order():
    a = RawFrameKey(1, 0x0CF00400, True, False)
    b = RawFrameKey(1, 0x18F00400, True, False)
    store = InMemoryFrameStore({
        a: (np.array([0.0, 2.0]), np.array([[1, 0], [3, 0]], np.uint8), np.array([2, 2], np.uint8)),
        b: (np.array([1.0]), np.array([[2]], np.uint8), np.array([1], np.uint8)),
    })
    ts, payloads, lengths = merged_frames(store, [a, b])
    np.testing.assert_array_equal(ts, [0.0, 1.0, 2.0])
    np.testing.assert_array_equal(payloads[:, 0], [1, 2, 3])
    np.testing.assert_array_equal(lengths, [2, 1, 2])
