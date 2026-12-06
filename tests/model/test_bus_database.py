"""Tests for model/bus_database.py (#199 M2)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from mdf_viewer.errors import DbcLoadError
from mdf_viewer.model.bus_database import j1939_pgn, load_dbc

from tests.model.dbc_text import dbc_id, message, write_dbc

EEC1 = 0x0CF00400  # J1939 PGN 0xF004 (PDU2) from source 0x00


def _eec1(path: Path, **kw) -> Path:
    body = message("EEC1", EEC1, [
        'SG_ EngSpeed : 24|16@1+ (0.125,0) [0|8031.875] "rpm" ECU',
        'SG_ EngTrqMode : 0|4@1+ (1,0) [0|15] "" ECU',
    ])
    i = dbc_id(EEC1)
    trailer = (
        f'CM_ SG_ {i} EngSpeed "Engine speed";\n'
        f'CM_ BO_ {i} "Electronic Engine Controller 1";\n'
        'BA_DEF_ SG_ "SPN" INT 0 524287;\n'
        f'BA_ "SPN" SG_ {i} EngSpeed 190;\n'
        f'VAL_ {i} EngTrqMode 0 "Low idle" 1 "Accelerator pedal" ;\n'
    )
    return write_dbc(path, body, j1939_ids=[("EEC1", EEC1)], trailer=trailer, **kw)


def test_messages_and_signals_are_converted(tmp_path: Path):
    db = load_dbc(_eec1(tmp_path / "a.dbc"))
    assert len(db.messages) == 1
    m = db.messages[0]
    assert (m.name, m.frame_id, m.extended, m.size) == ("EEC1", EEC1, True, 8)
    assert m.comment == "Electronic Engine Controller 1"
    speed = next(s for s in m.signals if s.name == "EngSpeed")
    assert (speed.start_bit, speed.length, speed.little_endian, speed.signed) == (24, 16, True, False)
    assert isinstance(speed.factor, float) and speed.factor == 0.125
    assert (speed.unit, speed.comment, speed.spn) == ("rpm", "Engine speed", 190)
    assert (speed.minimum, speed.maximum) == (0.0, 8031.875)
    mode = next(s for s in m.signals if s.name == "EngTrqMode")
    assert mode.value_table == {0: "Low idle", 1: "Accelerator pedal"}


def test_j1939_flag_pgn_and_source_address(tmp_path: Path):
    m = load_dbc(_eec1(tmp_path / "a.dbc")).messages[0]
    assert m.is_j1939
    assert m.pgn == 0xF004
    assert m.source_address == 0x00


def test_j1939_from_attribute_default(tmp_path: Path):
    body = message("EEC1", EEC1, ['SG_ EngSpeed : 24|16@1+ (0.125,0) [0|0] "rpm" ECU'])
    trailer = (
        'BA_DEF_ BO_ "VFrameFormat" ENUM "StandardCAN","ExtendedCAN","reserved","J1939PG";\n'
        'BA_DEF_DEF_ "VFrameFormat" "J1939PG";\n'
    )
    assert load_dbc(write_dbc(tmp_path / "a.dbc", body, trailer=trailer)).messages[0].is_j1939


def test_j1939_from_global_protocol_type(tmp_path: Path):
    body = message("EEC1", EEC1, ['SG_ EngSpeed : 24|16@1+ (0.125,0) [0|0] "rpm" ECU'])
    trailer = 'BA_DEF_ "ProtocolType" STRING;\nBA_ "ProtocolType" "J1939";\n'
    assert load_dbc(write_dbc(tmp_path / "a.dbc", body, trailer=trailer)).messages[0].is_j1939


def test_standard_frame_is_not_j1939(tmp_path: Path):
    body = message("Body", 0x123, ['SG_ Door : 0|1@1+ (1,0) [0|1] "" ECU'], extended=False)
    m = load_dbc(write_dbc(tmp_path / "a.dbc", body)).messages[0]
    assert (m.frame_id, m.extended, m.is_j1939, m.pgn) == (0x123, False, False, None)


def test_motorola_signal_keeps_canmatrix_start_bit(tmp_path: Path):
    body = message("M", 0x100, ['SG_ Big : 7|16@0+ (1,0) [0|0] "" ECU'], extended=False)
    s = load_dbc(write_dbc(tmp_path / "a.dbc", body)).messages[0].signals[0]
    assert s.little_endian is False
    assert s.length == 16


@pytest.mark.requirement("REQ-BUS-073")
def test_multiplexed_signals_and_value_ranges(tmp_path: Path):
    body = message("Mux", 0x200, [
        'SG_ Sel M : 0|8@1+ (1,0) [0|0] "" ECU',
        'SG_ A m0 : 8|8@1+ (1,0) [0|0] "" ECU',
        'SG_ B m1 : 8|8@1+ (1,0) [0|0] "" ECU',
    ], extended=False)
    trailer = 'SG_MUL_VAL_ 512 B Sel 1-3, 7-7;\n'
    signals = {s.name: s for s in load_dbc(write_dbc(tmp_path / "a.dbc", body, trailer=trailer)).messages[0].signals}
    assert signals["Sel"].is_multiplexer and signals["Sel"].multiplexer is None
    assert signals["A"].multiplexer == "Sel" and signals["A"].mux_ranges == ((0, 0),)
    assert signals["B"].mux_ranges == ((1, 3), (7, 7))


@pytest.mark.requirement("REQ-BUS-113")
def test_not_a_dbc_raises_dbc_load_error(tmp_path: Path):
    path = tmp_path / "x.dbc"
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(200))
    with pytest.raises(DbcLoadError, match="x.dbc"):
        load_dbc(path)


@pytest.mark.requirement("REQ-BUS-113")
def test_missing_dbc_raises_dbc_load_error(tmp_path: Path):
    with pytest.raises(DbcLoadError, match="missing.dbc"):
        load_dbc(tmp_path / "missing.dbc")


@pytest.mark.requirement("REQ-BUS-114")
def test_malformed_lines_are_skipped_and_counted(tmp_path: Path):
    body = message("Ok", 0x100, [
        'SG_ Good : 0|8@1+ (1,0) [0|0] "" ECU',
        'SG_ Bad : this is not a signal',
    ], extended=False)
    db = load_dbc(write_dbc(tmp_path / "a.dbc", body))
    assert [s.name for s in db.messages[0].signals] == ["Good"]
    assert db.malformed >= 1


def test_parse_is_cached_until_the_file_changes(tmp_path: Path):
    path = _eec1(tmp_path / "a.dbc")
    first = load_dbc(path)
    assert load_dbc(path) is first
    path.write_text(path.read_text() + "\n")
    os.utime(path, ns=(1, 1))
    assert load_dbc(path) is not first


@pytest.mark.parametrize("can_id, pgn", [
    (0x0CF00400, 0x0F004),  # PDU2: group extension kept
    (0x18FEF100, 0x0FEF1),
    (0x18EA0017, 0x0EA00),  # PDU1: destination address dropped
    (0x1CECFF00, 0x0EC00),
    (0x03F00400, 0x3F004),  # data page + extended data page kept
])
def test_j1939_pgn(can_id: int, pgn: int):
    assert j1939_pgn(can_id) == pgn
