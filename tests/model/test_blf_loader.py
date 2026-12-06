"""Tests for model/blf_loader.py (#199 M3)."""

from __future__ import annotations

import glob
import struct
from pathlib import Path

import numpy as np
import pytest

from mdf_viewer.errors import DbcLoadError, MdfLoadError, NoFramesMatchedError
from mdf_viewer.model.blf_loader import BlfLoader
from mdf_viewer.model.blf_reader import read_blf
from mdf_viewer.model.measurement_loader import MeasurementLoader

from tests.model.blf_writer import app_text, can_message, raw_object, write_blf
from tests.model.dbc_text import dbc_id, message, write_dbc

EEC1 = 0x0CF00400       # J1939, PGN 0xF004, SA 0x00
EEC1_SA03 = 0x0CF00403
BODY = 0x123            # standard ID, not J1939


def _eec1_payload(rpm: float, torque_mode: int = 1) -> bytes:
    raw = round(rpm / 0.125)
    return bytes([torque_mode, 0, 0]) + struct.pack("<H", raw) + b"\xff\xff\xff"


def _dbc(tmp_path: Path, name: str = "trucks.dbc") -> Path:
    body = message("EEC1", EEC1, [
        'SG_ EngSpeed : 24|16@1+ (0.125,0) [0|8031.875] "rpm" ECU',
        'SG_ EngTrqMode : 0|4@1+ (1,0) [0|15] "" ECU',
    ]) + message("Body", BODY, [
        'SG_ Sel M : 0|8@1+ (1,0) [0|0] "" ECU',
        'SG_ DoorA m0 : 8|8@1- (1,0) [0|0] "" ECU',
        'SG_ DoorB m1 : 8|8@1+ (1,0) [0|0] "" ECU',
        'SG_ NeverSent m9 : 8|8@1+ (1,0) [0|0] "" ECU',
    ], extended=False, size=2)
    i = dbc_id(EEC1)
    trailer = (
        f'CM_ BO_ {i} "Electronic Engine Controller 1";\n'
        f'CM_ SG_ {i} EngSpeed "Engine speed";\n'
        'BA_DEF_ SG_ "SPN" INT 0 524287;\n'
        f'BA_ "SPN" SG_ {i} EngSpeed 190;\n'
        f'VAL_ {i} EngTrqMode 0 "Low idle" 1 "Accelerator pedal" ;\n'
    )
    return write_dbc(tmp_path / name, body, j1939_ids=[("EEC1", EEC1)], trailer=trailer)


def _blf(tmp_path: Path) -> Path:
    objects = [
        app_text("Test drive"),
        app_text("C:\\dbc\\trucks.dbc", source=1),
        can_message(1.00, 2, EEC1, _eec1_payload(800)),
        can_message(1.01, 1, BODY, bytes([0, 0xFE]), extended=False),
        can_message(1.02, 2, EEC1, _eec1_payload(820)),
        can_message(1.03, 1, BODY, bytes([1, 7]), extended=False),
        can_message(1.04, 2, EEC1, bytes([1, 0, 0, 0xFF, 0xFF, 0, 0, 0])),  # EngSpeed "not available"
        can_message(1.05, 2, EEC1_SA03, _eec1_payload(1500)),
        can_message(1.06, 1, 0x7FF, b"\0", extended=False),  # unmatched
        can_message(1.07, 2, EEC1, _eec1_payload(840)),
        raw_object(11),  # a LIN frame, skipped
    ]
    return write_blf(tmp_path / "drive.blf", objects)


@pytest.fixture
def loader(tmp_path: Path) -> BlfLoader:
    return BlfLoader.build(read_blf(_blf(tmp_path)), [(_dbc(tmp_path), None)])


def _load(loader: BlfLoader, group: str, signal: str):
    meta = next(m for m in loader.find_signal_by_name(signal) if m.group_name == group)
    return loader.load_signal(meta.group_index, meta.channel_index)


# -- protocol and construction ------------------------------------------------


def test_satisfies_measurement_loader_protocol(loader: BlfLoader):
    assert isinstance(loader, MeasurementLoader)
    assert loader.is_open
    assert loader.path.name == "drive.blf"


