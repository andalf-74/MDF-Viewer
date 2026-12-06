"""Tests for view/bus_database_dialog.py (#199 M6)."""

from __future__ import annotations

from pathlib import Path

import pytest
from PyQt6.QtWidgets import QDialogButtonBox
from pytestqt.qtbot import QtBot

from mdf_viewer.model.blf_reader import read_blf
from mdf_viewer.view.bus_database_dialog import ALL_CHANNELS, BusDatabaseDialog

from tests.view.bus_fixtures import body_dbc, gear_dbc, recording


@pytest.fixture
def rec(tmp_path: Path):
    return read_blf(recording(tmp_path / "drive.blf"))


def _dialog(qtbot: QtBot, rec, databases, **kwargs) -> BusDatabaseDialog:
    d = BusDatabaseDialog(rec, databases, **kwargs)
    qtbot.addWidget(d)
    return d


def _ok(d: BusDatabaseDialog):
    return d._button_box.button(QDialogButtonBox.StandardButton.Ok)


@pytest.mark.requirement("REQ-BUS-030")
@pytest.mark.requirement("REQ-BUS-031")
def test_rows_offer_all_channels_plus_recorded_channels(qtbot, rec, tmp_path):
    body = str(body_dbc(tmp_path / "body.dbc"))
    d = _dialog(qtbot, rec, [(body, None)])
    assert d.databases() == [(body, None)]
    combo = d._table.cellWidget(0, 1)
    assert [combo.itemText(i) for i in range(combo.count())] == [ALL_CHANNELS, "CAN1", "CAN2"]
    assert combo.currentText() == ALL_CHANNELS


def test_remembered_channel_missing_from_recording_is_kept(qtbot, rec, tmp_path):
    body = str(body_dbc(tmp_path / "body.dbc"))
    d = _dialog(qtbot, rec, [(body, 7)])
    assert d.databases() == [(body, 7)]


@pytest.mark.requirement("REQ-BUS-030")
def test_add_remove_and_reorder(qtbot, rec, tmp_path):
    body = str(body_dbc(tmp_path / "body.dbc"))
    gear = str(gear_dbc(tmp_path / "gear.dbc"))
    d = _dialog(qtbot, rec, [(body, None)])
    d.add_databases([gear, body])  # duplicate body skipped
    assert [p for p, _ in d.databases()] == [body, gear]
    d._table.cellWidget(1, 1).setCurrentIndex(2)  # gear -> CAN2
    d._table.selectRow(1)
    d._move(-1)
    assert d.databases() == [(gear, 2), (body, None)]
    d._table.selectRow(1)
    d._on_remove()
    assert d.databases() == [(gear, 2)]


def test_open_disabled_while_list_is_empty(qtbot, rec, tmp_path):
    d = _dialog(qtbot, rec, [])
    assert not _ok(d).isEnabled()
    d.add_databases([str(body_dbc(tmp_path / "body.dbc"))])
    assert _ok(d).isEnabled()


@pytest.mark.requirement("REQ-BUS-032")
@pytest.mark.requirement("REQ-BUS-165")
def test_preview_counts_tp_frames_through_reassembled_messages(qtbot, tmp_path):
    from tests.model.blf_writer import bam_transfer, frames_to_objects, write_blf
    from tests.model.dbc_text import message, write_dbc

    blf = write_blf(tmp_path / "tp.blf", frames_to_objects(
        bam_transfer(0.0, 1, 0x21, 0xFECA, bytes(20))))
    dm1 = write_dbc(tmp_path / "dm1.dbc",
                    message("DM1", 0x18FECA21, ['SG_ Lamp : 0|8@1+ (1,0) [0|0] "" ECU']),
                    j1939_ids=[("DM1", 0x18FECA21)])
    d = _dialog(qtbot, read_blf(blf), [(str(dm1), None)])
    # Only the reassembled message matches; its 4 TP frames count as decoded.
    assert "100.0%" in d.preview_text() and "(4 of 4)" in d.preview_text()


@pytest.mark.requirement("REQ-BUS-032")
def test_preview_updates_with_list_and_channel(qtbot, rec, tmp_path):
    body = str(body_dbc(tmp_path / "body.dbc"))
    d = _dialog(qtbot, rec, [(body, None)])
    assert "75.0%" in d.preview_text() and "(3 of 4)" in d.preview_text()
    d.add_databases([str(gear_dbc(tmp_path / "gear.dbc"))])
    assert "100.0%" in d.preview_text()
    d._table.cellWidget(0, 1).setCurrentIndex(2)  # body -> CAN2, where it matches nothing
    assert "25.0%" in d.preview_text()


@pytest.mark.requirement("REQ-BUS-113")
def test_unparseable_dbc_is_named_in_preview(qtbot, rec, tmp_path):
    bad = tmp_path / "broken.dbc"
    bad.write_bytes(b"\x00\x01binary")
    d = _dialog(qtbot, rec, [(str(bad), None)])
    assert "broken.dbc" in d.preview_text()


@pytest.mark.requirement("REQ-BUS-035")
def test_missing_remembered_files_are_named(qtbot, rec):
    d = _dialog(qtbot, rec, [], missing=["/gone/old.dbc"])
    assert not d._missing_label.isHidden()
    assert "old.dbc" in d._missing_label.text()


@pytest.mark.requirement("REQ-BUS-113")
def test_error_from_a_failed_attempt_is_shown(qtbot, rec):
    d = _dialog(qtbot, rec, [], error="The selected databases decode none of the frames.")
    assert not d._error_label.isHidden()
    assert "decode none" in d._error_label.text()


@pytest.mark.requirement("REQ-BUS-038")
def test_use_for_all_only_when_offered(qtbot, rec, tmp_path):
    body = str(body_dbc(tmp_path / "body.dbc"))
    plain = _dialog(qtbot, rec, [(body, None)])
    plain._use_for_all.setChecked(True)
    assert plain.use_for_all() is False
    offered = _dialog(qtbot, rec, [(body, None)], offer_use_for_all=True)
    assert offered.use_for_all() is False
    offered._use_for_all.setChecked(True)
    assert offered.use_for_all() is True
