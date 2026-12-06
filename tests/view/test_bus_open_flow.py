"""Tests for view/bus_open_flow.py (#199 M6).

The database dialog is replaced by a scripted answerer; reading and decoding
are real, against small synthetic BLF and DBC files.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from mdf_viewer.controller.app_controller import OpenRequest
from mdf_viewer.errors import BlfReadCancelled, BlfReadError
from mdf_viewer.model.blf_reader import read_blf
from mdf_viewer.settings import Settings
from mdf_viewer.view.bus_open_flow import BusOpenFlow

from tests.view.bus_fixtures import body_dbc, gear_dbc, recording, unrelated_dbc


class _Flow(BusOpenFlow):
    """A flow whose database dialog answers from a script."""

    def __init__(self, answers, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.answers = list(answers)
        self.asked = []

    def ask_databases(self, recording, databases, *, missing, error, offer_use_for_all):
        self.asked.append(dict(path=recording.path, databases=list(databases),
                               missing=list(missing), error=error,
                               offer_use_for_all=offer_use_for_all))
        answer = self.answers.pop(0)
        if answer is None:
            return None
        return (answer, False) if isinstance(answer, list) else answer


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(path=tmp_path / "settings.json")


@pytest.fixture
def files(tmp_path: Path):
    rec_dir = tmp_path / "rec"
    rec_dir.mkdir()
    dbc_dir = tmp_path / "dbc"
    dbc_dir.mkdir()
    return dict(
        blf=str(recording(rec_dir / "drive.blf")),
        blf2=str(recording(rec_dir / "drive2.blf")),
        body=str(body_dbc(dbc_dir / "body.dbc")),
        gear=str(gear_dbc(dbc_dir / "gear.dbc")),
        unrelated=str(unrelated_dbc(dbc_dir / "unrelated.dbc")),
    )


def _flow(qtbot: QtBot, answers, settings=None, **kwargs) -> _Flow:
    return _Flow(answers, settings, None, **kwargs)


# -- the basic path -------------------------------------------------------------------


@pytest.mark.requirement("REQ-BUS-020")
@pytest.mark.requirement("REQ-BUS-023")
@pytest.mark.requirement("REQ-FILE-014")
def test_blf_becomes_a_prepared_request_and_other_paths_pass_through(qtbot, files, settings):
    flow = _flow(qtbot, [[(files["body"], None)]], settings)
    mf4 = Path("/data/run.mf4")
    result = flow.prepare([mf4, files["blf"]])
    assert result[0] is mf4
    req = result[1]
    assert isinstance(req, OpenRequest) and req.path == files["blf"]
    assert req.loader.databases == [(files["body"], None)]
    assert [g.name for g in req.loader.channel_tree()] == ["CAN1 · Body"]


@pytest.mark.requirement("REQ-BUS-021")
def test_read_reports_progress_and_polls_cancel(qtbot, files):
    calls = {}

    def read(path, progress, is_cancelled):
        calls["cancel"] = is_cancelled()
        progress(50, 100)
        return read_blf(path)

    flow = _flow(qtbot, [[(files["body"], None)]], read=read)
    assert flow.prepare([files["blf"]]) is not None
    assert calls["cancel"] is False


@pytest.mark.requirement("REQ-BUS-130")
def test_confirmed_list_is_remembered(qtbot, files, settings):
    _flow(qtbot, [[(files["body"], 1)]], settings).prepare([files["blf"]])
    assert settings.bus_databases_for(files["blf"]) == [(files["body"], 1)]
    assert settings.last_bus_databases == [(files["body"], 1)]


# -- cancelling ----------------------------------------------------------------------


@pytest.mark.requirement("REQ-BUS-022")
def test_cancelled_read_cancels_the_open(qtbot, files, settings):
    def read(path, progress, is_cancelled):
        raise BlfReadCancelled(path)

    flow = _flow(qtbot, [], settings, read=read)
    assert flow.prepare([files["blf"]]) is None
    assert flow.asked == []


def test_cancel_before_reading_stops_the_read(qtbot, files):
    flow = _flow(qtbot, [])
    flow.cancel()
    assert flow.prepare([files["blf"]]) is None


@pytest.mark.requirement("REQ-BUS-033")
def test_cancelled_dialog_cancels_and_remembers_nothing(qtbot, files, settings):
    flow = _flow(qtbot, [None], settings)
    assert flow.prepare([files["blf"]]) is None
    assert settings.bus_databases_for(files["blf"]) is None


def test_cancelling_a_later_recording_closes_earlier_built_loaders(qtbot, files):
    built = []
    from mdf_viewer.model.blf_loader import BlfLoader

    def build(rec, dbs):
        loader = BlfLoader.build(rec, dbs)
        built.append(loader)
        return loader

    flow = _flow(qtbot, [[(files["body"], None)], None], build=build)
    assert flow.prepare([files["blf"], files["blf2"]]) is None
    assert len(built) == 1 and not built[0].is_open


# -- errors and retry ------------------------------------------------------------------


@pytest.mark.requirement("REQ-BUS-111")
def test_unreadable_blf_becomes_an_error_request(qtbot, tmp_path):
    bad = tmp_path / "bad.blf"
    bad.write_bytes(b"not a blf at all")
    flow = _flow(qtbot, [])
    (req,) = flow.prepare([str(bad)])
    assert req.loader is None and isinstance(req.error, BlfReadError)
    assert flow.asked == []


@pytest.mark.requirement("REQ-BUS-024")
@pytest.mark.requirement("REQ-BUS-115")
def test_zero_match_reopens_the_dialog_without_rereading(qtbot, files):
    reads = []

    def read(path, progress, is_cancelled):
        reads.append(path)
        return read_blf(path)

    flow = _flow(qtbot, [[(files["unrelated"], None)], [(files["body"], None)]], read=read)
    (req,) = flow.prepare([files["blf"]])
    assert req.loader is not None
    assert len(reads) == 1
    assert flow.asked[1]["error"] and "decode none" in flow.asked[1]["error"]
    assert flow.asked[1]["databases"] == [(files["unrelated"], None)]


@pytest.mark.requirement("REQ-BUS-113")
def test_unparseable_dbc_reopens_the_dialog_naming_it(qtbot, files, tmp_path):
    bad = tmp_path / "broken.dbc"
    bad.write_bytes(b"\x00\x01binary")
    flow = _flow(qtbot, [[(str(bad), None)], [(files["body"], None)]])
    (req,) = flow.prepare([files["blf"]])
    assert req.loader is not None
    assert "broken.dbc" in flow.asked[1]["error"]


# -- pre-fill (REQ-BUS-034-036, 140) -----------------------------------------------------


@pytest.mark.requirement("REQ-BUS-034")
def test_prefill_single_dbc_in_the_recordings_folder(qtbot, files, settings, tmp_path):
    folder_dbc = str(body_dbc(Path(files["blf"]).parent / "only.dbc"))
    settings.remember_bus_databases(files["blf"], [(files["gear"], None)])
    flow = _flow(qtbot, [None], settings)
    flow.prepare([files["blf"]])
    assert flow.asked[0]["databases"] == [(folder_dbc, None)]


@pytest.mark.requirement("REQ-BUS-034")
def test_prefill_remembered_for_this_recording_then_last(qtbot, files, settings):
    settings.remember_bus_databases(files["blf"], [(files["gear"], 2)])
    settings.remember_bus_databases("/other/x.blf", [(files["body"], None)])
    flow = _flow(qtbot, [None], settings)
    flow.prepare([files["blf"]])
    assert flow.asked[0]["databases"] == [(files["gear"], 2)]

    flow = _flow(qtbot, [None], settings)
    flow.prepare([files["blf2"]])  # nothing remembered for it: the last list
    assert flow.asked[0]["databases"] == [(files["body"], None)]


@pytest.mark.requirement("REQ-BUS-035")
def test_missing_remembered_dbc_is_left_out_and_named(qtbot, files, settings):
    gone = str(Path(files["body"]).parent / "deleted.dbc")
    settings.remember_bus_databases(files["blf"], [(gone, None), (files["gear"], None)])
    flow = _flow(qtbot, [None], settings)
    flow.prepare([files["blf"]])
    assert flow.asked[0]["databases"] == [(files["gear"], None)]
    assert flow.asked[0]["missing"] == [gone]


@pytest.mark.requirement("REQ-BUS-036")
@pytest.mark.requirement("REQ-FILE-015")
def test_dbcs_in_the_selection_prefill_and_are_not_opened(qtbot, files, settings):
    settings.remember_bus_databases(files["blf"], [(files["gear"], 2)])
    flow = _flow(qtbot, [[(files["body"], None)]], settings)
    result = flow.prepare([files["body"], files["blf"]])
    assert flow.asked[0]["databases"] == [(files["body"], None)]
    assert len(result) == 1 and isinstance(result[0], OpenRequest)


@pytest.mark.requirement("REQ-BUS-140")
def test_current_databases_take_precedence(qtbot, files, settings):
    flow = _flow(qtbot, [None], settings)
    flow.prepare([files["body"], files["blf"]], current={files["blf"]: [(files["gear"], 2)]})
    assert flow.asked[0]["databases"] == [(files["gear"], 2)]


# -- several recordings (REQ-BUS-037-039) ---------------------------------------------------


@pytest.mark.requirement("REQ-BUS-037")
def test_each_recording_gets_its_own_dialog(qtbot, files):
    flow = _flow(qtbot, [[(files["body"], None)], [(files["gear"], None)]])
    a, b = flow.prepare([files["blf"], files["blf2"]])
    assert [x["path"] for x in flow.asked] == [files["blf"], files["blf2"]]
    assert [x["offer_use_for_all"] for x in flow.asked] == [True, False]
    assert b.loader.databases == [(files["gear"], None)]


@pytest.mark.requirement("REQ-BUS-038")
def test_use_for_all_applies_to_remaining_recordings(qtbot, files, settings):
    flow = _flow(qtbot, [([(files["body"], None)], True)], settings)
    a, b = flow.prepare([files["blf"], files["blf2"]])
    assert len(flow.asked) == 1
    assert b.loader.databases == [(files["body"], None)]
    assert settings.bus_databases_for(files["blf2"]) == [(files["body"], None)]


@pytest.mark.requirement("REQ-BUS-039")
def test_applied_list_matching_nothing_falls_back_to_a_dialog(qtbot, files, tmp_path):
    from tests.model.blf_writer import can_message, write_blf

    gear_only = str(write_blf(tmp_path / "gear_only.blf",
                              [can_message(0.1, 2, 0x200, b"\x01", extended=False)]))
    flow = _flow(qtbot, [([(files["body"], 1)], True), [(files["gear"], None)]])
    a, b = flow.prepare([files["blf"], gear_only])
    assert len(flow.asked) == 2 and "decode none" in flow.asked[1]["error"]
    assert b.loader.databases == [(files["gear"], None)]


# -- saved sessions (M7) ------------------------------------------------------------------


@pytest.mark.requirement("REQ-FILE-062")
def test_saved_list_that_decodes_opens_with_no_dialog(qtbot, files, settings):
    flow = _flow(qtbot, [], settings)
    [req] = flow.prepare_saved([(files["blf"], [(files["body"], 1)], [])])
    assert flow.asked == []
    assert req.loader.databases == [(files["body"], 1)]
    assert settings.bus_databases_for(files["blf"]) == [(files["body"], 1)]


@pytest.mark.requirement("REQ-FILE-062")
def test_missing_saved_dbc_shows_dialog_naming_it(qtbot, files, settings):
    flow = _flow(qtbot, [[(files["body"], None)]], settings)
    [req] = flow.prepare_saved([(files["blf"], [(files["body"], 1)], ["gone/gear.dbc"])])
    assert flow.asked[0]["databases"] == [(files["body"], 1)]
    assert flow.asked[0]["missing"] == ["gone/gear.dbc"]
    assert req.loader.databases == [(files["body"], None)]


@pytest.mark.requirement("REQ-FILE-062")
@pytest.mark.requirement("REQ-BUS-115")
def test_saved_list_that_decodes_nothing_shows_dialog_with_error(qtbot, files):
    flow = _flow(qtbot, [[(files["body"], None)]])
    [req] = flow.prepare_saved([(files["blf"], [(files["unrelated"], None)], [])])
    assert "decode none" in flow.asked[0]["error"]
    assert flow.asked[0]["databases"] == [(files["unrelated"], None)]
    assert req.loader is not None


def test_recording_with_no_saved_list_uses_the_ordinary_prefill(qtbot, files, settings):
    settings.remember_bus_databases(files["blf"], [(files["gear"], 2)])
    flow = _flow(qtbot, [[(files["gear"], 2)]], settings)
    flow.prepare_saved([(files["blf"], [], [])])
    assert flow.asked[0]["databases"] == [(files["gear"], 2)]
    assert flow.asked[0]["offer_use_for_all"] is False


@pytest.mark.requirement("REQ-FILE-062")
def test_cancelling_a_saved_recording_closes_the_ones_already_built(qtbot, files):
    flow = _flow(qtbot, [None])
    closed = []
    original = BusOpenFlow._prepare_saved_one

    def spy(self, path, databases, missing):
        req = original(self, path, databases, missing)
        if req is not None and req.loader is not None:
            loader_close = req.loader.close
            req.loader.close = lambda: (closed.append(path), loader_close())
        return req

    flow._prepare_saved_one = spy.__get__(flow)
    result = flow.prepare_saved([
        (files["blf"], [(files["body"], None)], []),     # builds, no dialog
        (files["blf2"], [], ["missing.dbc"]),            # dialog → cancel
    ])
    assert result is None
    assert closed == [files["blf"]]


def test_unreadable_saved_recording_becomes_an_error_request(qtbot, files):
    def read(path, **_):
        raise BlfReadError("broken")

    flow = _flow(qtbot, [], read=read)
    [req] = flow.prepare_saved([(files["blf"], [(files["body"], None)], [])])
    assert req.loader is None and isinstance(req.error, BlfReadError)


def test_read_cancel_during_saved_recording_cancels(qtbot, files):
    def read(path, **_):
        raise BlfReadCancelled(path)

    flow = _flow(qtbot, [], read=read)
    assert flow.prepare_saved([(files["blf"], [(files["body"], None)], [])]) is None