@pytest.mark.requirement("REQ-BUS-113")
def test_build_with_unparseable_dbc_raises_dbc_load_error(tmp_path: Path):
    bad = tmp_path / "bad.dbc"
    bad.write_bytes(b"\x00\x01binary")
    with pytest.raises(DbcLoadError, match="bad.dbc"):
        BlfLoader.build(read_blf(_blf(tmp_path)), [(bad, None)])


@pytest.mark.requirement("REQ-BUS-115")
def test_build_matching_nothing_raises(tmp_path: Path):
    other = write_dbc(tmp_path / "other.dbc", message("X", 0x555, ['SG_ V : 0|8@1+ (1,0) [0|0] "" ECU'],
                                                      extended=False))
    with pytest.raises(NoFramesMatchedError, match="drive.blf"):
        BlfLoader.build(read_blf(_blf(tmp_path)), [(other, None)])
    with pytest.raises(NoFramesMatchedError):
        BlfLoader.build(read_blf(_blf(tmp_path)), [])


def test_closed_loader_refuses_access(loader: BlfLoader):
    loader.close()
    loader.close()  # idempotent
    assert not loader.is_open
    assert loader.find_signal_by_name("EngSpeed") == []
    with pytest.raises(MdfLoadError):
        loader.channel_tree()
    with pytest.raises(MdfLoadError):
        loader.load_signal(0, 0)


def test_bad_indices_raise_mdf_load_error(loader: BlfLoader):
    for gi, ci in [(99, 0), (0, 99), (-1, 0), (0, -1)]:
        with pytest.raises(MdfLoadError):
            loader.load_signal(gi, ci)


# -- groups and names -----------------------------------------------------------


@pytest.mark.requirement("REQ-BUS-060")
@pytest.mark.requirement("REQ-BUS-061")
@pytest.mark.requirement("REQ-BUS-063")
def test_channel_tree_groups_and_names(loader: BlfLoader):
    tree = loader.channel_tree()
    assert [g.name for g in tree] == ["CAN1 · Body", "CAN2 · EEC1 · SA 0x00", "CAN2 · EEC1 · SA 0x03"]
    assert [g.index for g in tree] == [0, 1, 2]
    assert [c.name for c in tree[1].channels] == ["EngSpeed", "EngTrqMode"]
    assert {m.group_name for m in loader.find_signal_by_name("EngSpeed")} == {
        "CAN2 · EEC1 · SA 0x00", "CAN2 · EEC1 · SA 0x03"}


@pytest.mark.requirement("REQ-BUS-072")
def test_multiplexed_signal_never_selected_is_not_listed(loader: BlfLoader):
    names = [c.name for c in loader.channel_tree()[0].channels]
    assert names == ["Sel", "DoorA", "DoorB"]


# -- values and metadata --------------------------------------------------------


@pytest.mark.requirement("REQ-BUS-080")
@pytest.mark.requirement("REQ-BUS-081")
@pytest.mark.requirement("REQ-BUS-091")
def test_samples_are_physical_with_invalid_as_nan(loader: BlfLoader):
    data, meta = _load(loader, "CAN2 · EEC1 · SA 0x00", "EngSpeed")
    np.testing.assert_allclose(data.timestamps, [1.00, 1.02, 1.04, 1.07])
    np.testing.assert_array_equal(data.samples[[0, 1, 3]], [800.0, 820.0, 840.0])
    assert np.isnan(data.samples[2])


@pytest.mark.requirement("REQ-BUS-082")
@pytest.mark.requirement("REQ-BUS-083")
@pytest.mark.requirement("REQ-BUS-084")
@pytest.mark.requirement("REQ-BUS-085")
@pytest.mark.requirement("REQ-BUS-086")
@pytest.mark.requirement("REQ-BUS-087")
@pytest.mark.requirement("REQ-BUS-088")
@pytest.mark.requirement("REQ-BUS-093")
def test_signal_metadata(loader: BlfLoader):
    _, speed = _load(loader, "CAN2 · EEC1 · SA 0x00", "EngSpeed")
    assert speed.unit == "rpm"
    assert speed.comment == "Engine speed"
    assert speed.data_type == "unsigned 16-bit, factor 0.125, offset 0"
    assert speed.is_integer is False
    assert (speed.min_value, speed.max_value) == (800.0, 840.0)  # NaN ignored
    assert speed.sample_count == 4
    assert speed.extra == {"Invalid samples": "1", "DBC minimum": "0", "DBC maximum": "8031.875",
                           "SPN": "190", "PGN": "61444 (0x0F004)"}

    _, mode = _load(loader, "CAN2 · EEC1 · SA 0x00", "EngTrqMode")
    assert mode.comment == "Electronic Engine Controller 1"  # falls back to the message comment
    assert mode.enum_map == {0: "Low idle", 1: "Accelerator pedal"}
    assert mode.is_integer is True
    assert "Invalid samples" not in mode.extra


def test_all_invalid_signal_has_no_min_or_max(tmp_path: Path):
    blf = write_blf(tmp_path / "x.blf", [can_message(0.1, 2, EEC1, b"\0\0\0\xff\xff\0\0\0")])
    loader = BlfLoader.build(read_blf(blf), [(_dbc(tmp_path), None)])
    data, meta = _load(loader, "CAN2 · EEC1 · SA 0x00", "EngSpeed")
    assert np.isnan(data.samples).all()
    assert (meta.min_value, meta.max_value) == (None, None)


@pytest.mark.requirement("REQ-BUS-071")
def test_multiplexed_signal_has_samples_only_where_selected(loader: BlfLoader):
    data, meta = _load(loader, "CAN1 · Body", "DoorA")
    np.testing.assert_allclose(data.timestamps, [1.01])
    assert data.samples.tolist() == [-2.0]  # signed
    data, _ = _load(loader, "CAN1 · Body", "DoorB")
    assert data.samples.tolist() == [7.0]
    data, _ = _load(loader, "CAN1 · Body", "Sel")
    assert data.samples.tolist() == [0.0, 1.0]


# -- measurement information ----------------------------------------------------


@pytest.mark.requirement("REQ-BUS-100")
@pytest.mark.requirement("REQ-BUS-101")
@pytest.mark.requirement("REQ-BUS-102")
def test_measurement_info(loader: BlfLoader):
    info = loader.measurement_info()
    assert info.file_name == "drive.blf"
    assert info.mdf_version == "BLF (CANoe 17.0.0)"
    assert info.recorded_at == "2026-11-25 12:21:23"
    assert info.duration_s == pytest.approx(1.07)
    assert info.comment == "Test drive"
    assert info.extra == {
        "First frame": "1.000 s after start",
        "Frames on CAN1": "3",
        "Frames on CAN2": "5",
        "Database 1": "trucks.dbc (All channels)",
        "Unmatched CAN frames": "1 (1 distinct ID)",
        "Skipped LIN frames": "1",
    }
    assert loader.databases == [(str(_dbc_path(loader)), None)]


def _dbc_path(loader: BlfLoader) -> Path:
    return Path(loader.databases[0][0])


def test_channel_setting_is_shown_per_database(tmp_path: Path):
    loader = BlfLoader.build(read_blf(_blf(tmp_path)), [(_dbc(tmp_path), 2)])
    assert loader.measurement_info().extra["Database 1"] == "trucks.dbc (CAN2)"


# -- real example (opt-in) --------------------------------------------------------

_EXAMPLE_BLF = glob.glob(str(Path(__file__).parents[2] / "data" / "blf_example" / "*.blf"))
_EXAMPLE_DBC = sorted(
    p for p in glob.glob(str(Path(__file__).parents[2] / "data" / "blf_example" / "*.dbc"))
    if Path(p).name != "unrelated.dbc"  # a DBC matching nothing, kept there for live tests
)


@pytest.mark.skipif(not (_EXAMPLE_BLF and _EXAMPLE_DBC), reason="example recording not present")
def test_real_example_decodes_like_canmatrix():
    loader = BlfLoader.build(read_blf(_EXAMPLE_BLF[0]), [(_EXAMPLE_DBC[0], None)])
    assert len(loader.channel_tree()) == 220
    data, meta = _load(loader, "CAN2 · EEC1 · SA 0x00", "EngSpeed")
    assert meta.sample_count == 22047
    assert (meta.min_value, meta.max_value) == (851.0, 3035.5)
