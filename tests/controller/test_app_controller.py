"""Tests for AppController.

All dependencies (loader + views) are mocked so no QApplication or real file
is needed. The controller is pure coordination logic — tests verify that it
calls the right methods on the right objects in the right order.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch

import numpy as np
import pytest
from PyQt6.QtGui import QColor
from pytestqt.qtbot import QtBot

from mdf_viewer.controller.app_controller import AppController, _COLOR_PALETTE
from mdf_viewer.enums import CursorMode
from mdf_viewer.errors import LabelListParseError, MdfLoadError
from mdf_viewer.model.label_list import LabelGroup, parse_label_list
from mdf_viewer.model.loaded_measurement import LoadedMeasurement
from mdf_viewer.model.measurement import MeasurementInfo
from mdf_viewer.model.signal_data import SignalData
from mdf_viewer.model.signal_metadata import SignalMetadata
from mdf_viewer.view_model.active_signal import ActiveSignal
from mdf_viewer.view_model.zoom_state import ZoomState


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def _make_signal_data() -> SignalData:
    t = np.array([0.0, 0.5, 1.0])
    return SignalData(timestamps=t, samples=np.sin(t))


def _make_metadata(name: str = "sig", gi: int = 0, ci: int = 1) -> SignalMetadata:
    return SignalMetadata(name=name, unit="V", group_index=gi, channel_index=ci)


def _make_measurement_info() -> MeasurementInfo:
    return MeasurementInfo(file_name="test.mf4", mdf_version="4.10")


@pytest.fixture()
def deps() -> dict:
    loader = MagicMock()
    loader.channel_tree.return_value = []
    loader.measurement_info.return_value = _make_measurement_info()
    loader.load_signal.return_value = (_make_signal_data(), _make_metadata())
    plot = MagicMock()
    # Sane iterable/None defaults for capture_config's stripe walk (#106) —
    # a bare MagicMock() isn't iterable, which would break every test that
    # doesn't itself care about stripes but still exercises capture_config.
    plot.get_stripes.return_value = []
    plot.get_stripe_sizes.return_value = []
    plot.get_active_stripe.return_value = None
    plot.get_stripe_for_signal.return_value = None
    return {
        "loader": loader,
        "browser": MagicMock(),
        "plot": plot,
        "table": MagicMock(),
        "info_box": MagicMock(),
        "signal_info": MagicMock(),
    }


@pytest.fixture()
def ctrl(deps: dict) -> AppController:
    return AppController(
        loader=deps["loader"],
        signal_browser=deps["browser"],
        plot_area=deps["plot"],
        active_signals_table=deps["table"],
        measurement_info_box=deps["info_box"],
        signal_info_box=deps["signal_info"],
    )


# ---------------------------------------------------------------------------
# Initial state
# ---------------------------------------------------------------------------

def test_initially_no_active_signals(ctrl: AppController) -> None:
    assert ctrl.active_signals == []


def test_initially_no_selection(ctrl: AppController) -> None:
    assert ctrl.selected_signal is None


@pytest.mark.requirement("REQ-PLUGIN-200")
def test_plugin_registry_starts_empty(ctrl: AppController) -> None:
    from mdf_viewer.plugin_api.registry import PluginRegistry

    assert isinstance(ctrl.plugin_registry, PluginRegistry)
    assert ctrl.plugin_registry.menu_actions == []
    assert ctrl.plugin_registry.dock_widgets == []


# ---------------------------------------------------------------------------
# load_file
# ---------------------------------------------------------------------------

@pytest.mark.requirement("REQ-FILE-012")
def test_load_file_calls_loader_open(ctrl: AppController, deps: dict) -> None:
    ctrl.load_file("test.mf4")
    deps["loader"].open.assert_called_once_with("test.mf4")


@pytest.mark.requirement("REQ-FILE-012")
def test_load_file_populates_browser(ctrl: AppController, deps: dict) -> None:
    groups = [MagicMock()]
    deps["loader"].channel_tree.return_value = groups
    ctrl.load_file("test.mf4")
    deps["browser"].populate_all.assert_called_once_with([("M1", groups, False)])


@pytest.mark.requirement("REQ-FILE-012")
def test_load_file_updates_info_box(ctrl: AppController, deps: dict) -> None:
    info = _make_measurement_info()
    deps["loader"].measurement_info.return_value = info
    ctrl.load_file("test.mf4")
    (measurement,) = ctrl.measurements
    deps["info_box"].set_measurements.assert_called_once_with([measurement], measurement)


@pytest.mark.requirement("REQ-FILE-012")
def test_load_file_clears_browser_first(ctrl: AppController, deps: dict) -> None:
    ctrl.load_file("test.mf4")
    # clear() must be called before populate()
    browser = deps["browser"]
    clear_pos = [i for i, c in enumerate(browser.mock_calls) if c == call.clear()]
    pop_pos = [i for i, c in enumerate(browser.mock_calls) if "populate" in str(c)]
    assert clear_pos and pop_pos
    assert clear_pos[0] < pop_pos[0]


@pytest.mark.requirement("REQ-FILE-012")
def test_load_file_clears_info_box_first(ctrl: AppController, deps: dict) -> None:
    ctrl.load_file("test.mf4")
    info_box = deps["info_box"]
    clear_pos = [i for i, c in enumerate(info_box.mock_calls) if c == call.clear()]
    set_pos = [i for i, c in enumerate(info_box.mock_calls) if "set_measurements" in str(c)]
    assert clear_pos and set_pos
    assert clear_pos[0] < set_pos[0]


@pytest.mark.requirement("REQ-PLOT-021")
@pytest.mark.requirement("REQ-FILE-012")
@pytest.mark.requirement("REQ-FILE-010")
def test_load_file_resets_color_index(ctrl: AppController, deps: dict) -> None:
    ctrl.add_signal(0, 1)
    ctrl.add_signal(0, 2)
    ctrl.load_file("test.mf4")
    # After reload, next signal should get the first palette color again
    ctrl.add_signal(0, 1)
    first_color = QColor(*_COLOR_PALETTE[0])
    assert ctrl.active_signals[0].color == first_color


@pytest.mark.requirement("REQ-FILE-012")
@pytest.mark.requirement("REQ-FILE-010")
def test_load_file_removes_existing_signals(ctrl: AppController, deps: dict) -> None:
    ctrl.add_signal(0, 1)
    ctrl.load_file("test.mf4")
    assert ctrl.active_signals == []


@pytest.mark.requirement("REQ-FILE-012")
@pytest.mark.requirement("REQ-FILE-010")
def test_load_file_clears_selection(ctrl: AppController, deps: dict) -> None:
    ctrl.add_signal(0, 1)
    ctrl.set_selected_signal(ctrl.active_signals[0])
    ctrl.load_file("test.mf4")
    assert ctrl.selected_signal is None


@pytest.mark.requirement("REQ-FILE-041")
@pytest.mark.requirement("REQ-FILE-040")
def test_load_file_propagates_mdf_load_error(ctrl: AppController, deps: dict) -> None:
    deps["loader"].open.side_effect = MdfLoadError("bad file")
    with pytest.raises(MdfLoadError):
        ctrl.load_file("bad.mf4")


@pytest.mark.requirement("REQ-FILE-041")
def test_load_file_clears_ui_even_on_error(ctrl: AppController, deps: dict) -> None:
    ctrl.add_signal(0, 1)
    deps["loader"].open.side_effect = MdfLoadError("bad file")
    with pytest.raises(MdfLoadError):
        ctrl.load_file("bad.mf4")
    assert ctrl.active_signals == []
    deps["browser"].clear.assert_called()


@pytest.mark.requirement("REQ-FILE-053")
def test_load_file_adds_to_recent_on_success(deps: dict) -> None:
    settings = MagicMock()
    ctrl = AppController(
        loader=deps["loader"],
        signal_browser=deps["browser"],
        plot_area=deps["plot"],
        active_signals_table=deps["table"],
        measurement_info_box=deps["info_box"],
        signal_info_box=deps["signal_info"],
        settings=settings,
    )
    ctrl.load_file("test.mf4")
    settings.add_recent.assert_called_once_with("test.mf4")


@pytest.mark.requirement("REQ-FILE-053")
def test_load_file_does_not_add_to_recent_on_failure(deps: dict) -> None:
    settings = MagicMock()
    deps["loader"].open.side_effect = MdfLoadError("bad file")
    ctrl = AppController(
        loader=deps["loader"],
        signal_browser=deps["browser"],
        plot_area=deps["plot"],
        active_signals_table=deps["table"],
        measurement_info_box=deps["info_box"],
        signal_info_box=deps["signal_info"],
        settings=settings,
    )
    with pytest.raises(MdfLoadError):
        ctrl.load_file("bad.mf4")
    settings.add_recent.assert_not_called()


def test_load_file_without_settings_does_not_crash(
    ctrl: AppController, deps: dict
) -> None:
    ctrl.load_file("test.mf4")  # no settings injected — must not raise


@pytest.mark.requirement("REQ-LOG-031")
def test_load_file_success_logs_info(ctrl: AppController, deps: dict, caplog) -> None:
    with caplog.at_level("INFO", logger="mdf_viewer.controller"):
        ctrl.load_file("test.mf4")
    assert any("Opened measurement 'test.mf4'" in r.message for r in caplog.records)


@pytest.mark.requirement("REQ-LOG-031")
def test_load_file_failure_logs_error(ctrl: AppController, deps: dict, caplog) -> None:
    deps["loader"].open.side_effect = MdfLoadError("bad file")
    with caplog.at_level("ERROR", logger="mdf_viewer.controller"):
        with pytest.raises(MdfLoadError):
            ctrl.load_file("bad.mf4")
    assert any(
        "Failed to open measurement 'bad.mf4'" in r.message for r in caplog.records
    )


# ---------------------------------------------------------------------------
# add_signal
# ---------------------------------------------------------------------------

def test_add_signal_appends_to_active_list(ctrl: AppController) -> None:
    ctrl.add_signal(0, 1)
    assert len(ctrl.active_signals) == 1


@pytest.mark.requirement("REQ-PLOT-020")
@pytest.mark.requirement("REQ-BROWSER-040")
@pytest.mark.requirement("REQ-MDF-034")
def test_add_signal_duplicate_is_noop(ctrl: AppController, deps: dict) -> None:
    ctrl.add_signal(0, 1)
    ctrl.add_signal(0, 1)
    assert len(ctrl.active_signals) == 1
    deps["plot"].add_signal.assert_called_once()
    deps["table"].add_row.assert_called_once()


def test_add_signal_calls_plot_add_signal(ctrl: AppController, deps: dict) -> None:
    ctrl.add_signal(0, 1)
    deps["plot"].add_signal.assert_called_once()
    active = deps["plot"].add_signal.call_args[0][0]
    assert isinstance(active, ActiveSignal)


def test_add_signal_calls_table_add_row(ctrl: AppController, deps: dict) -> None:
    ctrl.add_signal(0, 1)
    deps["table"].add_row.assert_called_once()
    active = deps["table"].add_row.call_args[0][0]
    assert isinstance(active, ActiveSignal)


@pytest.mark.requirement("REQ-PLOT-021")
def test_add_signal_assigns_color(ctrl: AppController) -> None:
    ctrl.add_signal(0, 1)
    assert isinstance(ctrl.active_signals[0].color, QColor)


@pytest.mark.requirement("REQ-PLOT-021")
def test_add_signal_colors_cycle_through_palette(ctrl: AppController, deps: dict) -> None:
    # Return metadata whose indices match the request so the duplicate guard
    # doesn't block distinct channels.
    deps["loader"].load_signal.side_effect = (
        lambda gi, ci: (_make_signal_data(), _make_metadata(name=f"s{ci}", gi=gi, ci=ci))
    )
    for i in range(len(_COLOR_PALETTE) + 1):
        ctrl.add_signal(0, i)
    colors = [s.color for s in ctrl.active_signals]
    expected_first = QColor(*_COLOR_PALETTE[0])
    expected_second = QColor(*_COLOR_PALETTE[1])
    assert colors[0] == expected_first
    assert colors[1] == expected_second
    # Index wraps around
    assert colors[len(_COLOR_PALETTE)] == expected_first


def test_add_signal_stores_correct_metadata(ctrl: AppController, deps: dict) -> None:
    meta = _make_metadata("voltage", gi=2, ci=3)
    deps["loader"].load_signal.return_value = (_make_signal_data(), meta)
    ctrl.add_signal(2, 3)
    assert ctrl.active_signals[0].metadata.name == "voltage"


def test_add_signal_returns_true_when_added(ctrl: AppController) -> None:
    result = ctrl.add_signal(0, 1)
    assert result is True


@pytest.mark.requirement("REQ-PLOT-020")
def test_add_signal_returns_false_for_duplicate(ctrl: AppController) -> None:
    ctrl.add_signal(0, 1)
    result = ctrl.add_signal(0, 1)
    assert result is False


@pytest.mark.requirement("REQ-BROWSER-041")
def test_add_signal_propagates_mdf_load_error(ctrl: AppController, deps: dict) -> None:
    deps["loader"].load_signal.side_effect = MdfLoadError("bad channel")
    with pytest.raises(MdfLoadError):
        ctrl.add_signal(0, 99)
    assert ctrl.active_signals == []


# ---------------------------------------------------------------------------
# remove_signal
# ---------------------------------------------------------------------------

def test_remove_signal_removes_from_active_list(ctrl: AppController) -> None:
    ctrl.add_signal(0, 1)
    sig = ctrl.active_signals[0]
    ctrl.remove_signal(sig)
    assert ctrl.active_signals == []


def test_remove_signal_calls_plot_remove(ctrl: AppController, deps: dict) -> None:
    ctrl.add_signal(0, 1)
    sig = ctrl.active_signals[0]
    ctrl.remove_signal(sig)
    deps["plot"].remove_signal.assert_called_once_with(sig)


def test_remove_signal_calls_table_remove_row(ctrl: AppController, deps: dict) -> None:
    ctrl.add_signal(0, 1)
    sig = ctrl.active_signals[0]
    ctrl.remove_signal(sig)
    deps["table"].remove_row.assert_called_once_with(sig)


@pytest.mark.requirement("REQ-PLOT-025")
def test_remove_signal_clears_selection_when_selected(
    ctrl: AppController, deps: dict
) -> None:
    ctrl.add_signal(0, 1)
    sig = ctrl.active_signals[0]
    ctrl.set_selected_signal(sig)
    ctrl.remove_signal(sig)
    assert ctrl.selected_signal is None
    deps["signal_info"].clear.assert_called()


@pytest.mark.requirement("REQ-PLOT-025")
def test_remove_signal_keeps_selection_for_other(ctrl: AppController, deps: dict) -> None:
    ctrl.add_signal(0, 1)
    ctrl.add_signal(0, 2)
    sigs = ctrl.active_signals
    ctrl.set_selected_signal(sigs[1])
    ctrl.remove_signal(sigs[0])
    assert ctrl.selected_signal is sigs[1]


@pytest.mark.requirement("REQ-PLOT-023")
def test_remove_signal_noop_when_not_active(ctrl: AppController, deps: dict) -> None:
    stranger = ActiveSignal(
        data=_make_signal_data(),
        metadata=_make_metadata(),
        color=QColor(0, 0, 0),
    )
    ctrl.remove_signal(stranger)  # must not raise
    deps["plot"].remove_signal.assert_not_called()


# ---------------------------------------------------------------------------
# remove_all
# ---------------------------------------------------------------------------

def test_remove_all_clears_active_list(ctrl: AppController) -> None:
    ctrl.add_signal(0, 1)
    ctrl.add_signal(0, 2)
    ctrl.remove_all()
    assert ctrl.active_signals == []


def test_remove_all_calls_plot_remove_for_each(ctrl: AppController, deps: dict) -> None:
    ctrl.add_signal(0, 1)
    ctrl.add_signal(0, 2)
    sigs = list(ctrl.active_signals)
    ctrl.remove_all()
    assert deps["plot"].remove_signal.call_count == 2
    deps["plot"].remove_signal.assert_any_call(sigs[0])
    deps["plot"].remove_signal.assert_any_call(sigs[1])


def test_remove_all_clears_table(ctrl: AppController, deps: dict) -> None:
    ctrl.add_signal(0, 1)
    ctrl.remove_all()
    deps["table"].clear.assert_called()


@pytest.mark.requirement("REQ-PLOT-025")
def test_remove_all_clears_selection(ctrl: AppController, deps: dict) -> None:
    ctrl.add_signal(0, 1)
    ctrl.set_selected_signal(ctrl.active_signals[0])
    ctrl.remove_all()
    assert ctrl.selected_signal is None


def test_remove_all_on_empty_is_noop(ctrl: AppController, deps: dict) -> None:
    ctrl.remove_all()  # must not raise
    deps["plot"].remove_signal.assert_not_called()


# ---------------------------------------------------------------------------
# set_selected_signal
# ---------------------------------------------------------------------------

def test_set_selected_signal_updates_property(ctrl: AppController) -> None:
    ctrl.add_signal(0, 1)
    sig = ctrl.active_signals[0]
    ctrl.set_selected_signal(sig)
    assert ctrl.selected_signal is sig


@pytest.mark.requirement("REQ-PLOT-150")
def test_set_selected_signal_calls_set_metadata(
    ctrl: AppController, deps: dict
) -> None:
    ctrl.add_signal(0, 1)
    sig = ctrl.active_signals[0]
    ctrl.set_selected_signal(sig)
    deps["signal_info"].set_metadata.assert_called_once_with(
        sig.metadata, display_name=sig.metadata.name,
    )


@pytest.mark.requirement("REQ-PLOT-152")
def test_set_selected_signal_none_calls_clear(
    ctrl: AppController, deps: dict
) -> None:
    ctrl.set_selected_signal(None)
    deps["signal_info"].clear.assert_called_once()


def test_set_selected_signal_none_clears_property(ctrl: AppController) -> None:
    ctrl.add_signal(0, 1)
    ctrl.set_selected_signal(ctrl.active_signals[0])
    ctrl.set_selected_signal(None)
    assert ctrl.selected_signal is None


# ---------------------------------------------------------------------------
# Y-grid
# ---------------------------------------------------------------------------

def test_on_y_grid_toggled_enables_grid_on_selected(ctrl: AppController, deps: dict) -> None:
    ctrl.add_signal(0, 1)
    sig = ctrl.active_signals[0]
    ctrl.set_selected_signal(sig)
    ctrl.on_y_grid_toggled(True)
    deps["plot"].set_y_grid.assert_called_with(sig, True)


def test_on_y_grid_toggled_no_selected_does_not_crash(ctrl: AppController, deps: dict) -> None:
    ctrl.on_y_grid_toggled(True)  # nothing selected — must not raise
    deps["plot"].set_y_grid.assert_not_called()


def test_on_y_grid_toggled_disabled_removes_grid(ctrl: AppController, deps: dict) -> None:
    ctrl.add_signal(0, 1)
    sig = ctrl.active_signals[0]
    ctrl.set_selected_signal(sig)
    ctrl.on_y_grid_toggled(True)
    deps["plot"].reset_mock()
    ctrl.on_y_grid_toggled(False)
    deps["plot"].set_y_grid.assert_called_with(sig, False)


def test_set_selected_signal_moves_grid(ctrl: AppController, deps: dict) -> None:
    deps["loader"].load_signal.side_effect = [
        (_make_signal_data(), _make_metadata(name="a", gi=0, ci=1)),
        (_make_signal_data(), _make_metadata(name="b", gi=0, ci=2)),
    ]
    ctrl.add_signal(0, 1)
    ctrl.add_signal(0, 2)
    sig_a, sig_b = ctrl.active_signals

    ctrl.set_selected_signal(sig_a)
    ctrl.on_y_grid_toggled(True)
    deps["plot"].reset_mock()

    ctrl.set_selected_signal(sig_b)
    calls = deps["plot"].set_y_grid.call_args_list
    assert calls[0] == call(sig_a, False)
    assert calls[1] == call(sig_b, True)


def test_set_selected_signal_none_removes_grid(ctrl: AppController, deps: dict) -> None:
    ctrl.add_signal(0, 1)
    sig = ctrl.active_signals[0]
    ctrl.set_selected_signal(sig)
    ctrl.on_y_grid_toggled(True)
    deps["plot"].reset_mock()
    ctrl.set_selected_signal(None)
    deps["plot"].set_y_grid.assert_called_once_with(sig, False)


# ---------------------------------------------------------------------------
# recolor_signal
# ---------------------------------------------------------------------------

@pytest.mark.requirement("REQ-PLOT-120")
def test_recolor_signal_calls_plot(ctrl: AppController, deps: dict) -> None:
    ctrl.add_signal(0, 1)
    active = ctrl.active_signals[0]
    new_color = QColor(0, 200, 100)
    ctrl.recolor_signal(active, new_color)
    deps["plot"].recolor_signal.assert_called_once_with(active, new_color)


def test_recolor_signal_notifies_cursor_ctrl(ctrl: AppController, deps: dict) -> None:
    cursor_ctrl = MagicMock()
    ctrl.set_cursor_controller(cursor_ctrl)
    ctrl.add_signal(0, 1)
    active = ctrl.active_signals[0]
    new_color = QColor(0, 200, 100)
    ctrl.recolor_signal(active, new_color)
    cursor_ctrl.recolor_signal.assert_called_once_with(active, new_color)


def test_recolor_signal_without_cursor_ctrl_does_not_crash(ctrl: AppController, deps: dict) -> None:
    ctrl.add_signal(0, 1)
    active = ctrl.active_signals[0]
    ctrl.recolor_signal(active, QColor(0, 200, 100))  # no cursor_ctrl set — must not raise


# ---------------------------------------------------------------------------
# toggle_step_mode
# ---------------------------------------------------------------------------

@pytest.mark.requirement("REQ-PLOT-022")
def test_add_signal_sets_step_mode_false_for_float_signal(ctrl: AppController) -> None:
    ctrl.add_signal(0, 1)  # _make_metadata() has is_integer=False
    assert ctrl.active_signals[0].step_mode is False


@pytest.mark.requirement("REQ-PLOT-022")
def test_add_signal_sets_step_mode_true_for_integer_signal(deps: dict) -> None:
    meta = SignalMetadata(name="gear", unit="", group_index=0, channel_index=1, is_integer=True)
    deps["loader"].load_signal.return_value = (_make_signal_data(), meta)
    ctrl = AppController(
        loader=deps["loader"], signal_browser=deps["browser"], plot_area=deps["plot"],
        active_signals_table=deps["table"], measurement_info_box=deps["info_box"],
        signal_info_box=deps["signal_info"],
    )
    ctrl.add_signal(0, 1)
    assert ctrl.active_signals[0].step_mode is True


@pytest.mark.requirement("REQ-PLOT-120")
def test_toggle_step_mode_flips_flag(ctrl: AppController, deps: dict) -> None:
    ctrl.add_signal(0, 1)
    active = ctrl.active_signals[0]
    original = active.step_mode
    ctrl.toggle_step_mode(active)
    assert active.step_mode is not original


@pytest.mark.requirement("REQ-PLOT-120")
def test_toggle_step_mode_calls_plot(ctrl: AppController, deps: dict) -> None:
    ctrl.add_signal(0, 1)
    active = ctrl.active_signals[0]
    ctrl.toggle_step_mode(active)
    deps["plot"].set_step_mode.assert_called_once_with(active, active.step_mode)


# ---------------------------------------------------------------------------
# is_file_loaded
# ---------------------------------------------------------------------------

def test_is_file_loaded_delegates_to_loader(ctrl: AppController, deps: dict) -> None:
    deps["loader"].is_open = True
    assert ctrl.is_file_loaded is True
    deps["loader"].is_open = False
    assert ctrl.is_file_loaded is False


def test_toggle_step_mode_noop_for_unknown_signal(ctrl: AppController, deps: dict) -> None:
    t = np.array([0.0, 1.0])
    unknown = ActiveSignal(
        data=SignalData(timestamps=t, samples=t),
        metadata=_make_metadata(),
        color=QColor(0, 0, 255),
    )
    ctrl.toggle_step_mode(unknown)  # must not raise
    deps["plot"].set_step_mode.assert_not_called()


# ---------------------------------------------------------------------------
# remove_signals
# ---------------------------------------------------------------------------

@pytest.mark.requirement("REQ-PLOT-141")
def test_remove_signals_removes_all(ctrl: AppController, deps: dict) -> None:
    deps["loader"].load_signal.side_effect = [
        (_make_signal_data(), _make_metadata("a", ci=1)),
        (_make_signal_data(), _make_metadata("b", ci=2)),
    ]
    ctrl.add_signal(0, 1)
    ctrl.add_signal(0, 2)
    actives = ctrl.active_signals
    ctrl.remove_signals(actives)
    assert ctrl.active_signals == []


@pytest.mark.requirement("REQ-PLOT-141")
def test_remove_signals_calls_plot_remove_for_each(ctrl: AppController, deps: dict) -> None:
    deps["loader"].load_signal.side_effect = [
        (_make_signal_data(), _make_metadata("a", ci=1)),
        (_make_signal_data(), _make_metadata("b", ci=2)),
    ]
    ctrl.add_signal(0, 1)
    ctrl.add_signal(0, 2)
    actives = list(ctrl.active_signals)
    deps["plot"].reset_mock()
    ctrl.remove_signals(actives)
    assert deps["plot"].remove_signal.call_count == 2


def test_remove_signals_refreshes_cursors_once(ctrl: AppController, deps: dict) -> None:
    cursor_ctrl = MagicMock()
    ctrl.set_cursor_controller(cursor_ctrl)
    deps["loader"].load_signal.side_effect = [
        (_make_signal_data(), _make_metadata("a", ci=1)),
        (_make_signal_data(), _make_metadata("b", ci=2)),
    ]
    ctrl.add_signal(0, 1)
    ctrl.add_signal(0, 2)
    cursor_ctrl.reset_mock()
    ctrl.remove_signals(ctrl.active_signals)
    assert cursor_ctrl.refresh.call_count == 1


@pytest.mark.requirement("REQ-PLOT-023")
def test_remove_signals_skips_unknown(ctrl: AppController, deps: dict) -> None:
    t = np.array([0.0, 1.0])
    unknown = ActiveSignal(
        data=SignalData(timestamps=t, samples=t),
        metadata=_make_metadata(),
        color=QColor(0, 0, 255),
    )
    ctrl.remove_signals([unknown])  # must not raise
    deps["plot"].remove_signal.assert_not_called()


# ---------------------------------------------------------------------------
# recolor_signals
# ---------------------------------------------------------------------------

@pytest.mark.requirement("REQ-PLOT-122")
def test_recolor_signals_calls_plot_for_each(ctrl: AppController, deps: dict) -> None:
    deps["loader"].load_signal.side_effect = [
        (_make_signal_data(), _make_metadata("a", ci=1)),
        (_make_signal_data(), _make_metadata("b", ci=2)),
    ]
    ctrl.add_signal(0, 1)
    ctrl.add_signal(0, 2)
    actives = ctrl.active_signals
    new_color = QColor(0, 200, 100)
    deps["plot"].reset_mock()
    ctrl.recolor_signals(actives, new_color)
    assert deps["plot"].recolor_signal.call_count == 2


# ---------------------------------------------------------------------------
# set_step_modes
# ---------------------------------------------------------------------------

@pytest.mark.requirement("REQ-PLOT-122")
def test_set_step_modes_enables_all(ctrl: AppController, deps: dict) -> None:
    deps["loader"].load_signal.side_effect = [
        (_make_signal_data(), _make_metadata("a", ci=1)),
        (_make_signal_data(), _make_metadata("b", ci=2)),
    ]
    ctrl.add_signal(0, 1)
    ctrl.add_signal(0, 2)
    actives = ctrl.active_signals
    ctrl.set_step_modes(actives, True)
    assert all(a.step_mode for a in actives)


@pytest.mark.requirement("REQ-PLOT-122")
def test_set_step_modes_disables_all(ctrl: AppController, deps: dict) -> None:
    deps["loader"].load_signal.side_effect = [
        (_make_signal_data(), _make_metadata("a", ci=1)),
        (_make_signal_data(), _make_metadata("b", ci=2)),
    ]
    ctrl.add_signal(0, 1)
    ctrl.add_signal(0, 2)
    actives = ctrl.active_signals
    ctrl.set_step_modes(actives, True)
    ctrl.set_step_modes(actives, False)
    assert not any(a.step_mode for a in actives)


@pytest.mark.requirement("REQ-PLOT-122")
def test_set_step_modes_calls_plot_for_each(ctrl: AppController, deps: dict) -> None:
    deps["loader"].load_signal.side_effect = [
        (_make_signal_data(), _make_metadata("a", ci=1)),
        (_make_signal_data(), _make_metadata("b", ci=2)),
    ]
    ctrl.add_signal(0, 1)
    ctrl.add_signal(0, 2)
    actives = ctrl.active_signals
    deps["plot"].reset_mock()
    ctrl.set_step_modes(actives, True)
    assert deps["plot"].set_step_mode.call_count == 2


@pytest.mark.requirement("REQ-PLOT-023")
def test_set_step_modes_skips_unknown(ctrl: AppController, deps: dict) -> None:
    t = np.array([0.0, 1.0])
    unknown = ActiveSignal(
        data=SignalData(timestamps=t, samples=t),
        metadata=_make_metadata(),
        color=QColor(0, 0, 255),
    )
    ctrl.set_step_modes([unknown], True)  # must not raise
    deps["plot"].set_step_mode.assert_not_called()


# ---------------------------------------------------------------------------
# toggle_signal_visibility (#133)
# ---------------------------------------------------------------------------

def _wire_visible_side_effect(deps: dict) -> None:
    """deps["plot"] is a MagicMock — set_signal_visible() must be told to
    actually flip active.visible, mirroring the real PlotStripe.set_signal_visible()
    (which sets the field itself, see plot_stripe.py's own docstring)."""
    def _side_effect(active, visible):
        active.visible = visible
    deps["plot"].set_signal_visible.side_effect = _side_effect


@pytest.mark.requirement("REQ-PLOT-330")
def test_toggle_signal_visibility_flips_visible_signal_to_hidden(
    ctrl: AppController, deps: dict
) -> None:
    _wire_visible_side_effect(deps)
    ctrl.add_signal(0, 1)
    active = ctrl.active_signals[0]
    assert active.visible is True
    ctrl.toggle_signal_visibility([active])
    assert active.visible is False


@pytest.mark.requirement("REQ-PLOT-330")
def test_toggle_signal_visibility_flips_hidden_signal_to_visible(
    ctrl: AppController, deps: dict
) -> None:
    _wire_visible_side_effect(deps)
    ctrl.add_signal(0, 1)
    active = ctrl.active_signals[0]
    active.visible = False
    ctrl.toggle_signal_visibility([active])
    assert active.visible is True


@pytest.mark.requirement("REQ-PLOT-333")
def test_toggle_signal_visibility_toggles_each_independently(
    ctrl: AppController, deps: dict
) -> None:
    _wire_visible_side_effect(deps)
    deps["loader"].load_signal.side_effect = [
        (_make_signal_data(), _make_metadata("a", ci=1)),
        (_make_signal_data(), _make_metadata("b", ci=2)),
    ]
    ctrl.add_signal(0, 1)
    ctrl.add_signal(0, 2)
    a, b = ctrl.active_signals
    b.visible = False
    ctrl.toggle_signal_visibility([a, b])
    assert a.visible is False
    assert b.visible is True


def test_toggle_signal_visibility_calls_plot_and_table(
    ctrl: AppController, deps: dict
) -> None:
    _wire_visible_side_effect(deps)
    ctrl.add_signal(0, 1)
    active = ctrl.active_signals[0]
    ctrl.toggle_signal_visibility([active])
    deps["plot"].set_signal_visible.assert_called_once_with(active, False)
    deps["table"].set_row_visible_icon.assert_called_once_with(active, False)


@pytest.mark.requirement("REQ-PLOT-023")
def test_toggle_signal_visibility_skips_unknown(ctrl: AppController, deps: dict) -> None:
    t = np.array([0.0, 1.0])
    unknown = ActiveSignal(
        data=SignalData(timestamps=t, samples=t),
        metadata=_make_metadata(),
        color=QColor(0, 0, 255),
    )
    ctrl.toggle_signal_visibility([unknown])  # must not raise
    deps["plot"].set_signal_visible.assert_not_called()


# ---------------------------------------------------------------------------
# on_multi_selection
# ---------------------------------------------------------------------------

@pytest.mark.requirement("REQ-PLOT-152")
def test_on_multi_selection_true_calls_show_multi(ctrl: AppController, deps: dict) -> None:
    ctrl.on_multi_selection(True)
    deps["signal_info"].show_multi_selection.assert_called_once()


@pytest.mark.requirement("REQ-PLOT-152")
def test_on_multi_selection_false_does_not_call_show_multi(
    ctrl: AppController, deps: dict
) -> None:
    ctrl.on_multi_selection(False)
    deps["signal_info"].show_multi_selection.assert_not_called()


# ---------------------------------------------------------------------------
# swimlanes
# ---------------------------------------------------------------------------

@pytest.mark.requirement("REQ-PLOT-055")
def test_swimlanes_calls_plot_with_active_list(ctrl: AppController, deps: dict) -> None:
    deps["loader"].load_signal.side_effect = [
        (_make_signal_data(), _make_metadata("a", ci=0)),
        (_make_signal_data(), _make_metadata("b", ci=1)),
    ]
    ctrl.add_signal(0, 0)
    ctrl.add_signal(0, 1)
    deps["plot"].swimlanes.return_value = True
    result = ctrl.swimlanes()
    assert result is True
    deps["plot"].swimlanes.assert_called_once_with(ctrl.current_workspace.active)


@pytest.mark.requirement("REQ-PLOT-055")
def test_swimlanes_returns_false_when_no_signals(ctrl: AppController, deps: dict) -> None:
    deps["plot"].swimlanes.return_value = False
    assert ctrl.swimlanes() is False


# ---------------------------------------------------------------------------
# reorder_signals
# ---------------------------------------------------------------------------

@pytest.mark.requirement("REQ-PLOT-142")
def test_reorder_signals_updates_active_order(ctrl: AppController, deps: dict) -> None:
    deps["loader"].load_signal.side_effect = [
        (_make_signal_data(), _make_metadata("a", ci=0)),
        (_make_signal_data(), _make_metadata("b", ci=1)),
        (_make_signal_data(), _make_metadata("c", ci=2)),
    ]
    ctrl.add_signal(0, 0)
    ctrl.add_signal(0, 1)
    ctrl.add_signal(0, 2)
    a, b, c = ctrl.current_workspace.active
    ctrl.reorder_signals([c, a, b])
    assert ctrl.current_workspace.active == [c, a, b]


def test_reorder_signals_preserves_identity(ctrl: AppController, deps: dict) -> None:
    deps["loader"].load_signal.return_value = (_make_signal_data(), _make_metadata())
    ctrl.add_signal(0, 0)
    original = ctrl.current_workspace.active[0]
    ctrl.reorder_signals([original])
    assert ctrl.current_workspace.active[0] is original


@pytest.mark.requirement("REQ-PLOT-042")
def test_add_signal_calls_refresh_z_order(ctrl: AppController, deps: dict) -> None:
    deps["loader"].load_signal.return_value = (_make_signal_data(), _make_metadata())
    deps["plot"].reset_mock()
    ctrl.add_signal(0, 1)
    sig = ctrl.active_signals[0]
    deps["plot"].set_selected_signals.assert_called_with(
        [], all_signals=[sig], top_first=True
    )


@pytest.mark.requirement("REQ-PLOT-142")
def test_reorder_signals_calls_refresh_z_order(ctrl: AppController, deps: dict) -> None:
    deps["loader"].load_signal.side_effect = [
        (_make_signal_data(), _make_metadata("a", ci=0)),
        (_make_signal_data(), _make_metadata("b", ci=1)),
    ]
    ctrl.add_signal(0, 0)
    ctrl.add_signal(0, 1)
    a, b = ctrl.current_workspace.active
    deps["plot"].reset_mock()
    ctrl.reorder_signals([b, a])
    deps["plot"].set_selected_signals.assert_called_with(
        [], all_signals=[b, a], top_first=True
    )


@pytest.mark.requirement("REQ-PLOT-042")
def test_refresh_z_order_uses_signal_z_order_from_settings(
    tmp_path, deps: dict
) -> None:
    from mdf_viewer.settings import Settings
    s = Settings(path=tmp_path / "s.json")
    s.signal_z_order = "bottom_first"
    ctrl_with_settings = AppController(
        loader=deps["loader"],
        signal_browser=deps["browser"],
        plot_area=deps["plot"],
        active_signals_table=deps["table"],
        measurement_info_box=deps["info_box"],
        signal_info_box=deps["signal_info"],
        settings=s,
    )
    deps["loader"].load_signal.return_value = (_make_signal_data(), _make_metadata())
    ctrl_with_settings.add_signal(0, 1)
    sig = ctrl_with_settings.active_signals[0]
    deps["plot"].reset_mock()
    ctrl_with_settings.refresh_z_order()
    deps["plot"].set_selected_signals.assert_called_with(
        [], all_signals=[sig], top_first=False
    )


@pytest.mark.requirement("REQ-PLOT-044")
def test_refresh_z_order_pushes_line_boost_from_settings(
    tmp_path, deps: dict
) -> None:
    from mdf_viewer.settings import Settings
    s = Settings(path=tmp_path / "s.json")
    s.selected_line_boost = 3
    ctrl_with_settings = AppController(
        loader=deps["loader"],
        signal_browser=deps["browser"],
        plot_area=deps["plot"],
        active_signals_table=deps["table"],
        measurement_info_box=deps["info_box"],
        signal_info_box=deps["signal_info"],
        settings=s,
    )
    deps["plot"].reset_mock()
    ctrl_with_settings.refresh_z_order()
    deps["plot"].set_selected_line_boost.assert_called_with(3)


@pytest.mark.requirement("REQ-PLOT-044")
def test_refresh_z_order_pushes_default_boost_without_settings(deps: dict) -> None:
    ctrl = AppController(
        loader=deps["loader"],
        signal_browser=deps["browser"],
        plot_area=deps["plot"],
        active_signals_table=deps["table"],
        measurement_info_box=deps["info_box"],
        signal_info_box=deps["signal_info"],
    )
    deps["plot"].reset_mock()
    ctrl.refresh_z_order()
    deps["plot"].set_selected_line_boost.assert_called_with(1)


# ---------------------------------------------------------------------------
# refresh_display_names
# ---------------------------------------------------------------------------

@pytest.mark.requirement("REQ-PLOT-160")
def test_refresh_display_names_calls_set_name_formatter(
    ctrl: AppController, deps: dict
) -> None:
    ctrl.refresh_display_names()
    deps["table"].set_name_formatter.assert_called_once()


@pytest.mark.requirement("REQ-PLOT-160")
def test_refresh_display_names_formatter_applies_rule(tmp_path, deps: dict) -> None:
    from mdf_viewer.settings import Settings
    s = Settings(path=tmp_path / "s.json")
    s.display_name_rule_enabled = True
    s.display_name_separator = "."
    s.display_name_direction = "right"
    s.display_name_segments = 1
    ctrl_with_settings = AppController(
        loader=deps["loader"],
        signal_browser=deps["browser"],
        plot_area=deps["plot"],
        active_signals_table=deps["table"],
        measurement_info_box=deps["info_box"],
        signal_info_box=deps["signal_info"],
        settings=s,
    )
    ctrl_with_settings.refresh_display_names()
    formatter = deps["table"].set_name_formatter.call_args[0][0]
    stub = SimpleNamespace(metadata=SimpleNamespace(name="a.b.PosADP"), measurement=None)
    assert formatter(stub) == "PosADP"


@pytest.mark.requirement("REQ-PLOT-161")
def test_refresh_display_names_identity_without_settings(deps: dict) -> None:
    ctrl = AppController(
        loader=deps["loader"],
        signal_browser=deps["browser"],
        plot_area=deps["plot"],
        active_signals_table=deps["table"],
        measurement_info_box=deps["info_box"],
        signal_info_box=deps["signal_info"],
    )
    ctrl.refresh_display_names()
    formatter = deps["table"].set_name_formatter.call_args[0][0]
    stub = SimpleNamespace(metadata=SimpleNamespace(name="any.name"), measurement=None)
    assert formatter(stub) == "any.name"


@pytest.mark.requirement("REQ-PLOT-306")
def test_display_name_no_prefix_with_one_measurement(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    ctrl2.add_signal(0, 1)
    (sig,) = ctrl2.active_signals
    assert ctrl2.format_display_name(sig) == sig.metadata.name


@pytest.mark.requirement("REQ-PLOT-306")
def test_display_name_prefixed_with_multiple_measurements(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), _make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    ctrl2.add_measurements(["b.mf4"])
    m1, m2 = ctrl2.measurements
    ctrl2.add_signal(0, 1, measurement=m1)
    ctrl2.add_signal(0, 1, measurement=m2)
    sig1, sig2 = ctrl2.active_signals
    assert ctrl2.format_display_name(sig1) == f"[{m1.label}] {sig1.metadata.name}"
    assert ctrl2.format_display_name(sig2) == f"[{m2.label}] {sig2.metadata.name}"


@pytest.mark.requirement("REQ-PLOT-340")
def test_ast_delegate_elides_real_two_measurement_display_name(
    deps: dict, qtbot: QtBot
) -> None:
    """End-to-end regression for #164: a real AppController.format_display_name
    "[label] name" string, fed through a real ActiveSignalsTable and its
    _ElidedNameDelegate in a narrow column, must still surface a fragment
    of the actual signal name — not just the measurement prefix. The other
    #164 tests exercise _elide_display_name() directly with hand-crafted
    "[M1] ..." strings; this one confirms that shape is what the real
    prefix-building code actually produces, so the two can't silently
    drift apart.
    """
    from PyQt6.QtGui import QFontMetrics
    from PyQt6.QtWidgets import QStyle, QStyleOptionViewItem

    from mdf_viewer.view.active_signals_table import (
        ActiveSignalsTable,
        _COL_NAME,
        _elide_display_name,
    )

    real_table = ActiveSignalsTable()
    qtbot.addWidget(real_table)

    loader_a, loader_b = _make_pool_loader(), _make_pool_loader()
    loader_a.load_signal.return_value = (
        _make_signal_data(), _make_metadata(name="EngineCoolantTemperatureSensor")
    )
    ctrl2 = _make_ctrl_with_loaders(deps, [loader_a, loader_b])
    ctrl2.replace_measurements(["a.mf4"])
    ctrl2.add_measurements(["b.mf4"])
    m1, m2 = ctrl2.measurements
    ctrl2.add_signal(0, 1, measurement=m1)
    (sig,) = ctrl2.active_signals

    real_table.set_name_formatter(ctrl2.format_display_name)
    real_table.add_row(sig)

    seg = real_table._segments[0]
    index = seg.model().index(0, _COL_NAME)
    delegate = seg.itemDelegateForColumn(_COL_NAME)
    expected_prefix = f"[{m1.label}] "

    # Column just wide enough for the prefix plus a couple of name
    # characters and the ellipsis — narrow enough to force eliding, wide
    # enough that a real fragment of the name must survive if the fix
    # works. Computed from actual font metrics rather than a hardcoded
    # pixel width, since the fallback font in this headless test
    # environment isn't the same width as a real installed font.
    metrics = QFontMetrics(seg.font())
    fits_width = (
        metrics.horizontalAdvance(expected_prefix)
        + metrics.horizontalAdvance("VeryLon")
        + metrics.horizontalAdvance("…")
    )
    seg.setColumnWidth(_COL_NAME, fits_width + 20)  # +20: style's own item margins

    opt = QStyleOptionViewItem()
    delegate.initStyleOption(opt, index)
    opt.rect = seg.visualRect(index)
    text_rect = seg.style().subElementRect(QStyle.SubElement.SE_ItemViewItemText, opt, seg)
    elided = _elide_display_name(opt.text, text_rect.width(), QFontMetrics(opt.font))

    assert opt.text == f"{expected_prefix}EngineCoolantTemperatureSensor"
    assert elided.startswith(expected_prefix)
    assert elided != opt.text
    assert elided[len(expected_prefix)].isalpha()


@pytest.mark.requirement("REQ-PLOT-307")
def test_display_name_prefix_wraps_already_shortened_name(tmp_path, deps: dict) -> None:
    from mdf_viewer.settings import Settings
    s = Settings(path=tmp_path / "s.json")
    s.display_name_rule_enabled = True
    s.display_name_separator = "."
    s.display_name_direction = "right"
    s.display_name_segments = 1
    loader_a, loader_b = _make_pool_loader(), _make_pool_loader()
    loader_a.load_signal.return_value = (
        _make_signal_data(), _make_metadata("a.b.PosADP", gi=0, ci=1),
    )
    loader_b.load_signal.return_value = (
        _make_signal_data(), _make_metadata("a.b.PosADP", gi=0, ci=1),
    )
    ctrl2 = _make_ctrl_with_loaders(deps, [loader_a, loader_b])
    ctrl2._settings = s
    ctrl2.replace_measurements(["a.mf4"])
    ctrl2.add_measurements(["b.mf4"])
    m1, m2 = ctrl2.measurements
    ctrl2.add_signal(0, 1, measurement=m1)
    (sig,) = ctrl2.active_signals

    assert ctrl2.format_display_name(sig) == f"[{m1.label}] PosADP"


@pytest.mark.requirement("REQ-PLOT-306")
def test_display_name_unaffected_by_own_measurement_prefix_when_multi_but_no_measurement(
    deps: dict,
) -> None:
    """A signal with no measurement attached (legacy/back-compat add_signal
    path) is never prefixed, even once the pool has >1 measurement."""
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), _make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    ctrl2.add_measurements(["b.mf4"])
    stub = SimpleNamespace(metadata=SimpleNamespace(name="sig"), measurement=None)
    assert ctrl2.format_display_name(stub) == "sig"


# ---------------------------------------------------------------------------
# set_selected_signal — Properties tab integration
# ---------------------------------------------------------------------------

@pytest.mark.requirement("REQ-PLOT-120")
def test_set_selected_signal_calls_set_properties(ctrl: AppController, deps: dict) -> None:
    ctrl.add_signal(0, 1)
    sig = ctrl.active_signals[0]
    ctrl.set_selected_signal(sig)
    deps["signal_info"].set_properties.assert_called_once_with(
        sig.display_mode, sig.marker_shape, sig.line_width, sig.line_style
    )


@pytest.mark.requirement("REQ-PLOT-120")
def test_set_selected_signal_enables_properties(ctrl: AppController, deps: dict) -> None:
    ctrl.add_signal(0, 1)
    sig = ctrl.active_signals[0]
    ctrl.set_selected_signal(sig)
    deps["signal_info"].enable_properties.assert_called_with(True)


@pytest.mark.requirement("REQ-PLOT-152")
def test_set_selected_signal_none_disables_properties(ctrl: AppController, deps: dict) -> None:
    ctrl.set_selected_signal(None)
    # clear() is called; enable_properties is NOT called for None
    deps["signal_info"].clear.assert_called()
    for c in deps["signal_info"].enable_properties.call_args_list:
        assert c != call(True)


def test_set_selected_signal_updates_selected_signals_list(ctrl: AppController) -> None:
    ctrl.add_signal(0, 1)
    sig = ctrl.active_signals[0]
    ctrl.set_selected_signal(sig)
    assert ctrl.current_workspace.selected_signals == [sig]


def test_set_selected_signal_none_clears_selected_signals_list(ctrl: AppController) -> None:
    ctrl.set_selected_signal(None)
    assert ctrl.current_workspace.selected_signals == []


# ---------------------------------------------------------------------------
# set_selected_signal — enum options (REQ-PLOT-130/131)
# ---------------------------------------------------------------------------

def _make_enum_metadata(name: str = "ign", gi: int = 0, ci: int = 1) -> SignalMetadata:
    return SignalMetadata(
        name=name, unit="", group_index=gi, channel_index=ci,
        enum_map={0: "OFF", 1: "ON"},
    )


@pytest.mark.requirement("REQ-PLOT-130")
def test_set_selected_signal_enum_signal_shows_enum_options(ctrl: AppController, deps: dict) -> None:
    deps["loader"].load_signal.return_value = (_make_signal_data(), _make_enum_metadata())
    ctrl.add_signal(0, 1)
    sig = ctrl.active_signals[0]
    ctrl.set_selected_signal(sig)
    deps["signal_info"].set_enum_options.assert_called_once_with(
        sig.enum_display_table, sig.enum_display_cursor, sig.enum_display_yaxis
    )


@pytest.mark.requirement("REQ-PLOT-131")
def test_set_selected_signal_non_enum_signal_hides_enum_options(ctrl: AppController, deps: dict) -> None:
    # _make_metadata() has no enum_map
    ctrl.add_signal(0, 1)
    sig = ctrl.active_signals[0]
    ctrl.set_selected_signal(sig)
    deps["signal_info"].set_enum_options.assert_called_once_with(None, None, None)


@pytest.mark.requirement("REQ-PLOT-131")
def test_set_selected_signal_none_hides_enum_options(ctrl: AppController, deps: dict) -> None:
    ctrl.set_selected_signal(None)
    deps["signal_info"].set_enum_options.assert_not_called()


@pytest.mark.requirement("REQ-PLOT-130")
def test_on_enum_table_requested_sets_field(ctrl: AppController, deps: dict) -> None:
    deps["loader"].load_signal.return_value = (_make_signal_data(), _make_enum_metadata())
    ctrl.add_signal(0, 1)
    sig = ctrl.active_signals[0]
    ctrl.set_selected_signal(sig)
    ctrl.on_enum_table_requested(False)
    assert sig.enum_display_table is False


@pytest.mark.requirement("REQ-PLOT-130")
def test_on_enum_cursor_requested_sets_field(ctrl: AppController, deps: dict) -> None:
    deps["loader"].load_signal.return_value = (_make_signal_data(), _make_enum_metadata())
    ctrl.add_signal(0, 1)
    sig = ctrl.active_signals[0]
    ctrl.set_selected_signal(sig)
    ctrl.on_enum_cursor_requested(True)
    assert sig.enum_display_cursor is True


@pytest.mark.requirement("REQ-PLOT-130")
def test_on_enum_yaxis_requested_sets_field_and_calls_plot(ctrl: AppController, deps: dict) -> None:
    deps["loader"].load_signal.return_value = (_make_signal_data(), _make_enum_metadata())
    ctrl.add_signal(0, 1)
    sig = ctrl.active_signals[0]
    ctrl.set_selected_signal(sig)
    ctrl.on_enum_yaxis_requested(True)
    assert sig.enum_display_yaxis is True
    deps["plot"].set_enum_display_yaxis.assert_called_once_with(sig, True)


# ---------------------------------------------------------------------------
# set_multi_selected
# ---------------------------------------------------------------------------

def test_set_multi_selected_stores_signals(ctrl: AppController, deps: dict) -> None:
    deps["loader"].load_signal.side_effect = [
        (_make_signal_data(), _make_metadata("a", ci=1)),
        (_make_signal_data(), _make_metadata("b", ci=2)),
    ]
    ctrl.add_signal(0, 1)
    ctrl.add_signal(0, 2)
    actives = ctrl.active_signals
    ctrl.set_multi_selected(actives)
    assert ctrl.current_workspace.selected_signals == actives


@pytest.mark.requirement("REQ-PLOT-140")
def test_set_multi_selected_calls_set_properties_with_matching_mode(
    ctrl: AppController, deps: dict
) -> None:
    deps["loader"].load_signal.side_effect = [
        (_make_signal_data(), _make_metadata("a", ci=1)),
        (_make_signal_data(), _make_metadata("b", ci=2)),
    ]
    ctrl.add_signal(0, 1)
    ctrl.add_signal(0, 2)
    actives = ctrl.active_signals
    # Both default to "line" / "circle"
    ctrl.set_multi_selected(actives)
    deps["signal_info"].set_properties.assert_called_with("line", "circle", 1, "solid")


@pytest.mark.requirement("REQ-PLOT-140")
def test_set_multi_selected_passes_none_for_mismatched_mode(
    ctrl: AppController, deps: dict
) -> None:
    deps["loader"].load_signal.side_effect = [
        (_make_signal_data(), _make_metadata("a", ci=1)),
        (_make_signal_data(), _make_metadata("b", ci=2)),
    ]
    ctrl.add_signal(0, 1)
    ctrl.add_signal(0, 2)
    actives = ctrl.active_signals
    actives[0].display_mode = "line"
    actives[1].display_mode = "marker"
    ctrl.set_multi_selected(actives)
    deps["signal_info"].set_properties.assert_called_with(None, "circle", 1, "solid")


@pytest.mark.requirement("REQ-PLOT-122")
def test_set_multi_selected_enables_properties_tab(
    ctrl: AppController, deps: dict
) -> None:
    ctrl.add_signal(0, 1)
    ctrl.set_multi_selected(ctrl.active_signals)
    deps["signal_info"].enable_properties.assert_called_with(True)


# ---------------------------------------------------------------------------
# on_display_mode_requested
# ---------------------------------------------------------------------------

@pytest.mark.requirement("REQ-PLOT-120")
def test_on_display_mode_requested_updates_active(ctrl: AppController, deps: dict) -> None:
    ctrl.add_signal(0, 1)
    sig = ctrl.active_signals[0]
    ctrl.set_selected_signal(sig)
    ctrl.on_display_mode_requested("line_marker")
    assert sig.display_mode == "line_marker"


@pytest.mark.requirement("REQ-PLOT-120")
def test_on_display_mode_requested_calls_plot(ctrl: AppController, deps: dict) -> None:
    ctrl.add_signal(0, 1)
    sig = ctrl.active_signals[0]
    ctrl.set_selected_signal(sig)
    ctrl.on_display_mode_requested("marker")
    deps["plot"].set_display_mode.assert_called_once_with(sig, "marker", sig.marker_shape)


@pytest.mark.requirement("REQ-PLOT-023")
def test_on_display_mode_requested_skips_unknown(ctrl: AppController, deps: dict) -> None:
    t = np.array([0.0, 1.0])
    unknown = ActiveSignal(
        data=SignalData(timestamps=t, samples=t),
        metadata=_make_metadata(),
        color=QColor(0, 0, 255),
    )
    ctrl.current_workspace.selected_signals = [unknown]
    ctrl.on_display_mode_requested("marker")  # must not raise
    deps["plot"].set_display_mode.assert_not_called()


# ---------------------------------------------------------------------------
# on_marker_shape_requested
# ---------------------------------------------------------------------------

@pytest.mark.requirement("REQ-PLOT-120")
def test_on_marker_shape_requested_updates_active(ctrl: AppController, deps: dict) -> None:
    ctrl.add_signal(0, 1)
    sig = ctrl.active_signals[0]
    sig.display_mode = "line_marker"
    ctrl.set_selected_signal(sig)
    ctrl.on_marker_shape_requested("diamond")
    assert sig.marker_shape == "diamond"


@pytest.mark.requirement("REQ-PLOT-121")
def test_on_marker_shape_requested_calls_plot_when_not_line(
    ctrl: AppController, deps: dict
) -> None:
    ctrl.add_signal(0, 1)
    sig = ctrl.active_signals[0]
    sig.display_mode = "line_marker"
    ctrl.set_selected_signal(sig)
    deps["plot"].reset_mock()
    ctrl.on_marker_shape_requested("square")
    deps["plot"].set_display_mode.assert_called_once_with(sig, "line_marker", "square")


@pytest.mark.requirement("REQ-PLOT-121")
def test_on_marker_shape_requested_no_plot_call_in_line_mode(
    ctrl: AppController, deps: dict
) -> None:
    ctrl.add_signal(0, 1)
    sig = ctrl.active_signals[0]
    sig.display_mode = "line"
    ctrl.set_selected_signal(sig)
    deps["plot"].reset_mock()
    ctrl.on_marker_shape_requested("square")
    deps["plot"].set_display_mode.assert_not_called()


# ---------------------------------------------------------------------------
# on_line_width_requested
# ---------------------------------------------------------------------------

@pytest.mark.requirement("REQ-PLOT-120")
def test_on_line_width_requested_calls_plot(ctrl: AppController, deps: dict) -> None:
    ctrl.add_signal(0, 1)
    sig = ctrl.active_signals[0]
    ctrl.set_selected_signal(sig)
    deps["plot"].reset_mock()
    ctrl.on_line_width_requested(4)
    deps["plot"].set_line_width.assert_called_once_with(sig, 4)


@pytest.mark.requirement("REQ-PLOT-023")
def test_on_line_width_requested_ignored_for_inactive(ctrl: AppController, deps: dict) -> None:
    ctrl.add_signal(0, 1)
    sig = ctrl.active_signals[0]
    ctrl.set_selected_signal(sig)
    ctrl.remove_signal(sig)
    deps["plot"].reset_mock()
    ctrl.on_line_width_requested(3)
    deps["plot"].set_line_width.assert_not_called()


@pytest.mark.requirement("REQ-PLOT-120")
def test_set_selected_signal_passes_line_width_to_info_box(
    ctrl: AppController, deps: dict
) -> None:
    ctrl.add_signal(0, 1)
    sig = ctrl.active_signals[0]
    sig.line_width = 3
    ctrl.set_selected_signal(sig)
    deps["signal_info"].set_properties.assert_called_with("line", "circle", 3, "solid")


@pytest.mark.requirement("REQ-PLOT-140")
def test_set_multi_selected_passes_shared_line_width(ctrl: AppController, deps: dict) -> None:
    ctrl.add_signal(0, 1)
    ctrl.add_signal(0, 2)
    sigs = ctrl.active_signals
    for s in sigs:
        s.line_width = 2
    ctrl.set_multi_selected(sigs)
    deps["signal_info"].set_properties.assert_called_with("line", "circle", 2, "solid")


@pytest.mark.requirement("REQ-PLOT-140")
def test_set_multi_selected_none_width_when_mismatched(ctrl: AppController, deps: dict) -> None:
    ctrl.add_signal(0, 1)
    ctrl.add_signal(0, 2)
    sigs = ctrl.active_signals
    sigs[0].line_width = 1
    sigs[1].line_width = 3
    ctrl.set_multi_selected(sigs)
    call_args = deps["signal_info"].set_properties.call_args
    assert call_args[0][2] is None  # width arg is None


# ---------------------------------------------------------------------------
# on_line_style_requested
# ---------------------------------------------------------------------------

@pytest.mark.requirement("REQ-PLOT-120")
def test_on_line_style_requested_calls_plot(ctrl: AppController, deps: dict) -> None:
    ctrl.add_signal(0, 1)
    sig = ctrl.active_signals[0]
    ctrl.set_selected_signal(sig)
    deps["plot"].reset_mock()
    ctrl.on_line_style_requested("dashes")
    deps["plot"].set_line_style.assert_called_once_with(sig, "dashes")


@pytest.mark.requirement("REQ-PLOT-023")
def test_on_line_style_requested_ignored_for_inactive(ctrl: AppController, deps: dict) -> None:
    ctrl.add_signal(0, 1)
    sig = ctrl.active_signals[0]
    ctrl.set_selected_signal(sig)
    ctrl.remove_signal(sig)
    deps["plot"].reset_mock()
    ctrl.on_line_style_requested("dots")
    deps["plot"].set_line_style.assert_not_called()


@pytest.mark.requirement("REQ-PLOT-140")
def test_set_multi_selected_passes_none_style_when_mismatched(
    ctrl: AppController, deps: dict
) -> None:
    deps["loader"].load_signal.side_effect = [
        (_make_signal_data(), _make_metadata("a", ci=1)),
        (_make_signal_data(), _make_metadata("b", ci=2)),
    ]
    ctrl.add_signal(0, 1)
    ctrl.add_signal(0, 2)
    sigs = ctrl.active_signals
    sigs[0].line_style = "solid"
    sigs[1].line_style = "dashes"
    ctrl.set_multi_selected(sigs)
    call_args = deps["signal_info"].set_properties.call_args
    assert call_args[0][3] is None  # style arg is None


# ---------------------------------------------------------------------------
# set_selected_signals (PlotArea call)
# ---------------------------------------------------------------------------

@pytest.mark.requirement("REQ-PLOT-043")
def test_set_selected_signal_calls_plot_set_selected_signals(
    ctrl: AppController, deps: dict
) -> None:
    ctrl.add_signal(0, 1)
    sig = ctrl.active_signals[0]
    deps["plot"].reset_mock()
    ctrl.set_selected_signal(sig)
    deps["plot"].set_selected_signals.assert_called_once_with(
        [sig], all_signals=[sig], top_first=True
    )


@pytest.mark.requirement("REQ-PLOT-043")
def test_set_selected_signal_none_clears_selection(
    ctrl: AppController, deps: dict
) -> None:
    ctrl.add_signal(0, 1)
    sig = ctrl.active_signals[0]
    ctrl.set_selected_signal(sig)
    deps["plot"].reset_mock()
    ctrl.set_selected_signal(None)
    deps["plot"].set_selected_signals.assert_called_once_with(
        [], all_signals=[sig], top_first=True
    )


@pytest.mark.requirement("REQ-PLOT-043")
def test_set_multi_selected_passes_signals_in_active_order(
    ctrl: AppController, deps: dict
) -> None:
    deps["loader"].load_signal.side_effect = [
        (_make_signal_data(), _make_metadata("a", ci=1)),
        (_make_signal_data(), _make_metadata("b", ci=2)),
    ]
    ctrl.add_signal(0, 1)
    ctrl.add_signal(0, 2)
    sigs = ctrl.active_signals  # [a, b] — earliest first
    deps["plot"].reset_mock()
    ctrl.set_multi_selected(list(reversed(sigs)))  # pass in reverse order
    call_args = deps["plot"].set_selected_signals.call_args[0][0]
    assert call_args == sigs  # controller sorts by _active order



# ---------------------------------------------------------------------------
# snapshot_active_signals
# ---------------------------------------------------------------------------

@pytest.mark.requirement("REQ-FILE-061")
def test_snapshot_empty_when_no_signals(ctrl: AppController) -> None:
    assert ctrl.snapshot_active_signals() == []


@pytest.mark.requirement("REQ-FILE-061")
def test_snapshot_captures_one_signal(ctrl: AppController, deps: dict) -> None:
    deps["loader"].load_signal.return_value = (
        _make_signal_data(),
        _make_metadata("rpm", gi=0, ci=1),
    )
    ctrl.add_signal(0, 1)
    snaps = ctrl.snapshot_active_signals()
    assert len(snaps) == 1
    snap = snaps[0]
    assert snap.name == "rpm"
    assert len(snap.color) == 3
    assert snap.line_width == 1
    assert snap.line_style == "solid"
    assert snap.display_mode == "line"
    assert snap.marker_shape == "circle"
    assert snap.step_mode is False
    assert snap.enum_display_table is True
    assert snap.enum_display_cursor is False
    assert snap.enum_display_yaxis is False


@pytest.mark.requirement("REQ-FILE-061")
def test_snapshot_captures_multiple_signals_in_order(ctrl: AppController, deps: dict) -> None:
    deps["loader"].load_signal.side_effect = [
        (_make_signal_data(), _make_metadata("a", ci=1)),
        (_make_signal_data(), _make_metadata("b", ci=2)),
    ]
    ctrl.add_signal(0, 1)
    ctrl.add_signal(0, 2)
    snaps = ctrl.snapshot_active_signals()
    assert [s.name for s in snaps] == ["a", "b"]


@pytest.mark.requirement("REQ-FILE-061")
def test_snapshot_color_is_rgb_tuple(ctrl: AppController, deps: dict) -> None:
    ctrl.add_signal(0, 1)
    snap = ctrl.snapshot_active_signals()[0]
    r, g, b = snap.color
    assert all(0 <= v <= 255 for v in (r, g, b))


# ---------------------------------------------------------------------------
# find_signal_by_name
# ---------------------------------------------------------------------------

@pytest.mark.requirement("REQ-MDF-060")
def test_find_signal_by_name_delegates_to_loader(ctrl: AppController, deps: dict) -> None:
    meta = _make_metadata("speed", gi=0, ci=3)
    deps["loader"].find_signal_by_name.return_value = [meta]
    result = ctrl.find_signal_by_name("speed")
    deps["loader"].find_signal_by_name.assert_called_once_with("speed")
    assert result == [meta]


@pytest.mark.requirement("REQ-MDF-060")
def test_find_signal_by_name_returns_empty_when_not_found(ctrl: AppController, deps: dict) -> None:
    deps["loader"].find_signal_by_name.return_value = []
    assert ctrl.find_signal_by_name("no_such") == []


@pytest.mark.requirement("REQ-FILE-032")
def test_find_similar_signal_by_name_delegates_to_loader(ctrl: AppController, deps: dict) -> None:
    meta = _make_metadata("FZGG_NAB_AKT\\ETKC:1", gi=0, ci=3)
    deps["loader"].find_similar_signal_by_name.return_value = [meta]
    result = ctrl.find_similar_signal_by_name("FZGG_NAB_AKT\\XCP:1")
    deps["loader"].find_similar_signal_by_name.assert_called_once_with("FZGG_NAB_AKT\\XCP:1")
    assert result == [meta]


@pytest.mark.requirement("REQ-PLOT-162")
def test_find_signal_by_name_ignores_display_shortening(tmp_path, deps: dict) -> None:
    """Display-name shortening only affects the table's shown text
    (set_name_formatter) — lookup must still use the caller's exact,
    unshortened name string."""
    from mdf_viewer.settings import Settings
    s = Settings(path=tmp_path / "s.json")
    s.display_name_rule_enabled = True
    s.display_name_separator = "."
    s.display_name_direction = "right"
    s.display_name_segments = 1
    ctrl_with_settings = AppController(
        loader=deps["loader"],
        signal_browser=deps["browser"],
        plot_area=deps["plot"],
        active_signals_table=deps["table"],
        measurement_info_box=deps["info_box"],
        signal_info_box=deps["signal_info"],
        settings=s,
    )
    ctrl_with_settings.refresh_display_names()
    full_name = "ZF_DTI._.AutoDiagPosition.PosADP"
    meta = _make_metadata(full_name, gi=0, ci=1)
    deps["loader"].find_signal_by_name.return_value = [meta]

    result = ctrl_with_settings.find_signal_by_name(full_name)

    deps["loader"].find_signal_by_name.assert_called_once_with(full_name)
    assert result == [meta]


# ---------------------------------------------------------------------------
# Multi-measurement pool (#101)
# ---------------------------------------------------------------------------

def _make_pool_loader() -> MagicMock:
    loader = MagicMock()
    loader.channel_tree.return_value = []
    loader.measurement_info.return_value = _make_measurement_info()
    loader.load_signal.return_value = (_make_signal_data(), _make_metadata())
    loader.is_open = True
    return loader


def _make_ctrl_with_loaders(deps: dict, loaders: list) -> AppController:
    """Build an AppController whose loader_factory hands out *loaders* in order."""
    it = iter(loaders)
    return AppController(
        loader=deps["loader"],
        signal_browser=deps["browser"],
        plot_area=deps["plot"],
        active_signals_table=deps["table"],
        measurement_info_box=deps["info_box"],
        signal_info_box=deps["signal_info"],
        loader_factory=lambda: next(it),
    )


@pytest.mark.requirement("REQ-FILE-021")
def test_replace_measurements_populates_pool(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), _make_pool_loader()])
    result = ctrl2.replace_measurements(["a.mf4", "b.mf4"])
    assert ctrl2.measurement_count == 2
    assert len(result.succeeded) == 2
    assert not result.failed


@pytest.mark.requirement("REQ-FILE-027")
def test_replace_measurements_uses_load_order_short_names(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), _make_pool_loader()])
    result = ctrl2.replace_measurements(["run.mf4", "sub/run.mf4"])
    labels = [m.label for m in result.succeeded]
    assert labels == ["M1", "M2"]


@pytest.mark.requirement("REQ-FILE-027")
def test_add_after_close_never_reuses_a_vacated_default_name(deps: dict) -> None:
    """Regression: closing measurements used to let their default names get
    reused, colliding with a still-loaded one (found live-testing #103)."""
    ctrl2 = _make_ctrl_with_loaders(
        deps,
        [_make_pool_loader(), _make_pool_loader(), _make_pool_loader(),
         _make_pool_loader(), _make_pool_loader()],
    )
    ctrl2.replace_measurements(["a.mf4", "b.mf4", "c.mf4"])  # M1, M2, M3
    m1, m2, m3 = ctrl2.measurements
    ctrl2.rename_measurement(m1, "Bla")
    ctrl2.close_measurement(m1)  # only m2 (M2), m3 (M3) remain
    ctrl2.close_measurement(m2)  # only m3 (M3) remains

    result = ctrl2.add_measurements(["d.mf4", "e.mf4"])

    labels = [m.label for m in result.succeeded]
    assert labels == ["M4", "M5"]


@pytest.mark.requirement("REQ-FILE-027")
def test_load_order_counter_resets_on_replace(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(
        deps, [_make_pool_loader(), _make_pool_loader(), _make_pool_loader()],
    )
    ctrl2.replace_measurements(["a.mf4", "b.mf4"])  # M1, M2
    ctrl2.close_measurement(ctrl2.measurements[0])

    result = ctrl2.replace_measurements(["c.mf4"])  # fresh start

    labels = [m.label for m in result.succeeded]
    assert labels == ["M1"]


@pytest.mark.requirement("REQ-FILE-021")
def test_replace_measurements_discards_previous_pool(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(
        deps, [_make_pool_loader(), _make_pool_loader(), _make_pool_loader()],
    )
    ctrl2.replace_measurements(["a.mf4"])
    assert ctrl2.measurement_count == 1
    ctrl2.replace_measurements(["b.mf4", "c.mf4"])
    assert ctrl2.measurement_count == 2


@pytest.mark.requirement("REQ-FILE-023")
def test_replace_measurements_collects_failures(deps: dict) -> None:
    bad = MagicMock()
    bad.open.side_effect = MdfLoadError("bad file")
    good = _make_pool_loader()
    ctrl2 = _make_ctrl_with_loaders(deps, [bad, good])
    result = ctrl2.replace_measurements(["bad.mf4", "good.mf4"])
    assert len(result.succeeded) == 1
    assert len(result.failed) == 1
    assert result.failed[0][0] == "bad.mf4"
    assert ctrl2.measurement_count == 1


@pytest.mark.requirement("REQ-LOG-031")
def test_replace_measurements_logs_info_and_error(deps: dict, caplog) -> None:
    bad = MagicMock()
    bad.open.side_effect = MdfLoadError("bad file")
    good = _make_pool_loader()
    ctrl2 = _make_ctrl_with_loaders(deps, [bad, good])
    with caplog.at_level("INFO", logger="mdf_viewer.controller"):
        ctrl2.replace_measurements(["bad.mf4", "good.mf4"])
    messages = [r.message for r in caplog.records]
    assert any("Failed to open measurement 'bad.mf4'" in m for m in messages)
    assert any("Opened measurement 'good.mf4'" in m for m in messages)


@pytest.mark.requirement("REQ-FILE-021")
def test_replace_measurements_clears_current_tab_signals(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), _make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    ctrl2.add_signal(0, 1)
    assert ctrl2.active_signals != []
    ctrl2.replace_measurements(["b.mf4"])
    assert ctrl2.active_signals == []


@pytest.mark.requirement("REQ-FILE-022")
def test_add_measurements_does_not_touch_existing_signals(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), _make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    ctrl2.add_signal(0, 1)
    existing = ctrl2.active_signals
    ctrl2.add_measurements(["b.mf4"])
    assert ctrl2.measurement_count == 2
    assert ctrl2.active_signals == existing


@pytest.mark.requirement("REQ-FILE-024")
def test_add_measurements_failure_does_not_affect_existing_pool(deps: dict) -> None:
    bad = MagicMock()
    bad.open.side_effect = MdfLoadError("bad file")
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), bad])
    ctrl2.replace_measurements(["a.mf4"])
    result = ctrl2.add_measurements(["bad.mf4"])
    assert len(result.failed) == 1
    assert ctrl2.measurement_count == 1


@pytest.mark.requirement("REQ-LOG-031")
def test_add_measurements_logs_info_and_error(deps: dict, caplog) -> None:
    bad = MagicMock()
    bad.open.side_effect = MdfLoadError("bad file")
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), bad])
    ctrl2.replace_measurements(["a.mf4"])
    with caplog.at_level("INFO", logger="mdf_viewer.controller"):
        ctrl2.add_measurements(["bad.mf4"])
    assert any(
        "Failed to open measurement 'bad.mf4'" in r.message for r in caplog.records
    )


@pytest.mark.requirement("REQ-FILE-028")
def test_measurement_has_signals_true_when_active(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    (m1,) = ctrl2.measurements
    ctrl2.add_signal(0, 1, measurement=m1)
    assert ctrl2.measurement_has_signals(m1) is True


@pytest.mark.requirement("REQ-FILE-028")
def test_measurement_has_signals_false_when_none_active(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    (m1,) = ctrl2.measurements
    assert ctrl2.measurement_has_signals(m1) is False


@pytest.mark.requirement("REQ-FILE-028")
def test_measurement_has_signals_scoped_to_its_own_measurement(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), _make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    ctrl2.add_measurements(["b.mf4"])
    m1, m2 = ctrl2.measurements
    ctrl2.add_signal(0, 1, measurement=m1)
    assert ctrl2.measurement_has_signals(m2) is False


@pytest.mark.requirement("REQ-FILE-028")
def test_close_measurement_removes_only_its_own_signals(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), _make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    ctrl2.add_measurements(["b.mf4"])
    m1, m2 = ctrl2.measurements
    ctrl2.add_signal(0, 1, measurement=m1)
    ctrl2.add_signal(0, 2, measurement=m2)
    assert len(ctrl2.active_signals) == 2

    ctrl2.close_measurement(m1)

    assert ctrl2.measurement_count == 1
    assert ctrl2.measurements == [m2]
    remaining = ctrl2.active_signals
    assert len(remaining) == 1
    assert remaining[0].measurement is m2


@pytest.mark.requirement("REQ-LOG-032")
def test_close_measurement_logs_info(deps: dict, caplog) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    (m1,) = ctrl2.measurements
    with caplog.at_level("INFO", logger="mdf_viewer.controller"):
        ctrl2.close_measurement(m1)
    assert any(f"Closed measurement '{m1.label}'" in r.message for r in caplog.records)


@pytest.mark.requirement("REQ-PLOT-020")
def test_add_signal_duplicate_check_is_measurement_scoped(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), _make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    ctrl2.add_measurements(["b.mf4"])
    m1, m2 = ctrl2.measurements
    assert ctrl2.add_signal(0, 1, measurement=m1) is True
    # Same (group_index, channel_index) from a *different* measurement is not a duplicate.
    assert ctrl2.add_signal(0, 1, measurement=m2) is True
    assert len(ctrl2.active_signals) == 2


@pytest.mark.requirement("REQ-PLOT-020")
def test_add_signal_duplicate_check_still_applies_within_same_measurement(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    (m1,) = ctrl2.measurements
    assert ctrl2.add_signal(0, 1, measurement=m1) is True
    assert ctrl2.add_signal(0, 1, measurement=m1) is False
    assert len(ctrl2.active_signals) == 1


def test_add_signal_without_measurement_resolves_sole_pool_entry(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    (m1,) = ctrl2.measurements
    ctrl2.add_signal(0, 1)
    assert ctrl2.active_signals[0].measurement is m1


@pytest.mark.requirement("REQ-FILE-031")
def test_find_signal_by_name_searches_pool_union(deps: dict) -> None:
    loader_a = _make_pool_loader()
    loader_b = _make_pool_loader()
    meta_a = _make_metadata("speed", gi=0, ci=1)
    meta_b = _make_metadata("speed", gi=0, ci=5)
    loader_a.find_signal_by_name.return_value = [meta_a]
    loader_b.find_signal_by_name.return_value = [meta_b]
    ctrl2 = _make_ctrl_with_loaders(deps, [loader_a, loader_b])
    ctrl2.replace_measurements(["a.mf4"])
    ctrl2.add_measurements(["b.mf4"])

    result = ctrl2.find_signal_by_name("speed")

    assert result == [meta_a, meta_b]


@pytest.mark.requirement("REQ-FILE-031")
def test_find_signal_locations_by_name_tags_each_candidate(deps: dict) -> None:
    loader_a = _make_pool_loader()
    loader_b = _make_pool_loader()
    meta_a = _make_metadata("speed", gi=0, ci=1)
    meta_b = _make_metadata("speed", gi=0, ci=5)
    loader_a.find_signal_by_name.return_value = [meta_a]
    loader_b.find_signal_by_name.return_value = [meta_b]
    ctrl2 = _make_ctrl_with_loaders(deps, [loader_a, loader_b])
    ctrl2.replace_measurements(["a.mf4"])
    ctrl2.add_measurements(["b.mf4"])
    m1, m2 = ctrl2.measurements

    result = ctrl2.find_signal_locations_by_name("speed")

    assert result == [(m1, meta_a), (m2, meta_b)]


def test_find_signal_locations_by_name_empty_pool(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [])
    assert ctrl2.find_signal_locations_by_name("speed") == []


@pytest.mark.requirement("REQ-FILE-032")
def test_find_similar_signal_locations_by_name_tags_each_candidate(deps: dict) -> None:
    loader_a = _make_pool_loader()
    meta_a = _make_metadata("a\\ETKC:1", gi=0, ci=1)
    loader_a.find_similar_signal_by_name.return_value = [meta_a]
    ctrl2 = _make_ctrl_with_loaders(deps, [loader_a])
    ctrl2.replace_measurements(["a.mf4"])
    (m1,) = ctrl2.measurements

    result = ctrl2.find_similar_signal_locations_by_name("a\\XCP:1")

    assert result == [(m1, meta_a)]


# ---------------------------------------------------------------------------
# X-Axis Signal tab candidates/loading/promotion (#86)
# ---------------------------------------------------------------------------

@pytest.mark.requirement("REQ-XAXIS-012")
def test_candidate_axis_signals_across_pool(deps: dict) -> None:
    from mdf_viewer.model.mdf_loader import ChannelGroupInfo

    loader_a = _make_pool_loader()
    loader_b = _make_pool_loader()
    meta_a = _make_metadata("speed", gi=0, ci=1)
    meta_b = _make_metadata("distance", gi=0, ci=2)
    loader_a.channel_tree.return_value = [ChannelGroupInfo(name="G1", index=0, channels=(meta_a,))]
    loader_b.channel_tree.return_value = [ChannelGroupInfo(name="G1", index=0, channels=(meta_b,))]
    ctrl2 = _make_ctrl_with_loaders(deps, [loader_a, loader_b])
    ctrl2.replace_measurements(["a.mf4"])
    ctrl2.add_measurements(["b.mf4"])
    m1, m2 = ctrl2.measurements

    result = ctrl2.candidate_axis_signals()

    assert result == [(m1, meta_a), (m2, meta_b)]


def test_candidate_axis_signals_empty_pool(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [])
    assert ctrl2.candidate_axis_signals() == []


@pytest.mark.requirement("REQ-XAXIS-012")
def test_load_axis_signal_returns_unplotted_active_signal(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    (m1,) = ctrl2.measurements
    meta = _make_metadata("distance", gi=0, ci=3)

    result = ctrl2.load_axis_signal(m1, meta)

    assert result.measurement is m1
    assert result.curve is None
    assert result.view_box is None
    assert result not in ctrl2.active_signals  # never added to any tab


def test_load_axis_signal_propagates_load_error(deps: dict) -> None:
    loader = _make_pool_loader()
    loader.load_signal.side_effect = MdfLoadError("not numeric")
    ctrl2 = _make_ctrl_with_loaders(deps, [loader])
    ctrl2.replace_measurements(["a.mf4"])
    (m1,) = ctrl2.measurements
    meta = _make_metadata("text_channel", gi=0, ci=4)

    with pytest.raises(MdfLoadError):
        ctrl2.load_axis_signal(m1, meta)


@pytest.mark.requirement("REQ-XAXIS-017")
def test_promote_signal_to_xaxis_tab_keeps_original_in_current_tab(ctrl: AppController) -> None:
    ctrl.add_signal(0, 1)
    (active,) = ctrl.active_signals

    result = ctrl.promote_signal_to_xaxis_tab(active)

    assert result is not active
    assert active in ctrl.active_signals
    assert result not in ctrl.active_signals


@pytest.mark.requirement("REQ-XAXIS-017")
def test_promote_signal_to_xaxis_tab_returns_a_fresh_clone(
    ctrl: AppController, deps: dict
) -> None:
    ctrl.add_signal(0, 1)
    (active,) = ctrl.active_signals
    active.curve = MagicMock()
    active.view_box = MagicMock()

    result = ctrl.promote_signal_to_xaxis_tab(active)

    deps["plot"].remove_signal.assert_not_called()
    assert active.curve is not None
    assert active.view_box is not None
    assert result.curve is None
    assert result.view_box is None
    assert result.data is active.data
    assert result.metadata is active.metadata


def test_measurement_count_and_measurements_are_empty_initially(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [])
    assert ctrl2.measurement_count == 0
    assert ctrl2.measurements == []


@pytest.mark.requirement("REQ-BROWSER-050")
def test_measurement_at_returns_pool_entry(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), _make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    ctrl2.add_measurements(["b.mf4"])
    m1, m2 = ctrl2.measurements
    assert ctrl2.measurement_at(0) is m1
    assert ctrl2.measurement_at(1) is m2


def test_measurement_at_out_of_range_returns_none(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [])
    assert ctrl2.measurement_at(0) is None
    assert ctrl2.measurement_at(-1) is None


@pytest.mark.requirement("REQ-BROWSER-010")
def test_replace_measurements_populates_browser_with_every_measurement(deps: dict) -> None:
    loader_a, loader_b = _make_pool_loader(), _make_pool_loader()
    groups_a, groups_b = [object()], [object()]
    loader_a.channel_tree.return_value = groups_a
    loader_b.channel_tree.return_value = groups_b
    ctrl2 = _make_ctrl_with_loaders(deps, [loader_a, loader_b])
    ctrl2.replace_measurements(["run1.mf4", "run2.mf4"])
    deps["browser"].populate_all.assert_called_with([("M1", groups_a, False), ("M2", groups_b, False)])


@pytest.mark.requirement("REQ-BROWSER-010")
def test_add_measurements_repopulates_browser_with_every_measurement(deps: dict) -> None:
    loader_a, loader_b = _make_pool_loader(), _make_pool_loader()
    groups_a, groups_b = [object()], [object()]
    loader_a.channel_tree.return_value = groups_a
    loader_b.channel_tree.return_value = groups_b
    ctrl2 = _make_ctrl_with_loaders(deps, [loader_a, loader_b])
    ctrl2.replace_measurements(["run1.mf4"])
    deps["browser"].populate_all.reset_mock()
    ctrl2.add_measurements(["run2.mf4"])
    deps["browser"].populate_all.assert_called_once_with([("M1", groups_a, False), ("M2", groups_b, False)])


@pytest.mark.requirement("REQ-FILE-028")
def test_close_measurement_updates_browser_to_remaining_measurement(deps: dict) -> None:
    loader_a = _make_pool_loader()
    loader_b = _make_pool_loader()
    groups_b = [object()]
    loader_b.channel_tree.return_value = groups_b
    ctrl2 = _make_ctrl_with_loaders(deps, [loader_a, loader_b])
    ctrl2.replace_measurements(["a.mf4"])
    ctrl2.add_measurements(["b.mf4"])
    m1, m2 = ctrl2.measurements

    ctrl2.close_measurement(m1)

    deps["browser"].populate_all.assert_called_with([(m2.label, groups_b, False)])


@pytest.mark.requirement("REQ-FILE-028")
def test_close_last_measurement_empties_browser(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    (m1,) = ctrl2.measurements
    deps["browser"].populate_all.reset_mock()

    ctrl2.close_measurement(m1)

    deps["browser"].populate_all.assert_called_with([])


@pytest.mark.requirement("REQ-PLOT-301")
def test_replace_measurements_refreshes_axes_on_every_tab(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader()])
    plot2, table2 = MagicMock(), MagicMock()
    ctrl2.create_tab(plot2, table2)

    ctrl2.replace_measurements(["a.mf4"])

    deps["plot"].refresh_measurement_axes.assert_called_with(ctrl2.measurements, False)
    plot2.refresh_measurement_axes.assert_called_with(ctrl2.measurements, False)


@pytest.mark.requirement("REQ-PLOT-301")
def test_add_measurements_refreshes_axes_on_every_tab(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), _make_pool_loader()])
    plot2, table2 = MagicMock(), MagicMock()
    ctrl2.create_tab(plot2, table2)
    ctrl2.replace_measurements(["a.mf4"])
    deps["plot"].refresh_measurement_axes.reset_mock()
    plot2.refresh_measurement_axes.reset_mock()

    ctrl2.add_measurements(["b.mf4"])

    deps["plot"].refresh_measurement_axes.assert_called_with(ctrl2.measurements, False)
    plot2.refresh_measurement_axes.assert_called_with(ctrl2.measurements, False)


@pytest.mark.requirement("REQ-PLOT-301")
def test_close_measurement_refreshes_axes_on_every_tab(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader()])
    plot2, table2 = MagicMock(), MagicMock()
    ctrl2.create_tab(plot2, table2)
    ctrl2.replace_measurements(["a.mf4"])
    (m1,) = ctrl2.measurements
    deps["plot"].refresh_measurement_axes.reset_mock()
    plot2.refresh_measurement_axes.reset_mock()

    ctrl2.close_measurement(m1)

    deps["plot"].refresh_measurement_axes.assert_called_with([], False)
    plot2.refresh_measurement_axes.assert_called_with([], False)


@pytest.mark.requirement("REQ-FILE-024")
def test_load_file_does_not_orphan_signals_in_a_non_current_tab(deps: dict) -> None:
    """Regression: load_file() used to bypass close_measurement()'s per-tab
    teardown entirely, so a discarded measurement's signals in any tab
    other than the current one were left referencing a measurement no
    longer in the pool (#147)."""
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    (m1,) = ctrl2.measurements
    plot2, table2 = MagicMock(), MagicMock()
    ctrl2.create_tab(plot2, table2)  # now active
    ctrl2.switch_tab(0)
    ctrl2.add_signal(0, 1, measurement=m1)  # lands in tab 0, not the active tab
    ctrl2.switch_tab(1)

    ctrl2.load_file("b.mf4")

    assert ctrl2._workspaces[0].active == []


@pytest.mark.requirement("REQ-FILE-024")
def test_replace_measurements_does_not_orphan_signals_in_a_non_current_tab(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), _make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    (m1,) = ctrl2.measurements
    plot2, table2 = MagicMock(), MagicMock()
    ctrl2.create_tab(plot2, table2)
    ctrl2.switch_tab(0)
    ctrl2.add_signal(0, 1, measurement=m1)
    ctrl2.switch_tab(1)

    ctrl2.replace_measurements(["b.mf4"])

    assert ctrl2._workspaces[0].active == []


# ---------------------------------------------------------------------------
# Virtual measurements (#147)
# ---------------------------------------------------------------------------

def _make_virtual_loader(owner_plugin: str = "test_plugin"):
    from mdf_viewer.model.virtual_measurement_loader import VirtualMeasurementLoader

    return VirtualMeasurementLoader(owner_plugin=owner_plugin)


@pytest.mark.requirement("REQ-PLUGIN-292")
def test_add_virtual_measurement_appends_to_pool(ctrl: AppController) -> None:
    loader = _make_virtual_loader()
    measurement = ctrl.add_virtual_measurement(loader, label="Stats", owner_plugin="test_plugin")
    assert ctrl.measurements == [measurement]
    assert measurement.owner_plugin == "test_plugin"
    assert measurement.label == "Stats"


def test_add_virtual_measurement_disambiguates_label_collision(ctrl: AppController) -> None:
    ctrl.add_virtual_measurement(_make_virtual_loader(), label="Stats", owner_plugin="test_plugin")
    second = ctrl.add_virtual_measurement(_make_virtual_loader(), label="Stats", owner_plugin="test_plugin")
    assert second.label == "Stats (2)"


@pytest.mark.requirement("REQ-PLUGIN-630")
def test_add_virtual_measurement_keeps_registered_label_through_disambiguation(
    ctrl: AppController,
) -> None:
    """The shown label can become "Stats (2)", but the label the plugin
    registered is kept as the measurement's saved identity (#190)."""
    ctrl.add_virtual_measurement(_make_virtual_loader(), label="Stats", owner_plugin="test_plugin")
    second = ctrl.add_virtual_measurement(_make_virtual_loader(), label="Stats", owner_plugin="test_plugin")
    assert second.label == "Stats (2)"
    assert second.registered_label == "Stats"


@pytest.mark.requirement("REQ-PLUGIN-630")
def test_registered_label_survives_a_user_rename(ctrl: AppController) -> None:
    m = ctrl.add_virtual_measurement(_make_virtual_loader(), label="Stats", owner_plugin="test_plugin")
    assert ctrl.rename_measurement(m, "My Stats")
    assert m.label == "My Stats"
    assert m.registered_label == "Stats"


def test_add_virtual_measurement_sets_primary_when_pool_was_empty(ctrl: AppController) -> None:
    measurement = ctrl.add_virtual_measurement(_make_virtual_loader(), label="Stats", owner_plugin="p")
    assert ctrl.primary_measurement is measurement


def test_add_virtual_measurement_does_not_disturb_existing_primary(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    (m1,) = ctrl2.measurements
    ctrl2.add_virtual_measurement(_make_virtual_loader(), label="Stats", owner_plugin="p")
    assert ctrl2.primary_measurement is m1


def test_add_virtual_measurement_refreshes_signal_browser(ctrl: AppController, deps: dict) -> None:
    deps["browser"].populate_all.reset_mock()
    ctrl.add_virtual_measurement(_make_virtual_loader(), label="Stats", owner_plugin="p")
    deps["browser"].populate_all.assert_called_once()


@pytest.mark.requirement("REQ-PLUGIN-301")
def test_remove_virtual_measurements_for_removes_only_that_plugins_measurements(
    ctrl: AppController,
) -> None:
    a = ctrl.add_virtual_measurement(_make_virtual_loader("plugin_a"), label="A", owner_plugin="plugin_a")
    b = ctrl.add_virtual_measurement(_make_virtual_loader("plugin_b"), label="B", owner_plugin="plugin_b")

    ctrl.remove_virtual_measurements_for("plugin_a")

    assert ctrl.measurements == [b]


@pytest.mark.requirement("REQ-PLUGIN-301")
def test_remove_virtual_measurements_for_emits_measurement_closed(ctrl: AppController) -> None:
    ctrl.add_virtual_measurement(_make_virtual_loader("plugin_a"), label="A", owner_plugin="plugin_a")
    seen = []
    ctrl.events.measurement_closed.connect(seen.append)

    ctrl.remove_virtual_measurements_for("plugin_a")

    assert len(seen) == 1
    assert seen[0].is_virtual is True
    assert seen[0].owner_plugin == "plugin_a"


def test_remove_virtual_measurements_for_unknown_plugin_is_a_noop(ctrl: AppController) -> None:
    measurement = ctrl.add_virtual_measurement(_make_virtual_loader("plugin_a"), label="A", owner_plugin="plugin_a")
    ctrl.remove_virtual_measurements_for("someone_else")
    assert ctrl.measurements == [measurement]


@pytest.mark.requirement("REQ-VMEAS-440")
def test_replace_single_measurement_rejects_a_virtual_measurement(ctrl: AppController) -> None:
    measurement = ctrl.add_virtual_measurement(_make_virtual_loader("p"), label="Virtual", owner_plugin="p")

    result = ctrl.replace_single_measurement(measurement, "real.mf4")

    assert result.succeeded == []
    assert len(result.failed) == 1
    assert measurement.owner_plugin == "p"  # untouched
    assert ctrl.measurements == [measurement]


# ---------------------------------------------------------------------------
# Growing a Registered Virtual Measurement (#162)
# ---------------------------------------------------------------------------

def test_find_measurement_by_loader_returns_none_when_not_registered(ctrl: AppController) -> None:
    loader = _make_virtual_loader()
    assert ctrl.find_measurement_by_loader(loader) is None


def test_find_measurement_by_loader_finds_registered_measurement(ctrl: AppController) -> None:
    loader = _make_virtual_loader()
    measurement = ctrl.add_virtual_measurement(loader, label="Stats", owner_plugin="p")
    assert ctrl.find_measurement_by_loader(loader) is measurement


def test_notify_virtual_measurement_changed_on_unregistered_loader_is_a_noop(
    ctrl: AppController, deps: dict
) -> None:
    loader = _make_virtual_loader()
    deps["browser"].populate_all.reset_mock()
    seen = []
    ctrl.events.measurement_updated.connect(seen.append)

    ctrl.notify_virtual_measurement_changed(loader, "derived", "attached")

    deps["browser"].populate_all.assert_not_called()
    assert seen == []


@pytest.mark.requirement("REQ-PLUGIN-520")
def test_notify_virtual_measurement_changed_attach_refreshes_browser_and_emits(
    ctrl: AppController, deps: dict
) -> None:
    loader = _make_virtual_loader()
    ctrl.add_virtual_measurement(loader, label="Stats", owner_plugin="p")
    _attach_virtual_signal(loader, name="derived")
    deps["browser"].populate_all.reset_mock()
    seen = []
    ctrl.events.measurement_updated.connect(seen.append)

    ctrl.notify_virtual_measurement_changed(loader, "derived", "attached")

    deps["browser"].populate_all.assert_called_once()
    assert len(seen) == 1
    assert seen[0].signal_name == "derived"
    assert seen[0].change == "attached"
    assert seen[0].is_virtual is True


@pytest.mark.requirement("REQ-VMEAS-135")
def test_notify_virtual_measurement_changed_detach_removes_plotted_instance(
    ctrl: AppController,
) -> None:
    loader = _make_virtual_loader()
    measurement = ctrl.add_virtual_measurement(loader, label="Stats", owner_plugin="p")
    _attach_virtual_signal(loader, name="derived")
    ctrl.add_signal(0, 0, measurement=measurement)
    assert ctrl.current_workspace.active != []

    ctrl.notify_virtual_measurement_changed(loader, "derived", "detached", channel_index=0)

    assert ctrl.current_workspace.active == []


@pytest.mark.requirement("REQ-VMEAS-135")
def test_notify_virtual_measurement_changed_detach_does_not_orphan_signals_in_a_non_current_tab(
    deps: dict,
) -> None:
    """Regression: a shortcut implementation looping over self._workspaces
    and calling remove_signals() directly (instead of swapping
    _active_tab_index first) would silently no-op on every non-current
    tab, leaking an ActiveSignal/curve (#120 leak class)."""
    ctrl2 = _make_ctrl_with_loaders(deps, [])
    loader = _make_virtual_loader()
    measurement = ctrl2.add_virtual_measurement(loader, label="Stats", owner_plugin="p")
    _attach_virtual_signal(loader, name="derived")
    plot2, table2 = MagicMock(), MagicMock()
    ctrl2.create_tab(plot2, table2)  # now active
    ctrl2.switch_tab(0)
    ctrl2.add_signal(0, 0, measurement=measurement)  # lands in tab 0, not the active tab
    ctrl2.switch_tab(1)

    ctrl2.notify_virtual_measurement_changed(loader, "derived", "detached", channel_index=0)

    assert ctrl2._workspaces[0].active == []


def test_notify_virtual_measurement_changed_detach_leaves_other_channel_indices_untouched(
    ctrl: AppController,
) -> None:
    loader = _make_virtual_loader()
    measurement = ctrl.add_virtual_measurement(loader, label="Stats", owner_plugin="p")
    _attach_virtual_signal(loader, name="a")
    _attach_virtual_signal(loader, name="b")
    ctrl.add_signal(0, 0, measurement=measurement)
    ctrl.add_signal(0, 1, measurement=measurement)
    assert len(ctrl.current_workspace.active) == 2

    ctrl.notify_virtual_measurement_changed(loader, "a", "detached", channel_index=0)

    assert len(ctrl.current_workspace.active) == 1
    assert ctrl.current_workspace.active[0].metadata.channel_index == 1


# ---------------------------------------------------------------------------
# Primary Measurement and rename (#103)
# ---------------------------------------------------------------------------

@pytest.mark.requirement("REQ-PLOT-317")
def test_primary_measurement_defaults_to_first_loaded(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), _make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4", "b.mf4"])
    m1, m2 = ctrl2.measurements
    assert ctrl2.primary_measurement is m1


@pytest.mark.requirement("REQ-PLOT-317")
def test_primary_measurement_none_when_nothing_loaded(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [])
    assert ctrl2.primary_measurement is None


@pytest.mark.requirement("REQ-PLOT-319")
def test_set_primary_measurement_reorders_axis_push(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), _make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4", "b.mf4"])
    m1, m2 = ctrl2.measurements

    ctrl2.set_primary_measurement(m2)

    assert ctrl2.primary_measurement is m2
    deps["plot"].refresh_measurement_axes.assert_called_with([m2, m1], False)


@pytest.mark.requirement("REQ-PLOT-317")
def test_set_primary_measurement_ignores_unknown_measurement(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    (m1,) = ctrl2.measurements
    foreign = LoadedMeasurement(loader=_make_pool_loader(), info=_make_measurement_info(), label="X")

    ctrl2.set_primary_measurement(foreign)

    assert ctrl2.primary_measurement is m1


@pytest.mark.requirement("REQ-PLOT-321")
def test_close_measurement_reassigns_primary_to_first_loaded_remainder(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(
        deps, [_make_pool_loader(), _make_pool_loader(), _make_pool_loader()],
    )
    ctrl2.replace_measurements(["a.mf4"])
    ctrl2.add_measurements(["b.mf4", "c.mf4"])
    m1, m2, m3 = ctrl2.measurements
    assert ctrl2.primary_measurement is m1

    ctrl2.close_measurement(m1)

    assert ctrl2.primary_measurement is m2


@pytest.mark.requirement("REQ-PLOT-321")
def test_close_last_measurement_leaves_no_primary(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    (m1,) = ctrl2.measurements

    ctrl2.close_measurement(m1)

    assert ctrl2.primary_measurement is None


@pytest.mark.requirement("REQ-PLOT-321")
def test_closing_non_primary_measurement_leaves_primary_unchanged(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), _make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    ctrl2.add_measurements(["b.mf4"])
    m1, m2 = ctrl2.measurements

    ctrl2.close_measurement(m2)

    assert ctrl2.primary_measurement is m1


@pytest.mark.requirement("REQ-PLOT-322")
def test_replace_measurements_resets_primary_to_first_of_new_set(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(
        deps, [_make_pool_loader(), _make_pool_loader(), _make_pool_loader()],
    )
    ctrl2.replace_measurements(["a.mf4"])
    ctrl2.add_measurements(["b.mf4"])
    m1, m2 = ctrl2.measurements
    ctrl2.set_primary_measurement(m2)
    assert ctrl2.primary_measurement is m2

    ctrl2.replace_measurements(["c.mf4"])

    (m3,) = ctrl2.measurements
    assert ctrl2.primary_measurement is m3


@pytest.mark.requirement("REQ-PLOT-322")
def test_add_measurements_does_not_change_existing_primary(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), _make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    (m1,) = ctrl2.measurements

    ctrl2.add_measurements(["b.mf4"])

    assert ctrl2.primary_measurement is m1


@pytest.mark.requirement("REQ-PLOT-317")
def test_add_measurements_establishes_primary_when_pool_was_empty(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader()])
    assert ctrl2.primary_measurement is None

    ctrl2.add_measurements(["a.mf4"])

    (m1,) = ctrl2.measurements
    assert ctrl2.primary_measurement is m1


@pytest.mark.requirement("REQ-FILE-027")
def test_rename_measurement_succeeds(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    (m1,) = ctrl2.measurements

    assert ctrl2.rename_measurement(m1, "Engine Run") is True
    assert m1.label == "Engine Run"


@pytest.mark.requirement("REQ-FILE-027")
def test_rename_measurement_rejects_duplicate(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), _make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    ctrl2.add_measurements(["b.mf4"])
    m1, m2 = ctrl2.measurements

    assert ctrl2.rename_measurement(m2, "M1") is False
    assert m2.label == "M2"


@pytest.mark.requirement("REQ-FILE-027")
def test_rename_measurement_allows_renaming_to_its_own_current_name(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    (m1,) = ctrl2.measurements

    assert ctrl2.rename_measurement(m1, "M1") is True
    assert m1.label == "M1"


# ---------------------------------------------------------------------------
# Measurement Synchronization (#102)
# ---------------------------------------------------------------------------

@pytest.mark.requirement("REQ-PLOT-310")
def test_toggle_measurements_synchronized_flips_state(ctrl: AppController) -> None:
    assert ctrl.is_measurements_synchronized is False
    ctrl.toggle_measurements_synchronized()
    assert ctrl.is_measurements_synchronized is True
    ctrl.toggle_measurements_synchronized()
    assert ctrl.is_measurements_synchronized is False


@pytest.mark.requirement("REQ-PLOT-313")
def test_toggle_measurements_synchronized_reaches_every_tab(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), _make_pool_loader()])
    plot2, table2 = MagicMock(), MagicMock()
    ctrl2.create_tab(plot2, table2)
    ctrl2.replace_measurements(["a.mf4", "b.mf4"])
    deps["plot"].refresh_measurement_axes.reset_mock()
    plot2.refresh_measurement_axes.reset_mock()

    ctrl2.toggle_measurements_synchronized()

    deps["plot"].refresh_measurement_axes.assert_called_with(ctrl2.measurements, True)
    plot2.refresh_measurement_axes.assert_called_with(ctrl2.measurements, True)


@pytest.mark.requirement("REQ-PLOT-310")
def test_replace_measurements_resets_synchronized_state(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), _make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    ctrl2.toggle_measurements_synchronized()
    assert ctrl2.is_measurements_synchronized is True

    ctrl2.replace_measurements(["b.mf4"])

    assert ctrl2.is_measurements_synchronized is False


@pytest.mark.requirement("REQ-PLOT-315")
def test_add_measurements_does_not_reset_synchronized_state(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), _make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    ctrl2.toggle_measurements_synchronized()
    assert ctrl2.is_measurements_synchronized is True

    ctrl2.add_measurements(["b.mf4"])

    assert ctrl2.is_measurements_synchronized is True


# ---------------------------------------------------------------------------
# Replace a Single Measurement (#122)
# ---------------------------------------------------------------------------

@pytest.mark.requirement("REQ-FILE-103")
def test_replace_single_measurement_preserves_identity(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(
        deps, [_make_pool_loader(), _make_pool_loader(), _make_pool_loader(), _make_pool_loader()],
    )
    ctrl2.replace_measurements(["a.mf4", "b.mf4", "c.mf4"])
    m1, m2, m3 = ctrl2.measurements
    ctrl2.rename_measurement(m2, "Baseline")
    m2.offset_s = 5.0
    ctrl2.set_primary_measurement(m2)
    ctrl2.toggle_measurements_synchronized()

    result = ctrl2.replace_single_measurement(m2, "corrected.mf4")

    assert result.succeeded == [m2]
    assert not result.failed
    assert ctrl2.measurements == [m1, m2, m3]
    assert m2.label == "Baseline"
    assert m2.offset_s == 5.0
    assert ctrl2.primary_measurement is m2
    assert ctrl2.is_measurements_synchronized is True


@pytest.mark.requirement("REQ-FILE-104")
def test_replace_single_measurement_does_not_affect_other_measurements(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(
        deps, [_make_pool_loader(), _make_pool_loader(), _make_pool_loader()],
    )
    ctrl2.replace_measurements(["a.mf4", "b.mf4"])
    m1, m2 = ctrl2.measurements
    m1_loader = m1.loader
    ctrl2.add_signal(0, 1, measurement=m1)
    existing_signal = ctrl2.active_signals[0]

    ctrl2.replace_single_measurement(m2, "corrected.mf4")

    assert ctrl2.measurements[0] is m1
    assert m1.loader is m1_loader
    assert ctrl2.active_signals == [existing_signal]


@pytest.mark.requirement("REQ-FILE-104")
def test_replace_single_measurement_removes_only_its_own_signals_across_tabs(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(
        deps, [_make_pool_loader(), _make_pool_loader(), _make_pool_loader()],
    )
    ctrl2.replace_measurements(["a.mf4", "b.mf4"])
    m1, m2 = ctrl2.measurements
    ctrl2.add_signal(0, 1, measurement=m1)
    ctrl2.add_signal(0, 2, measurement=m2)
    plot2, table2 = MagicMock(), MagicMock()
    ctrl2.create_tab(plot2, table2)  # tab 1 now active
    ctrl2.add_signal(0, 3, measurement=m2)
    ctrl2.switch_tab(0)
    assert len(ctrl2._workspaces[0].active) == 2
    assert len(ctrl2._workspaces[1].active) == 1

    ctrl2.replace_single_measurement(m2, "corrected.mf4")

    assert [s.measurement for s in ctrl2._workspaces[0].active] == [m1]
    assert ctrl2._workspaces[1].active == []


@pytest.mark.requirement("REQ-FILE-106")
def test_replace_single_measurement_failure_leaves_measurement_untouched(deps: dict) -> None:
    bad = MagicMock()
    bad.open.side_effect = MdfLoadError("bad file")
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), _make_pool_loader(), bad])
    ctrl2.replace_measurements(["a.mf4", "b.mf4"])
    m1, m2 = ctrl2.measurements
    m2_loader = m2.loader
    ctrl2.add_signal(0, 1, measurement=m2)
    existing_signal = ctrl2.active_signals[0]

    result = ctrl2.replace_single_measurement(m2, "bad.mf4")

    assert len(result.failed) == 1
    assert result.failed[0][0] == "bad.mf4"
    assert not result.succeeded
    assert ctrl2.measurements == [m1, m2]
    assert m2.loader is m2_loader
    assert ctrl2.active_signals == [existing_signal]


@pytest.mark.requirement("REQ-FILE-100")
def test_replace_single_measurement_unknown_measurement_is_noop(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), _make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    foreign = LoadedMeasurement(loader=_make_pool_loader(), info=_make_measurement_info(), label="X")

    result = ctrl2.replace_single_measurement(foreign, "b.mf4")

    assert not result.succeeded
    assert not result.failed
    assert ctrl2.measurement_count == 1


@pytest.mark.requirement("REQ-FILE-104")
def test_snapshot_measurement_signals_scoped_to_one_measurement(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), _make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4", "b.mf4"])
    m1, m2 = ctrl2.measurements
    ctrl2.add_signal(0, 1, measurement=m1)
    ctrl2.add_signal(0, 2, measurement=m2)

    snapshots = ctrl2.snapshot_measurement_signals(m2)

    assert list(snapshots.keys()) == [0]
    (snap,) = snapshots[0]
    assert snap.measurement is m2


@pytest.mark.requirement("REQ-FILE-031")
def test_on_measurement_offset_changed_refreshes_only_that_measurements_signals(
    deps: dict,
) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), _make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    ctrl2.add_measurements(["b.mf4"])
    m1, m2 = ctrl2.measurements
    ctrl2.add_signal(0, 1, measurement=m1)
    ctrl2.add_signal(0, 1, measurement=m2)
    sig1, sig2 = ctrl2.active_signals
    deps["plot"].refresh_signal_data.reset_mock()

    ctrl2.on_measurement_offset_changed(m1)

    deps["plot"].refresh_signal_data.assert_called_once_with(sig1)


@pytest.mark.requirement("REQ-FILE-031")
def test_on_measurement_offset_changed_reaches_every_tab(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    (m1,) = ctrl2.measurements

    plot2, table2 = MagicMock(), MagicMock()
    ctrl2.create_tab(plot2, table2)
    ctrl2.add_signal(0, 1, measurement=m1)
    (sig_in_tab2,) = ctrl2.active_signals

    ctrl2.on_measurement_offset_changed(m1)

    plot2.refresh_signal_data.assert_called_once_with(sig_in_tab2)


@pytest.mark.requirement("REQ-XAXIS-072")
def test_on_measurement_offset_changed_axis_signal_refreshes_every_other_signal(
    deps: dict,
) -> None:
    """When the changed measurement is the tab's own axis signal's
    measurement, every other active signal in that tab refreshes (its Y
    value shifted), even though none of them belong to that measurement
    themselves — not just the ones directly matching it (REQ-XAXIS-071's
    plain case, covered by the tests above)."""
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), _make_pool_loader()])
    ctrl2.replace_measurements(["axis.mf4"])
    ctrl2.add_measurements(["other.mf4"])
    axis_measurement, other_measurement = ctrl2.measurements

    plot2, table2 = MagicMock(), MagicMock()
    axis_signal = _make_active(name="axis", measurement=axis_measurement)
    ctrl2.create_xaxis_tab(plot2, table2, axis_signal)
    ctrl2.add_signal(0, 1, measurement=other_measurement)
    (other_signal,) = ctrl2.active_signals
    plot2.refresh_signal_data.reset_mock()

    ctrl2.on_measurement_offset_changed(axis_measurement)

    plot2.refresh_signal_data.assert_called_once_with(other_signal)


@pytest.mark.requirement("REQ-XAXIS-071")
def test_on_measurement_offset_changed_xaxis_tab_non_axis_signal_refreshes_only_itself(
    deps: dict,
) -> None:
    """A non-axis signal's own measurement offset changing in an X-Axis
    Signal tab behaves like the plain case — only that signal refreshes."""
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), _make_pool_loader()])
    ctrl2.replace_measurements(["axis.mf4"])
    ctrl2.add_measurements(["other.mf4"])
    axis_measurement, other_measurement = ctrl2.measurements

    plot2, table2 = MagicMock(), MagicMock()
    axis_signal = _make_active(name="axis", measurement=axis_measurement)
    ctrl2.create_xaxis_tab(plot2, table2, axis_signal)
    ctrl2.add_signal(0, 1, measurement=other_measurement)
    (other_signal,) = ctrl2.active_signals
    plot2.refresh_signal_data.reset_mock()

    ctrl2.on_measurement_offset_changed(other_measurement)

    plot2.refresh_signal_data.assert_called_once_with(other_signal)


# ---------------------------------------------------------------------------
# restore_signals
# ---------------------------------------------------------------------------

def _make_snapshot(name: str = "rpm", **kwargs):
    from mdf_viewer.controller.app_controller import ActiveSignalSnapshot
    defaults = dict(
        color=(200, 100, 50),
        line_width=2,
        line_style="dashes",
        display_mode="line_marker",
        marker_shape="square",
        step_mode=True,
        enum_display_table=False,
        enum_display_cursor=True,
        enum_display_yaxis=True,
    )
    defaults.update(kwargs)
    return ActiveSignalSnapshot(name=name, **defaults)


@pytest.mark.requirement("REQ-FILE-066")
@pytest.mark.requirement("REQ-FILE-031")
def test_restore_signals_adds_signal(ctrl: AppController, deps: dict) -> None:
    meta = _make_metadata("rpm", gi=0, ci=5)
    deps["loader"].load_signal.return_value = (_make_signal_data(), meta)
    snap = _make_snapshot("rpm")
    ctrl.restore_signals([(snap, 0, 5)])
    assert len(ctrl.active_signals) == 1
    assert ctrl.active_signals[0].metadata.name == "rpm"


@pytest.mark.requirement("REQ-FILE-061")
@pytest.mark.requirement("REQ-FILE-066")
def test_restore_signals_applies_color(ctrl: AppController, deps: dict) -> None:
    meta = _make_metadata("sig", gi=0, ci=1)
    deps["loader"].load_signal.return_value = (_make_signal_data(), meta)
    snap = _make_snapshot("sig", color=(10, 20, 30))
    ctrl.restore_signals([(snap, 0, 1)])
    active = ctrl.active_signals[0]
    assert (active.color.red(), active.color.green(), active.color.blue()) == (10, 20, 30)


@pytest.mark.requirement("REQ-FILE-061")
def test_restore_signals_calls_recolor_on_plot(ctrl: AppController, deps: dict) -> None:
    from PyQt6.QtGui import QColor
    meta = _make_metadata("sig", gi=0, ci=1)
    deps["loader"].load_signal.return_value = (_make_signal_data(), meta)
    snap = _make_snapshot("sig", color=(10, 20, 30))
    ctrl.restore_signals([(snap, 0, 1)])
    deps["plot"].recolor_signal.assert_called_once()
    args = deps["plot"].recolor_signal.call_args[0]
    assert isinstance(args[1], QColor)
    assert args[1].red() == 10


@pytest.mark.requirement("REQ-FILE-061")
def test_restore_signals_updates_table_swatch(ctrl: AppController, deps: dict) -> None:
    from PyQt6.QtGui import QColor
    meta = _make_metadata("sig", gi=0, ci=1)
    deps["loader"].load_signal.return_value = (_make_signal_data(), meta)
    snap = _make_snapshot("sig", color=(99, 88, 77))
    ctrl.restore_signals([(snap, 0, 1)])
    deps["table"].set_row_color.assert_called_once()
    args = deps["table"].set_row_color.call_args[0]
    assert isinstance(args[1], QColor)
    assert args[1].red() == 99


@pytest.mark.requirement("REQ-FILE-061")
def test_restore_signals_applies_line_width(ctrl: AppController, deps: dict) -> None:
    meta = _make_metadata("sig", gi=0, ci=1)
    deps["loader"].load_signal.return_value = (_make_signal_data(), meta)
    snap = _make_snapshot("sig", line_width=3)
    ctrl.restore_signals([(snap, 0, 1)])
    deps["plot"].set_line_width.assert_called_once()
    assert ctrl.active_signals[0].line_width == 3


@pytest.mark.requirement("REQ-FILE-061")
def test_restore_signals_applies_step_mode(ctrl: AppController, deps: dict) -> None:
    meta = _make_metadata("sig", gi=0, ci=1)
    deps["loader"].load_signal.return_value = (_make_signal_data(), meta)
    snap = _make_snapshot("sig", step_mode=True)
    ctrl.restore_signals([(snap, 0, 1)])
    deps["plot"].set_step_mode.assert_called_once()
    assert ctrl.active_signals[0].step_mode is True


@pytest.mark.requirement("REQ-PLOT-339")
def test_restore_signals_applies_hidden_visibility(ctrl: AppController, deps: dict) -> None:
    meta = _make_metadata("sig", gi=0, ci=1)
    deps["loader"].load_signal.return_value = (_make_signal_data(), meta)
    snap = _make_snapshot("sig", visible=False)
    ctrl.restore_signals([(snap, 0, 1)])
    deps["plot"].set_signal_visible.assert_called_once_with(ctrl.active_signals[0], False)
    deps["table"].set_row_visible_icon.assert_called_once_with(ctrl.active_signals[0], False)
    assert ctrl.active_signals[0].visible is False


@pytest.mark.requirement("REQ-PLOT-339")
def test_restore_signals_default_visible_skips_plot_call(ctrl: AppController, deps: dict) -> None:
    meta = _make_metadata("sig", gi=0, ci=1)
    deps["loader"].load_signal.return_value = (_make_signal_data(), meta)
    snap = _make_snapshot("sig", visible=True)
    ctrl.restore_signals([(snap, 0, 1)])
    deps["plot"].set_signal_visible.assert_not_called()
    assert ctrl.active_signals[0].visible is True


@pytest.mark.requirement("REQ-PLOT-020")
def test_restore_signals_skips_duplicate(ctrl: AppController, deps: dict) -> None:
    meta = _make_metadata("rpm", gi=0, ci=1)
    deps["loader"].load_signal.return_value = (_make_signal_data(), meta)
    ctrl.add_signal(0, 1)  # already added
    initial_count = len(ctrl.active_signals)
    snap = _make_snapshot("rpm")
    ctrl.restore_signals([(snap, 0, 1)])
    # add_signal returns False for duplicate — no new signal added
    assert len(ctrl.active_signals) == initial_count


@pytest.mark.requirement("REQ-FILE-066")
def test_restore_signals_multiple_signals(ctrl: AppController, deps: dict) -> None:
    deps["loader"].load_signal.side_effect = [
        (_make_signal_data(), _make_metadata("a", gi=0, ci=1)),
        (_make_signal_data(), _make_metadata("b", gi=0, ci=2)),
    ]
    snaps = [_make_snapshot("a"), _make_snapshot("b")]
    ctrl.restore_signals([(snaps[0], 0, 1), (snaps[1], 0, 2)])
    assert [s.metadata.name for s in ctrl.active_signals] == ["a", "b"]


@pytest.mark.requirement("REQ-FILE-031")
def test_restore_signals_4tuple_routes_to_named_measurement(deps: dict) -> None:
    loader_a = _make_pool_loader()
    loader_b = _make_pool_loader()
    loader_a.load_signal.return_value = (_make_signal_data(), _make_metadata("a", gi=0, ci=1))
    loader_b.load_signal.return_value = (_make_signal_data(), _make_metadata("b", gi=0, ci=1))
    ctrl2 = _make_ctrl_with_loaders(deps, [loader_a, loader_b])
    ctrl2.replace_measurements(["a.mf4"])
    ctrl2.add_measurements(["b.mf4"])
    m1, m2 = ctrl2.measurements

    snap_a, snap_b = _make_snapshot("a"), _make_snapshot("b")
    ctrl2.restore_signals([(snap_a, 0, 1, m1), (snap_b, 0, 1, m2)])

    assert [s.measurement for s in ctrl2.active_signals] == [m1, m2]


@pytest.mark.requirement("REQ-FILE-090")
def test_restore_signals_routes_into_named_stripe(ctrl: AppController, deps: dict) -> None:
    """A snapshot's stripe_name (#106) routes the re-added signal into the
    matching stripe by name, rather than whatever stripe is currently
    active — the same routing `add_signal(stripe=...)` already supports
    for drag-and-drop."""
    meta = _make_metadata("rpm", gi=0, ci=5)
    deps["loader"].load_signal.return_value = (_make_signal_data(), meta)
    stripe_a, stripe_b = MagicMock(), MagicMock()
    stripe_a.name, stripe_b.name = "Vibration", "Temp"
    deps["plot"].get_stripes.return_value = [stripe_a, stripe_b]
    snap = _make_snapshot("rpm", stripe_name="Temp")

    ctrl.restore_signals([(snap, 0, 5)])

    deps["plot"].add_signal.assert_called_once()
    _, kwargs = deps["plot"].add_signal.call_args
    assert kwargs["stripe"] is stripe_b


@pytest.mark.requirement("REQ-FILE-090")
def test_restore_signals_no_stripe_name_defaults_to_none(ctrl: AppController, deps: dict) -> None:
    meta = _make_metadata("rpm", gi=0, ci=5)
    deps["loader"].load_signal.return_value = (_make_signal_data(), meta)
    stripe_a = MagicMock()
    stripe_a.name = "Vibration"
    deps["plot"].get_stripes.return_value = [stripe_a]
    snap = _make_snapshot("rpm")  # stripe_name defaults to ""

    ctrl.restore_signals([(snap, 0, 5)])

    _, kwargs = deps["plot"].add_signal.call_args
    assert kwargs["stripe"] is None


@pytest.mark.requirement("REQ-FILE-090")
def test_restore_signals_unmatched_stripe_name_defaults_to_none(ctrl: AppController, deps: dict) -> None:
    meta = _make_metadata("rpm", gi=0, ci=5)
    deps["loader"].load_signal.return_value = (_make_signal_data(), meta)
    stripe_a = MagicMock()
    stripe_a.name = "Vibration"
    deps["plot"].get_stripes.return_value = [stripe_a]
    snap = _make_snapshot("rpm", stripe_name="Nonexistent")

    ctrl.restore_signals([(snap, 0, 5)])

    _, kwargs = deps["plot"].add_signal.call_args
    assert kwargs["stripe"] is None


# ---------------------------------------------------------------------------
# snapshot includes group_name
# ---------------------------------------------------------------------------

@pytest.mark.requirement("REQ-FILE-061")
def test_snapshot_includes_group_name(ctrl: AppController, deps: dict) -> None:
    meta = SignalMetadata(name="rpm", unit="rpm", group_index=0, channel_index=1, group_name="Engine")
    deps["loader"].load_signal.return_value = (_make_signal_data(), meta)
    ctrl.add_signal(0, 1)
    snap = ctrl.snapshot_active_signals()[0]
    assert snap.group_name == "Engine"


@pytest.mark.requirement("REQ-FILE-061")
def test_snapshot_group_name_empty_when_not_set(ctrl: AppController, deps: dict) -> None:
    ctrl.add_signal(0, 1)
    snap = ctrl.snapshot_active_signals()[0]
    assert snap.group_name == ""


# ---------------------------------------------------------------------------
# current_config_path
# ---------------------------------------------------------------------------

def test_current_config_path_initially_none(ctrl: AppController) -> None:
    assert ctrl.current_config_path is None


def test_current_config_path_can_be_set(ctrl: AppController, tmp_path) -> None:
    p = tmp_path / "session.mvc"
    ctrl.current_config_path = p
    assert ctrl.current_config_path == p


@pytest.mark.requirement("REQ-FILE-012")
@pytest.mark.requirement("REQ-FILE-010")
def test_load_file_clears_config_path(ctrl: AppController, deps: dict, tmp_path) -> None:
    ctrl.current_config_path = tmp_path / "session.mvc"
    ctrl.load_file(tmp_path / "test.mf4")
    assert ctrl.current_config_path is None


# ---------------------------------------------------------------------------
# capture_config
# ---------------------------------------------------------------------------

def _make_zoom_state():
    from mdf_viewer.view_model.zoom_state import ZoomState
    return ZoomState(x_range=(0.0, 5.0), y_ranges={})


@pytest.mark.requirement("REQ-FILE-061")
def test_capture_config_returns_viewer_config(ctrl: AppController, deps: dict, tmp_path) -> None:
    from mdf_viewer.model.viewer_config import ViewerConfig
    deps["plot"].get_zoom_state.return_value = _make_zoom_state()
    deps["plot"].get_axis_grouping.return_value = ([], [])
    deps["loader"].is_open = True
    deps["loader"].path = tmp_path / "test.mf4"
    config = ctrl.capture_config(tmp_path / "session.mvc")
    assert isinstance(config, ViewerConfig)


@pytest.mark.requirement("REQ-FILE-061")
def test_capture_config_x_range(ctrl: AppController, deps: dict, tmp_path) -> None:
    deps["plot"].get_zoom_state.return_value = _make_zoom_state()
    deps["plot"].get_axis_grouping.return_value = ([], [])
    deps["loader"].is_open = True
    deps["loader"].path = tmp_path / "test.mf4"
    config = ctrl.capture_config(tmp_path / "session.mvc")
    assert config.tabs[0].x_range == (0.0, 5.0)


@pytest.mark.requirement("REQ-FILE-092")
def test_capture_config_measurement_path(ctrl: AppController, deps: dict, tmp_path) -> None:
    meas = tmp_path / "meas.mf4"
    deps["plot"].get_zoom_state.return_value = _make_zoom_state()
    deps["plot"].get_axis_grouping.return_value = ([], [])
    deps["loader"].is_open = True
    deps["loader"].path = meas
    config = ctrl.capture_config(tmp_path / "session.mvc")
    assert config.measurements[0].path == str(meas)


@pytest.mark.requirement("REQ-FILE-092")
def test_capture_config_captures_every_loaded_measurement(
    deps: dict, tmp_path
) -> None:
    """capture_config() (#106 M2) captures the full measurement pool, not
    just the first one."""
    loader_a, loader_b = _make_pool_loader(), _make_pool_loader()
    meas_a, meas_b = tmp_path / "a.mf4", tmp_path / "b.mf4"
    loader_a.path = meas_a
    loader_b.path = meas_b
    ctrl2 = _make_ctrl_with_loaders(deps, [loader_a, loader_b])
    ctrl2.replace_measurements([str(meas_a)])
    ctrl2.add_measurements([str(meas_b)])
    deps["plot"].get_zoom_state.return_value = _make_zoom_state()
    deps["plot"].get_axis_grouping.return_value = ([], [])

    config = ctrl2.capture_config(tmp_path / "session.mvc")

    assert [m.path for m in config.measurements] == [str(meas_a), str(meas_b)]
    assert [m.label for m in config.measurements] == ["M1", "M2"]


@pytest.mark.requirement("REQ-FILE-092")
def test_capture_config_primary_measurement_index(deps: dict, tmp_path) -> None:
    loader_a, loader_b = _make_pool_loader(), _make_pool_loader()
    ctrl2 = _make_ctrl_with_loaders(deps, [loader_a, loader_b])
    ctrl2.replace_measurements(["a.mf4"])
    ctrl2.add_measurements(["b.mf4"])
    m1, m2 = ctrl2.measurements
    ctrl2.set_primary_measurement(m2)
    deps["plot"].get_zoom_state.return_value = _make_zoom_state()
    deps["plot"].get_axis_grouping.return_value = ([], [])

    config = ctrl2.capture_config(tmp_path / "session.mvc")

    assert config.primary_measurement_index == 1


@pytest.mark.requirement("REQ-FILE-092")
def test_capture_config_measurements_synchronized_flag(deps: dict, tmp_path) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), _make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    ctrl2.add_measurements(["b.mf4"])
    ctrl2.toggle_measurements_synchronized()
    deps["plot"].get_zoom_state.return_value = _make_zoom_state()
    deps["plot"].get_axis_grouping.return_value = ([], [])

    config = ctrl2.capture_config(tmp_path / "session.mvc")

    assert config.measurements_synchronized is True


def test_capture_config_no_file_open(ctrl: AppController, deps: dict, tmp_path) -> None:
    deps["plot"].get_zoom_state.return_value = _make_zoom_state()
    deps["plot"].get_axis_grouping.return_value = ([], [])
    deps["loader"].is_open = False
    config = ctrl.capture_config(tmp_path / "session.mvc")
    assert config.measurements == ()


@pytest.mark.requirement("REQ-FILE-061")
def test_capture_config_cursor_snapshot_used(ctrl: AppController, deps: dict, tmp_path) -> None:
    from unittest.mock import MagicMock
    cursor = MagicMock()
    cursor.snapshot.return_value = {"mode": "TWO", "positions": [1.0, 4.0]}
    ctrl.set_cursor_controller(cursor)
    deps["plot"].get_zoom_state.return_value = _make_zoom_state()
    deps["plot"].get_axis_grouping.return_value = ([], [])
    deps["loader"].is_open = False
    config = ctrl.capture_config(tmp_path / "session.mvc")
    assert config.tabs[0].cursor_mode == "TWO"
    assert config.tabs[0].cursor_positions == (1.0, 4.0)


@pytest.mark.requirement("REQ-FILE-061")
def test_capture_config_no_settings_uses_defaults(
    ctrl: AppController, deps: dict, tmp_path
) -> None:
    """No Settings wired in (settings=None) must not crash (#89)."""
    deps["plot"].get_zoom_state.return_value = _make_zoom_state()
    deps["plot"].get_axis_grouping.return_value = ([], [])
    deps["loader"].is_open = False
    config = ctrl.capture_config(tmp_path / "session.mvc")
    assert config.display_name_separator == "."
    assert config.display_name_direction == "right"
    assert config.display_name_segments == 1


@pytest.mark.requirement("REQ-FILE-061")
@pytest.mark.requirement("REQ-PLOT-170")
def test_capture_config_uses_settings_display_name_rule(deps: dict, tmp_path) -> None:
    """The session's shortening-rule *parameters* are captured from Settings (#89)."""
    from mdf_viewer.settings import Settings
    s = Settings(path=tmp_path / "s.json")
    s.display_name_separator = "_"
    s.display_name_direction = "left"
    s.display_name_segments = 4
    ctrl_with_settings = AppController(
        loader=deps["loader"],
        signal_browser=deps["browser"],
        plot_area=deps["plot"],
        active_signals_table=deps["table"],
        measurement_info_box=deps["info_box"],
        signal_info_box=deps["signal_info"],
        settings=s,
    )
    deps["plot"].get_zoom_state.return_value = _make_zoom_state()
    deps["plot"].get_axis_grouping.return_value = ([], [])
    deps["loader"].is_open = False
    config = ctrl_with_settings.capture_config(tmp_path / "session.mvc")
    assert config.display_name_separator == "_"
    assert config.display_name_direction == "left"
    assert config.display_name_segments == 4


@pytest.mark.requirement("REQ-FILE-090")
def test_capture_config_captures_stripe_layout(ctrl: AppController, deps: dict, tmp_path) -> None:
    stripe1, stripe2 = MagicMock(), MagicMock()
    stripe1.name = "Vibration"
    stripe2.name = "Temp"
    deps["plot"].get_stripes.return_value = [stripe1, stripe2]
    deps["plot"].get_stripe_sizes.return_value = [300, 150]
    deps["plot"].get_active_stripe.return_value = stripe2
    deps["plot"].get_zoom_state.return_value = _make_zoom_state()
    deps["plot"].get_axis_grouping.return_value = ([], [])

    config = ctrl.capture_config(tmp_path / "session.mvc")

    tab = config.tabs[0]
    assert [s.name for s in tab.stripes] == ["Vibration", "Temp"]
    assert [s.size for s in tab.stripes] == [300, 150]
    assert tab.active_stripe_index == 1


@pytest.mark.requirement("REQ-FILE-090")
def test_capture_config_signal_stripe_index(ctrl: AppController, deps: dict, tmp_path) -> None:
    stripe1, stripe2 = MagicMock(), MagicMock()
    stripe1.name = "Stripe 1"
    stripe2.name = "Stripe 2"
    deps["plot"].get_stripes.return_value = [stripe1, stripe2]
    deps["plot"].get_stripe_sizes.return_value = [1, 1]
    deps["plot"].get_active_stripe.return_value = stripe1
    deps["plot"].get_zoom_state.return_value = _make_zoom_state()
    deps["plot"].get_axis_grouping.return_value = ([], [])

    ctrl.add_signal(0, 1)
    deps["plot"].get_stripe_for_signal.return_value = stripe2

    config = ctrl.capture_config(tmp_path / "session.mvc")

    assert config.tabs[0].signals[0].stripe_index == 1


@pytest.mark.requirement("REQ-FILE-090")
def test_capture_config_signal_measurement_index(deps: dict, tmp_path) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), _make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    ctrl2.add_measurements(["b.mf4"])
    m1, m2 = ctrl2.measurements
    ctrl2.add_signal(0, 1, measurement=m2)
    deps["plot"].get_zoom_state.return_value = _make_zoom_state()
    deps["plot"].get_axis_grouping.return_value = ([], [])

    config = ctrl2.capture_config(tmp_path / "session.mvc")

    assert config.tabs[0].signals[0].measurement_index == 1


def _make_bare_tab_plot() -> MagicMock:
    plot = MagicMock()
    plot.get_stripes.return_value = []
    plot.get_stripe_sizes.return_value = []
    plot.get_active_stripe.return_value = None
    plot.get_stripe_for_signal.return_value = None
    plot.get_zoom_state.return_value = _make_zoom_state()
    plot.get_axis_grouping.return_value = ([], [])
    return plot


@pytest.mark.requirement("REQ-FILE-091")
def test_capture_config_multiple_tabs_with_names(ctrl: AppController, deps: dict, tmp_path) -> None:
    plot2, table2 = _make_bare_tab_plot(), MagicMock()
    ctrl.create_tab(plot2, table2)
    deps["plot"].get_zoom_state.return_value = _make_zoom_state()
    deps["plot"].get_axis_grouping.return_value = ([], [])

    config = ctrl.capture_config(tmp_path / "session.mvc", tab_names=["Engine", "Chassis"])

    assert [t.name for t in config.tabs] == ["Engine", "Chassis"]


@pytest.mark.requirement("REQ-FILE-091")
def test_capture_config_default_tab_names_when_omitted(
    ctrl: AppController, deps: dict, tmp_path
) -> None:
    deps["plot"].get_zoom_state.return_value = _make_zoom_state()
    deps["plot"].get_axis_grouping.return_value = ([], [])
    config = ctrl.capture_config(tmp_path / "session.mvc")
    assert config.tabs[0].name == "Tab 1"


@pytest.mark.requirement("REQ-FILE-091")
def test_capture_config_active_tab_index(ctrl: AppController, deps: dict, tmp_path) -> None:
    plot2, table2 = _make_bare_tab_plot(), MagicMock()
    ctrl.create_tab(plot2, table2)  # becomes the active tab
    deps["plot"].get_zoom_state.return_value = _make_zoom_state()
    deps["plot"].get_axis_grouping.return_value = ([], [])

    config = ctrl.capture_config(tmp_path / "session.mvc")

    assert config.active_tab_index == 1


# ---------------------------------------------------------------------------
# Virtual measurements — .mvc capture_config()/restore_measurements() (#147)
# ---------------------------------------------------------------------------

def _attach_virtual_signal(loader, name: str = "derived") -> None:
    from mdf_viewer.model.virtual_signal import VirtualSignal

    def resolver():
        return _make_signal_data(), _make_metadata(name=name)

    loader.attach(VirtualSignal(name=name, resolver=resolver, template=_make_metadata(name=name)))


@pytest.mark.requirement("REQ-VMEAS-410")
def test_capture_config_excludes_virtual_measurement_in_the_middle_of_the_pool(
    deps: dict, tmp_path
) -> None:
    """A virtual measurement sitting earlier in the pool than a real one
    must not shift that real measurement's saved index."""
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), _make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    (real1,) = ctrl2.measurements
    virtual_loader = _make_virtual_loader()
    _attach_virtual_signal(virtual_loader)
    ctrl2.add_virtual_measurement(virtual_loader, label="Virtual", owner_plugin="p")
    ctrl2.add_measurements(["b.mf4"])
    real1, virtual, real2 = ctrl2.measurements
    deps["plot"].get_zoom_state.return_value = _make_zoom_state()
    deps["plot"].get_axis_grouping.return_value = ([], [])

    ctrl2.add_signal(0, 1, measurement=real2)
    config = ctrl2.capture_config(tmp_path / "session.mvc")

    assert [m.label for m in config.measurements] == [real1.label, real2.label]
    # real2 is index 1 in the filtered (real-only) list, not index 2 as it
    # would be in the raw pool that includes the virtual measurement.
    assert config.tabs[0].signals[0].measurement_index == 1


@pytest.mark.requirement("REQ-VMEAS-040")
def test_capture_config_primary_index_is_none_when_primary_is_virtual(
    deps: dict, tmp_path
) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    virtual = ctrl2.add_virtual_measurement(_make_virtual_loader(), label="Virtual", owner_plugin="p")
    ctrl2.set_primary_measurement(virtual)
    deps["plot"].get_zoom_state.return_value = _make_zoom_state()
    deps["plot"].get_axis_grouping.return_value = ([], [])

    config = ctrl2.capture_config(tmp_path / "session.mvc")

    assert config.primary_measurement_index is None


@pytest.mark.requirement("REQ-VMEAS-040")
def test_restore_measurements_with_none_primary_index_does_not_crash_and_falls_back(
    deps: dict,
) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), _make_pool_loader()])
    from mdf_viewer.model.viewer_config import MeasurementConfig

    results = ctrl2.restore_measurements(
        [MeasurementConfig(path="a.mf4", label="M1", offset_s=0.0),
         MeasurementConfig(path="b.mf4", label="M2", offset_s=0.0)],
        None,
        False,
    )

    assert all(r is not None for r in results)
    assert ctrl2.primary_measurement is ctrl2.measurements[0]


@pytest.mark.requirement("REQ-VMEAS-410")
def test_capture_config_all_virtual_pool(ctrl: AppController, deps: dict, tmp_path) -> None:
    ctrl.add_virtual_measurement(_make_virtual_loader(), label="Virtual", owner_plugin="p")
    deps["plot"].get_zoom_state.return_value = _make_zoom_state()
    deps["plot"].get_axis_grouping.return_value = ([], [])
    deps["loader"].is_open = False

    config = ctrl.capture_config(tmp_path / "session.mvc")

    assert config.measurements == ()
    assert config.primary_measurement_index is None


@pytest.mark.requirement("REQ-VMEAS-430")
def test_capture_config_saves_virtual_signals_across_multiple_tabs(
    deps: dict, tmp_path
) -> None:
    """Since #190 a plotted virtual signal is saved, by virtual reference
    (owning plugin + registered label), in every tab it's plotted in."""
    from mdf_viewer.model.viewer_config import VirtualRef

    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    virtual_loader = _make_virtual_loader()
    _attach_virtual_signal(virtual_loader)
    virtual = ctrl2.add_virtual_measurement(virtual_loader, label="Virtual", owner_plugin="p")
    plot2, table2 = _make_bare_tab_plot(), MagicMock()
    ctrl2.create_tab(plot2, table2)
    ctrl2.switch_tab(0)
    ctrl2.add_signal(0, 0, measurement=virtual)
    ctrl2.switch_tab(1)
    ctrl2.add_signal(0, 0, measurement=virtual)
    deps["plot"].get_zoom_state.return_value = _make_zoom_state()
    deps["plot"].get_axis_grouping.return_value = ([], [])
    plot2.get_zoom_state.return_value = _make_zoom_state()
    plot2.get_axis_grouping.return_value = ([], [])

    config = ctrl2.capture_config(tmp_path / "session.mvc")

    for tab in config.tabs[:2]:
        (sig,) = tab.signals
        assert sig.name == "derived"
        assert sig.measurement_index == -1
        assert sig.virtual == VirtualRef(plugin="p", measurement="Virtual")


@pytest.mark.requirement("REQ-PLUGIN-630")
def test_capture_config_virtual_ref_uses_registered_label_not_shown_label(
    ctrl: AppController, deps: dict, tmp_path
) -> None:
    from mdf_viewer.model.viewer_config import VirtualRef

    ctrl.add_virtual_measurement(_make_virtual_loader(), label="Virtual", owner_plugin="p")
    virtual_loader = _make_virtual_loader()
    _attach_virtual_signal(virtual_loader)
    second = ctrl.add_virtual_measurement(virtual_loader, label="Virtual", owner_plugin="p")
    ctrl.rename_measurement(second, "Renamed")
    ctrl.add_signal(0, 0, measurement=second)
    deps["plot"].get_zoom_state.return_value = _make_zoom_state()
    deps["plot"].get_axis_grouping.return_value = ([], [])
    deps["loader"].is_open = False

    config = ctrl.capture_config(tmp_path / "session.mvc")

    assert config.tabs[0].signals[0].virtual == VirtualRef(plugin="p", measurement="Virtual")


@pytest.mark.requirement("REQ-PLUGIN-630")
def test_capture_config_saves_virtual_y_range_groups_and_selection(
    ctrl: AppController, deps: dict, tmp_path
) -> None:
    from mdf_viewer.model.viewer_config import SignalRef, VirtualRef
    from mdf_viewer.view_model.zoom_state import ZoomState

    virtual_loader = _make_virtual_loader()
    _attach_virtual_signal(virtual_loader)
    virtual = ctrl.add_virtual_measurement(virtual_loader, label="Virtual", owner_plugin="p")
    ctrl.add_signal(0, 0, measurement=virtual)
    (active,) = ctrl.active_signals
    ctrl.set_selected_signal(active)
    deps["plot"].get_zoom_state.return_value = ZoomState(
        x_range=(0.0, 5.0), y_ranges={active: (1.0, 2.0)}
    )
    deps["plot"].get_axis_grouping.return_value = (
        [[("derived", virtual), ("other", virtual)]],
        [[("derived", virtual)]],
    )
    deps["loader"].is_open = False

    tab = ctrl.capture_config(tmp_path / "session.mvc").tabs[0]

    vref = SignalRef(name="derived", measurement_index=-1, virtual=VirtualRef("p", "Virtual"))
    assert tab.y_ranges == ((vref, (1.0, 2.0)),)
    assert tab.merged_groups[0][0] == vref
    assert tab.synced_groups == ((vref,),)
    assert tab.selected_signal == vref


@pytest.mark.requirement("REQ-PLUGIN-634")
def test_capture_config_saves_virtual_axis_signal(
    ctrl: AppController, deps: dict, tmp_path
) -> None:
    from mdf_viewer.model.viewer_config import SignalRef, VirtualRef

    virtual = ctrl.add_virtual_measurement(_make_virtual_loader(), label="Virtual", owner_plugin="p")
    deps["plot"].get_zoom_state.return_value = _make_zoom_state()
    deps["plot"].get_axis_grouping.return_value = ([], [])
    axis = _make_active(name="distance", measurement=virtual)
    ctrl.create_xaxis_tab(deps["plot"], deps["table"], axis)

    config = ctrl.capture_config(tmp_path / "session.mvc")

    assert config.tabs[1].axis_signal == SignalRef(
        name="distance", measurement_index=-1, virtual=VirtualRef("p", "Virtual"),
    )


@pytest.mark.requirement("REQ-PLUGIN-640")
def test_capture_config_saves_virtual_measurement_offset_and_labels(
    ctrl: AppController, deps: dict, tmp_path
) -> None:
    from mdf_viewer.model.viewer_config import VirtualMeasurementConfig

    m = ctrl.add_virtual_measurement(_make_virtual_loader(), label="Virtual", owner_plugin="p")
    ctrl.rename_measurement(m, "Mine")
    m.offset_s = 2.5
    deps["plot"].get_zoom_state.return_value = _make_zoom_state()
    deps["plot"].get_axis_grouping.return_value = ([], [])
    deps["loader"].is_open = False

    config = ctrl.capture_config(tmp_path / "session.mvc")

    assert config.virtual_measurements == (
        VirtualMeasurementConfig(plugin="p", registered_label="Virtual", label="Mine", offset_s=2.5),
    )


@pytest.mark.requirement("REQ-VMEAS-410")
def test_capture_config_real_only_pool_has_no_virtual_measurements(
    ctrl: AppController, deps: dict, tmp_path
) -> None:
    deps["plot"].get_zoom_state.return_value = _make_zoom_state()
    deps["plot"].get_axis_grouping.return_value = ([], [])
    assert ctrl.capture_config(tmp_path / "session.mvc").virtual_measurements == ()


@pytest.mark.requirement("REQ-VMEAS-410")
def test_capture_config_idempotent_across_repeated_saves_with_mixed_pool(
    deps: dict, tmp_path
) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), _make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    ctrl2.add_virtual_measurement(_make_virtual_loader(), label="Virtual", owner_plugin="p")
    ctrl2.add_measurements(["b.mf4"])
    deps["plot"].get_zoom_state.return_value = _make_zoom_state()
    deps["plot"].get_axis_grouping.return_value = ([], [])

    first = ctrl2.capture_config(tmp_path / "session.mvc")
    second = ctrl2.capture_config(tmp_path / "session.mvc")

    assert first.measurements == second.measurements
    assert first.primary_measurement_index == second.primary_measurement_index


@pytest.mark.requirement("REQ-VMEAS-410")
def test_capture_config_persists_settings_display_name_ignoring_virtual_measurements(
    ctrl: AppController, deps: dict, tmp_path
) -> None:
    """Sanity check: adding a virtual measurement doesn't disturb unrelated
    capture_config output (display-name settings passthrough)."""
    ctrl.add_virtual_measurement(_make_virtual_loader(), label="Virtual", owner_plugin="p")
    deps["plot"].get_zoom_state.return_value = _make_zoom_state()
    deps["plot"].get_axis_grouping.return_value = ([], [])
    deps["loader"].is_open = False

    config = ctrl.capture_config(tmp_path / "session.mvc")

    assert config.display_name_separator == "."


# ---------------------------------------------------------------------------
# Pluggable Tab Types — .mvc capture/restore (#148)
# ---------------------------------------------------------------------------

@pytest.mark.requirement("REQ-PLUGIN-350")
def test_capture_non_plot_tab_returns_empty_shell_with_view_type(ctrl: AppController) -> None:
    tab_config = ctrl._capture_non_plot_tab("Fixture Tab", "fixture_tab")
    assert tab_config.name == "Fixture Tab"
    assert tab_config.view_type == "fixture_tab"
    assert tab_config.stripes == ()
    assert tab_config.signals == ()
    assert tab_config.active_stripe_index == 0
    assert tab_config.x_range == (0.0, 0.0)
    assert tab_config.merged_groups == ()
    assert tab_config.synced_groups == ()
    assert tab_config.cursor_mode == "HIDDEN"
    assert tab_config.selected_signal is None


@pytest.mark.requirement("REQ-PLUGIN-350")
def test_capture_config_with_tab_specs_captures_plot_and_non_plot_tabs(
    ctrl: AppController, deps: dict, tmp_path
) -> None:
    deps["plot"].get_zoom_state.return_value = _make_zoom_state()
    deps["plot"].get_axis_grouping.return_value = ([], [])
    real_plot_area = ctrl.current_workspace.plot

    config = ctrl.capture_config(
        tmp_path / "session.mvc",
        tab_specs=[("Tab 1", "plot", real_plot_area), ("Fixture", "fixture_tab", None)],
    )

    assert len(config.tabs) == 2
    assert config.tabs[0].name == "Tab 1"
    assert config.tabs[0].view_type == "plot"
    assert config.tabs[1].name == "Fixture"
    assert config.tabs[1].view_type == "fixture_tab"
    assert config.tabs[1].signals == ()


@pytest.mark.requirement("REQ-XAXIS-080")
def test_capture_config_captures_xaxis_view_type_and_axis_signal(
    ctrl: AppController, deps: dict, tmp_path
) -> None:
    """The dormant view_type-defaulting bug (#86's architecture review) —
    a real xaxis workspace must capture view_type="xaxis" and its axis
    signal, not silently default to "plot" like every workspace did before
    a second real view_type existed."""
    from mdf_viewer.model.viewer_config import SignalRef

    deps["plot"].get_zoom_state.return_value = _make_zoom_state()
    deps["plot"].get_axis_grouping.return_value = ([], [])
    axis = _make_active(name="axis")
    ctrl.create_xaxis_tab(deps["plot"], deps["table"], axis)

    config = ctrl.capture_config(tmp_path / "session.mvc")

    assert config.tabs[1].view_type == "xaxis"
    assert config.tabs[1].axis_signal == SignalRef(name="axis", measurement_index=0)


@pytest.mark.requirement("REQ-XAXIS-080")
def test_capture_config_plot_tab_has_no_axis_signal(
    ctrl: AppController, deps: dict, tmp_path
) -> None:
    deps["plot"].get_zoom_state.return_value = _make_zoom_state()
    deps["plot"].get_axis_grouping.return_value = ([], [])

    config = ctrl.capture_config(tmp_path / "session.mvc")

    assert config.tabs[0].view_type == "plot"
    assert config.tabs[0].axis_signal is None


def test_capture_config_with_tab_specs_consumes_splitter_sizes_only_for_plot(
    ctrl: AppController, deps: dict, tmp_path
) -> None:
    """A non-plot tab preceding the plot tab must not shift which
    page_splitter_sizes entry the plot tab gets (#148, second-round gap)."""
    deps["plot"].get_zoom_state.return_value = _make_zoom_state()
    deps["plot"].get_axis_grouping.return_value = ([], [])
    real_plot_area = ctrl.current_workspace.plot

    config = ctrl.capture_config(
        tmp_path / "session.mvc",
        tab_specs=[("Fixture", "fixture_tab", None), ("Tab 1", "plot", real_plot_area)],
        page_splitter_sizes=[(999, 111)],  # one entry, for the one plot tab
    )

    assert config.tabs[1].page_splitter_sizes == (999, 111)


def test_capture_config_with_tab_specs_uses_active_tab_bar_index(
    ctrl: AppController, deps: dict, tmp_path
) -> None:
    deps["plot"].get_zoom_state.return_value = _make_zoom_state()
    deps["plot"].get_axis_grouping.return_value = ([], [])
    real_plot_area = ctrl.current_workspace.plot

    config = ctrl.capture_config(
        tmp_path / "session.mvc",
        tab_specs=[("Fixture", "fixture_tab", None), ("Tab 1", "plot", real_plot_area)],
        active_tab_bar_index=0,
    )

    assert config.active_tab_index == 0


def test_capture_config_without_tab_specs_behaves_as_before(
    ctrl: AppController, deps: dict, tmp_path
) -> None:
    deps["plot"].get_zoom_state.return_value = _make_zoom_state()
    deps["plot"].get_axis_grouping.return_value = ([], [])

    config = ctrl.capture_config(tmp_path / "session.mvc")

    assert len(config.tabs) == 1
    assert config.tabs[0].view_type == "plot"


@pytest.mark.requirement("REQ-PLUGIN-351")
def test_restore_config_with_resolved_workspaces_targets_correct_workspace(
    ctrl: AppController,
) -> None:
    """A non-plot config.tabs entry preceding a plot one must not shift
    which live workspace gets that plot tab's saved state (#148 — the most
    serious gap found: the old code indexed self._workspaces[tab_index]
    directly)."""
    import dataclasses

    workspace_a = ctrl.current_workspace
    cursor_a = MagicMock()
    workspace_a.cursor_ctrl = cursor_a
    workspace_b = ctrl.create_tab(MagicMock(), MagicMock())
    cursor_b = MagicMock()
    workspace_b.cursor_ctrl = cursor_b
    ctrl.switch_tab(0)

    base = _make_viewer_config(cursor_mode="ONE", cursor_positions=(1.0, 2.0))
    plot_tab = base.tabs[0]
    non_plot_tab = dataclasses.replace(plot_tab, name="Fixture", view_type="fixture_tab")
    config = dataclasses.replace(base, tabs=(non_plot_tab, plot_tab), active_tab_index=1)

    ctrl.restore_config(config, {}, resolved_workspaces=[None, workspace_b])

    cursor_b.restore.assert_called_once_with({"mode": "ONE", "positions": [1.0, 2.0]})
    cursor_a.restore.assert_not_called()


@pytest.mark.requirement("REQ-PLUGIN-351")
def test_restore_config_resolves_active_tab_index_via_resolved_workspaces(
    ctrl: AppController,
) -> None:
    import dataclasses

    workspace_a = ctrl.current_workspace
    workspace_b = ctrl.create_tab(MagicMock(), MagicMock())
    ctrl.switch_tab(0)

    base = _make_viewer_config()
    plot_tab = base.tabs[0]
    non_plot_tab = dataclasses.replace(plot_tab, name="Fixture", view_type="fixture_tab")
    config = dataclasses.replace(base, tabs=(non_plot_tab, plot_tab), active_tab_index=1)

    ctrl.restore_config(config, {}, resolved_workspaces=[None, workspace_b])

    assert ctrl._active_tab_index == ctrl._workspaces.index(workspace_b)


def test_restore_config_active_tab_index_pointing_at_non_plot_leaves_active_index_untouched(
    ctrl: AppController,
) -> None:
    import dataclasses

    workspace_b = ctrl.create_tab(MagicMock(), MagicMock())
    ctrl.switch_tab(1)  # workspace_b active

    base = _make_viewer_config()
    plot_tab = base.tabs[0]
    non_plot_tab = dataclasses.replace(plot_tab, name="Fixture", view_type="fixture_tab")
    # Saved active tab (position 0) was non-plot.
    config = dataclasses.replace(base, tabs=(non_plot_tab, plot_tab), active_tab_index=0)

    ctrl.restore_config(config, {}, resolved_workspaces=[None, workspace_b])

    assert ctrl._active_tab_index == ctrl._workspaces.index(workspace_b)


def test_restore_config_without_resolved_workspaces_behaves_as_before(
    ctrl: AppController, deps: dict,
) -> None:
    config = _make_viewer_config(merged_groups=(("a", "b"),))
    ctrl.restore_config(config, {})
    deps["plot"].restore_axis_grouping.assert_called_once()


@pytest.mark.requirement("REQ-FILE-090")
def test_snapshot_active_signals_captures_stripe_name(ctrl: AppController, deps: dict) -> None:
    stripe = MagicMock()
    stripe.name = "Vibration"
    deps["plot"].get_stripe_for_signal.return_value = stripe
    ctrl.add_signal(0, 1)
    (snap,) = ctrl.snapshot_active_signals()
    assert snap.stripe_name == "Vibration"


@pytest.mark.requirement("REQ-FILE-090")
def test_snapshot_active_signals_stripe_name_empty_when_no_stripe(
    ctrl: AppController, deps: dict
) -> None:
    ctrl.add_signal(0, 1)
    (snap,) = ctrl.snapshot_active_signals()
    assert snap.stripe_name == ""


@pytest.mark.requirement("REQ-PLOT-339")
def test_snapshot_active_signals_captures_hidden_visibility(
    ctrl: AppController, deps: dict
) -> None:
    ctrl.add_signal(0, 1)
    ctrl.active_signals[0].visible = False
    (snap,) = ctrl.snapshot_active_signals()
    assert snap.visible is False


# ---------------------------------------------------------------------------
# restore_measurements (#106 Phase 1)
# ---------------------------------------------------------------------------

def _make_measurement_config(path="a.mf4", label="M1", offset_s=0.0):
    from mdf_viewer.model.viewer_config import MeasurementConfig
    return MeasurementConfig(path=path, label=label, offset_s=offset_s)


@pytest.mark.requirement("REQ-FILE-092")
def test_restore_measurements_all_succeed(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), _make_pool_loader()])
    configs = [
        _make_measurement_config("a.mf4", "Engine", 0.0),
        _make_measurement_config("b.mf4", "Chassis", 2.5),
    ]

    results = ctrl2.restore_measurements(configs, primary_index=0, synchronized=True)

    assert all(r is not None for r in results)
    assert [m.label for m in ctrl2.measurements] == ["Engine", "Chassis"]
    assert ctrl2.measurements[1].offset_s == 2.5
    assert ctrl2.primary_measurement is ctrl2.measurements[0]
    assert ctrl2.is_measurements_synchronized is True


@pytest.mark.requirement("REQ-FILE-098")
def test_restore_measurements_partial_failure_preserves_index_alignment(deps: dict) -> None:
    good_a = _make_pool_loader()
    bad = MagicMock()
    bad.open.side_effect = MdfLoadError("missing")
    good_c = _make_pool_loader()
    ctrl2 = _make_ctrl_with_loaders(deps, [good_a, bad, good_c])
    configs = [
        _make_measurement_config("a.mf4", "M1"),
        _make_measurement_config("missing.mf4", "M2"),
        _make_measurement_config("c.mf4", "M3"),
    ]

    results = ctrl2.restore_measurements(configs, primary_index=0, synchronized=False)

    assert results[0] is not None
    assert results[1] is None
    assert results[2] is not None
    assert [m.label for m in ctrl2.measurements] == ["M1", "M3"]


@pytest.mark.requirement("REQ-FILE-098")
def test_restore_measurements_primary_falls_back_when_primary_slot_failed(deps: dict) -> None:
    bad = MagicMock()
    bad.open.side_effect = MdfLoadError("missing")
    good = _make_pool_loader()
    ctrl2 = _make_ctrl_with_loaders(deps, [bad, good])
    configs = [
        _make_measurement_config("missing.mf4", "M1"),
        _make_measurement_config("b.mf4", "M2"),
    ]

    ctrl2.restore_measurements(configs, primary_index=0, synchronized=False)

    assert ctrl2.primary_measurement is ctrl2.measurements[0]
    assert ctrl2.primary_measurement.label == "M2"


@pytest.mark.requirement("REQ-FILE-098")
def test_restore_measurements_all_fail_leaves_no_primary(deps: dict) -> None:
    bad_a, bad_b = MagicMock(), MagicMock()
    bad_a.open.side_effect = MdfLoadError("missing")
    bad_b.open.side_effect = MdfLoadError("missing")
    ctrl2 = _make_ctrl_with_loaders(deps, [bad_a, bad_b])
    configs = [_make_measurement_config("a.mf4"), _make_measurement_config("b.mf4")]

    results = ctrl2.restore_measurements(configs, primary_index=0, synchronized=False)

    assert results == [None, None]
    assert ctrl2.measurements == []
    assert ctrl2.primary_measurement is None


@pytest.mark.requirement("REQ-FILE-027")
def test_restore_measurements_resets_load_counter_and_add_continues_after(deps: dict) -> None:
    """A later add_measurements() after a session restore must never
    reissue a default name already used by the restored session, the
    same monotonic-counter guarantee as close-then-add (#103)."""
    ctrl2 = _make_ctrl_with_loaders(
        deps, [_make_pool_loader(), _make_pool_loader(), _make_pool_loader()],
    )
    configs = [_make_measurement_config("a.mf4", "M1"), _make_measurement_config("b.mf4", "M2")]
    ctrl2.restore_measurements(configs, primary_index=0, synchronized=False)

    result = ctrl2.add_measurements(["c.mf4"])

    assert result.succeeded[0].label == "M3"


@pytest.mark.requirement("REQ-FILE-092")
def test_restore_measurements_refreshes_browser_and_info_box(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader()])
    configs = [_make_measurement_config("a.mf4", "M1")]

    ctrl2.restore_measurements(configs, primary_index=0, synchronized=False)

    deps["browser"].populate_all.assert_called()
    deps["info_box"].set_measurements.assert_called()


# ---------------------------------------------------------------------------
# restore_config
# ---------------------------------------------------------------------------

def _make_viewer_config(**kwargs):
    """Build a single-tab ViewerConfig; kwargs may name either a TabConfig
    field (signals, x_range, y_ranges, merged_groups, synced_groups,
    cursor_mode, cursor_positions, selected_signal) or a top-level
    ViewerConfig field — routed to the right dataclass automatically.

    For convenience, merged_groups/synced_groups/selected_signal/y_ranges
    may still be given as bare signal-name strings / a name-keyed dict
    (as before SignalRef existed) — auto-wrapped into
    SignalRef(name=..., measurement_index=0), the single-measurement
    default. Pass real SignalRef instances directly to test
    measurement-aware disambiguation (#106 M6, REQ-FILE-093)."""
    from mdf_viewer.config_manager import CONFIG_FORMAT_VERSION
    from mdf_viewer.model.viewer_config import (
        MeasurementConfig, SignalRef, StripeConfig, TabConfig, ViewerConfig,
    )

    def _ref(x):
        return x if isinstance(x, SignalRef) else SignalRef(name=x, measurement_index=0)

    tab_field_names = {
        "signals", "x_range", "y_ranges", "merged_groups", "synced_groups",
        "cursor_mode", "cursor_positions", "selected_signal",
        "page_splitter_sizes", "ast_column_widths",
    }
    tab_defaults = dict(
        name="Tab 1",
        stripes=(StripeConfig(name="Stripe 1", size=1),),
        active_stripe_index=0,
        signals=(),
        x_range=(0.0, 10.0),
        y_ranges=(),
        merged_groups=(),
        synced_groups=(),
        cursor_mode="HIDDEN",
        cursor_positions=(0.0, 0.0),
        selected_signal=None,
    )
    top_defaults = dict(
        format_version=CONFIG_FORMAT_VERSION,
        measurements=(MeasurementConfig(path="/x.mf4", label="M1", offset_s=0.0),),
        primary_measurement_index=0,
        measurements_synchronized=False,
        active_tab_index=0,
        display_name_separator=".",
        display_name_direction="right",
        display_name_segments=1,
    )
    for key, value in kwargs.items():
        if key in ("merged_groups", "synced_groups"):
            value = tuple(tuple(_ref(n) for n in g) for g in value)
        elif key == "selected_signal" and value is not None:
            value = _ref(value)
        elif key == "y_ranges" and isinstance(value, dict):
            value = tuple((_ref(n), rng) for n, rng in value.items())
        if key in tab_field_names:
            tab_defaults[key] = value
        else:
            top_defaults[key] = value
    return ViewerConfig(tabs=(TabConfig(**tab_defaults),), **top_defaults)


@pytest.mark.requirement("REQ-PLOT-036")
def test_restore_config_calls_restore_axis_grouping(ctrl: AppController, deps: dict) -> None:
    config = _make_viewer_config(
        merged_groups=(("a", "b"),),
    )
    ctrl.restore_config(config, {})
    deps["plot"].restore_axis_grouping.assert_called_once()


@pytest.mark.requirement("REQ-FILE-061")
def test_restore_config_calls_set_zoom_state(ctrl: AppController, deps: dict) -> None:
    config = _make_viewer_config()
    ctrl.restore_config(config, {})
    deps["plot"].set_zoom_state.assert_called_once()


@pytest.mark.requirement("REQ-FILE-061")
def test_restore_config_calls_cursor_restore(ctrl: AppController, deps: dict) -> None:
    from unittest.mock import MagicMock
    cursor = MagicMock()
    ctrl.set_cursor_controller(cursor)
    config = _make_viewer_config(cursor_mode="ONE", cursor_positions=(2.5, 0.0))
    ctrl.restore_config(config, {})
    cursor.restore.assert_called_once_with({"mode": "ONE", "positions": [2.5, 0.0]})


@pytest.mark.requirement("REQ-FILE-061")
def test_restore_config_sets_selection(ctrl: AppController, deps: dict) -> None:
    meta = _make_metadata("RPM", gi=0, ci=1)
    deps["loader"].load_signal.return_value = (_make_signal_data(), meta)
    snap = _make_snapshot("RPM")
    config = _make_viewer_config(selected_signal="RPM")
    ctrl.restore_config(config, {0: [(snap, 0, 1)]})
    assert ctrl.selected_signal is not None
    assert ctrl.selected_signal.metadata.name == "RPM"


def test_restore_config_no_settings_does_not_crash(ctrl: AppController, deps: dict) -> None:
    """No Settings wired in (settings=None) must not crash (#89)."""
    config = _make_viewer_config()
    ctrl.restore_config(config, {})  # must not raise


@pytest.mark.requirement("REQ-PLOT-170")
def test_restore_config_applies_display_name_rule_to_settings(
    deps: dict, tmp_path
) -> None:
    """Restoring a session writes its saved shortening-rule parameters back
    into Settings — becoming the new global default too (#89)."""
    from mdf_viewer.settings import Settings
    s = Settings(path=tmp_path / "s.json")
    ctrl_with_settings = AppController(
        loader=deps["loader"],
        signal_browser=deps["browser"],
        plot_area=deps["plot"],
        active_signals_table=deps["table"],
        measurement_info_box=deps["info_box"],
        signal_info_box=deps["signal_info"],
        settings=s,
    )
    config = _make_viewer_config(
        display_name_separator="_",
        display_name_direction="left",
        display_name_segments=4,
    )
    ctrl_with_settings.restore_config(config, {})
    assert s.display_name_separator == "_"
    assert s.display_name_direction == "left"
    assert s.display_name_segments == 4


@pytest.mark.requirement("REQ-PLOT-160")
def test_restore_config_refreshes_display_names(deps: dict, tmp_path) -> None:
    from mdf_viewer.settings import Settings
    s = Settings(path=tmp_path / "s.json")
    ctrl_with_settings = AppController(
        loader=deps["loader"],
        signal_browser=deps["browser"],
        plot_area=deps["plot"],
        active_signals_table=deps["table"],
        measurement_info_box=deps["info_box"],
        signal_info_box=deps["signal_info"],
        settings=s,
    )
    config = _make_viewer_config()
    deps["table"].reset_mock()
    ctrl_with_settings.restore_config(config, {})
    deps["table"].set_name_formatter.assert_called_once()


# ---------------------------------------------------------------------------
# restore_config — multi-tab (#106 M6)
# ---------------------------------------------------------------------------

def _wrap_tab_field(key, value):
    """Apply the same bare-name → SignalRef convenience wrapping
    _make_viewer_config() does, for helpers that build a TabConfig
    override directly via dataclasses.replace() instead."""
    from mdf_viewer.model.viewer_config import SignalRef

    def _ref(x):
        return x if isinstance(x, SignalRef) else SignalRef(name=x, measurement_index=0)

    if key in ("merged_groups", "synced_groups"):
        return tuple(tuple(_ref(n) for n in g) for g in value)
    if key == "selected_signal" and value is not None:
        return _ref(value)
    if key == "y_ranges" and isinstance(value, dict):
        return tuple((_ref(n), rng) for n, rng in value.items())
    return value


def _two_tab_viewer_config(**tab2_overrides):
    """Build a 2-tab ViewerConfig from _make_viewer_config()'s single tab,
    with the second tab's fields overridable independently — used to
    confirm restore_config() applies each tab's own saved state rather
    than reusing tab 1's for every tab."""
    import dataclasses
    config = _make_viewer_config()
    tab1 = config.tabs[0]
    tab2_overrides = {k: _wrap_tab_field(k, v) for k, v in tab2_overrides.items()}
    tab2 = dataclasses.replace(tab1, name="Tab 2", **tab2_overrides)
    return dataclasses.replace(config, tabs=(tab1, tab2))


@pytest.mark.requirement("REQ-FILE-094")
def test_restore_config_restores_every_tabs_axis_grouping(ctrl: AppController, deps: dict) -> None:
    plot2, table2 = MagicMock(), MagicMock()
    plot2.get_stripes.return_value = []
    ctrl.create_tab(plot2, table2)

    config = _two_tab_viewer_config(merged_groups=(("c", "d"),))
    config = _replace_tab(config, 0, merged_groups=(("a", "b"),))

    ctrl.restore_config(config, {})

    deps["plot"].restore_axis_grouping.assert_called_once()
    plot2.restore_axis_grouping.assert_called_once()
    assert deps["plot"].restore_axis_grouping.call_args[0][0] == [[("a", None), ("b", None)]]
    assert plot2.restore_axis_grouping.call_args[0][0] == [[("c", None), ("d", None)]]


@pytest.mark.requirement("REQ-FILE-094")
def test_restore_config_restores_every_tabs_zoom(ctrl: AppController, deps: dict) -> None:
    plot2, table2 = MagicMock(), MagicMock()
    plot2.get_stripes.return_value = []
    ctrl.create_tab(plot2, table2)

    config = _two_tab_viewer_config(x_range=(5.0, 15.0))
    config = _replace_tab(config, 0, x_range=(0.0, 10.0))

    ctrl.restore_config(config, {})

    deps["plot"].set_zoom_state.assert_called_once()
    plot2.set_zoom_state.assert_called_once()
    assert deps["plot"].set_zoom_state.call_args[0][0].x_range == (0.0, 10.0)
    assert plot2.set_zoom_state.call_args[0][0].x_range == (5.0, 15.0)


@pytest.mark.requirement("REQ-FILE-091")
def test_restore_config_restores_active_stripe_per_tab(ctrl: AppController, deps: dict) -> None:
    stripe0a, stripe0b = MagicMock(), MagicMock()
    deps["plot"].get_stripes.return_value = [stripe0a, stripe0b]
    plot2, table2 = MagicMock(), MagicMock()
    stripe1a, stripe1b = MagicMock(), MagicMock()
    plot2.get_stripes.return_value = [stripe1a, stripe1b]
    ctrl.create_tab(plot2, table2)

    config = _two_tab_viewer_config(active_stripe_index=0)
    config = _replace_tab(config, 0, active_stripe_index=1)

    ctrl.restore_config(config, {})

    deps["plot"].set_active_stripe.assert_called_once_with(stripe0b)
    plot2.set_active_stripe.assert_called_once_with(stripe1a)


@pytest.mark.requirement("REQ-FILE-091")
def test_restore_config_restores_active_tab_index(ctrl: AppController, deps: dict) -> None:
    import dataclasses
    plot2, table2 = MagicMock(), MagicMock()
    plot2.get_stripes.return_value = []
    ctrl.create_tab(plot2, table2)  # tab 1 now active

    config = _two_tab_viewer_config()
    config = dataclasses.replace(config, active_tab_index=0)

    ctrl.restore_config(config, {})

    assert ctrl.current_workspace.plot is deps["plot"]


def _replace_tab(config, index: int, **overrides):
    import dataclasses
    overrides = {k: _wrap_tab_field(k, v) for k, v in overrides.items()}
    tabs = list(config.tabs)
    tabs[index] = dataclasses.replace(tabs[index], **overrides)
    return dataclasses.replace(config, tabs=tuple(tabs))


@pytest.mark.requirement("REQ-FILE-094")
def test_restore_config_tab_index_beyond_workspaces_is_skipped(
    ctrl: AppController, deps: dict
) -> None:
    """A saved session with more tabs than currently exist (e.g. restore_config
    called before _build_tab_skeletons finished, or a defensive bounds-check)
    must not crash — extra tab configs are silently skipped."""
    config = _two_tab_viewer_config()  # 2 tabs saved, only 1 workspace exists
    ctrl.restore_config(config, {})  # must not raise
    deps["plot"].restore_axis_grouping.assert_called_once()


@pytest.mark.requirement("REQ-FILE-093")
def test_restore_config_with_real_measurements_does_not_hash_measurement(deps: dict) -> None:
    """LoadedMeasurement is a plain, unhashable @dataclass (mutable,
    field-equality __eq__, no unsafe_hash) — restore_config()'s
    measurement-aware disambiguation must never put a LoadedMeasurement
    directly into a dict/set key (id() instead), or this raises
    TypeError with any *real* multi-measurement pool. A bare MagicMock
    stand-in wouldn't catch this (MagicMock is hashable by default), so
    this test deliberately uses the real loader-pool machinery."""
    from mdf_viewer.model.viewer_config import SignalRef

    loader_a = _make_pool_loader()
    loader_b = _make_pool_loader()
    loader_a.load_signal.return_value = (_make_signal_data(), _make_metadata("RPM", gi=0, ci=1))
    loader_b.load_signal.return_value = (_make_signal_data(), _make_metadata("RPM", gi=0, ci=1))
    ctrl2 = _make_ctrl_with_loaders(deps, [loader_a, loader_b])
    ctrl2.replace_measurements(["a.mf4"])
    ctrl2.add_measurements(["b.mf4"])
    m1, m2 = ctrl2.measurements

    snap_a, snap_b = _make_snapshot("RPM"), _make_snapshot("RPM")
    resolved = {0: [(snap_a, 0, 1, m1), (snap_b, 0, 1, m2)]}

    config = _make_viewer_config(
        merged_groups=(
            (SignalRef(name="RPM", measurement_index=0), SignalRef(name="RPM", measurement_index=1)),
        ),
        y_ranges=((SignalRef(name="RPM", measurement_index=0), (1.0, 2.0)),),
        selected_signal=SignalRef(name="RPM", measurement_index=1),
    )

    ctrl2.restore_config(config, resolved, [m1, m2])  # must not raise TypeError


# ---------------------------------------------------------------------------
# on_merge_y_axis_requested / on_sync_y_axis_requested — dual-group guard (#84)
# ---------------------------------------------------------------------------

@pytest.mark.requirement("REQ-PLOT-031")
def test_merge_y_axis_calls_merge_signals_when_ungrouped(ctrl: AppController, deps: dict) -> None:
    deps["plot"].get_group_type.return_value = None
    ctrl.add_signal(0, 1)
    ctrl.add_signal(0, 2)
    ctrl.on_merge_y_axis_requested(ctrl.active_signals)
    deps["plot"].merge_signals.assert_called_once()


@pytest.mark.requirement("REQ-PLOT-033")
def test_merge_y_axis_rejected_when_signal_already_synced(
    ctrl: AppController, deps: dict
) -> None:
    deps["plot"].get_group_type.return_value = "synced"
    ctrl.add_signal(0, 1)
    ctrl.add_signal(0, 2)
    ctrl.on_merge_y_axis_requested(ctrl.active_signals)
    deps["plot"].merge_signals.assert_not_called()


@pytest.mark.requirement("REQ-PLOT-032")
def test_sync_y_axis_calls_sync_signals_when_ungrouped(ctrl: AppController, deps: dict) -> None:
    deps["plot"].get_group_type.return_value = None
    ctrl.add_signal(0, 1)
    ctrl.add_signal(0, 2)
    ctrl.on_sync_y_axis_requested(ctrl.active_signals)
    deps["plot"].sync_signals.assert_called_once()


@pytest.mark.requirement("REQ-PLOT-033")
def test_sync_y_axis_rejected_when_signal_already_merged(
    ctrl: AppController, deps: dict
) -> None:
    deps["plot"].get_group_type.return_value = "merged"
    ctrl.add_signal(0, 1)
    ctrl.add_signal(0, 2)
    ctrl.on_sync_y_axis_requested(ctrl.active_signals)
    deps["plot"].sync_signals.assert_not_called()


@pytest.mark.requirement("REQ-PLOT-031")
@pytest.mark.requirement("REQ-PLOT-032")
def test_refresh_table_group_state_pushes_merged_and_synced_sets(
    ctrl: AppController, deps: dict
) -> None:
    deps["plot"].get_group_type.return_value = None
    deps["plot"].get_merged_signals.return_value = {"merged-marker"}
    deps["plot"].get_synced_signals.return_value = {"synced-marker"}
    ctrl.add_signal(0, 1)
    ctrl.add_signal(0, 2)
    ctrl.on_merge_y_axis_requested(ctrl.active_signals)
    deps["table"].set_group_membership.assert_called_with({"merged-marker"}, {"synced-marker"})


# ---------------------------------------------------------------------------
# Plot Stripes
# ---------------------------------------------------------------------------

def test_add_signal_passes_stripe_through(ctrl: AppController, deps: dict) -> None:
    stripe = MagicMock()
    ctrl.add_signal(0, 1, stripe=stripe)
    deps["plot"].add_signal.assert_called_once()
    _, kwargs = deps["plot"].add_signal.call_args
    assert kwargs["stripe"] is stripe


def test_add_signal_defaults_stripe_to_none(ctrl: AppController, deps: dict) -> None:
    ctrl.add_signal(0, 1)
    _, kwargs = deps["plot"].add_signal.call_args
    assert kwargs["stripe"] is None


@pytest.mark.requirement("REQ-PLOT-190")
def test_create_stripe_delegates_to_plot(ctrl: AppController, deps: dict) -> None:
    stripe = MagicMock()
    deps["plot"].create_stripe.return_value = stripe
    assert ctrl.create_stripe() is stripe
    deps["plot"].create_stripe.assert_called_once()


@pytest.mark.requirement("REQ-PLOT-186")
def test_delete_stripe_refuses_last_stripe(ctrl: AppController, deps: dict) -> None:
    deps["plot"].get_stripes.return_value = ["only-stripe"]
    stripe = MagicMock()
    assert ctrl.delete_stripe(stripe) is False
    deps["plot"].delete_stripe.assert_not_called()


@pytest.mark.requirement("REQ-PLOT-194")
def test_delete_stripe_refuses_nonempty_without_force(ctrl: AppController, deps: dict) -> None:
    deps["plot"].get_stripes.return_value = ["s0", "s1"]
    deps["plot"].get_signals_in_stripe.return_value = ["sig"]
    stripe = MagicMock()
    assert ctrl.delete_stripe(stripe) is False
    deps["plot"].delete_stripe.assert_not_called()


def test_delete_stripe_deletes_directly_when_empty(ctrl: AppController, deps: dict) -> None:
    deps["plot"].get_stripes.return_value = ["s0", "s1"]
    deps["plot"].get_signals_in_stripe.return_value = []
    deps["plot"].delete_stripe.return_value = True
    stripe = MagicMock()
    assert ctrl.delete_stripe(stripe) is True
    deps["plot"].delete_stripe.assert_called_once_with(stripe)


@pytest.mark.requirement("REQ-PLOT-194")
def test_delete_stripe_with_force_removes_each_signal_via_full_pipeline(
    ctrl: AppController, deps: dict
) -> None:
    """Regression test: force-deleting a non-empty stripe must remove each
    signal via the full AppController.remove_signal pipeline (table row,
    cursor cleanup, active-list) — not just tear it down from the plot."""
    ctrl.add_signal(0, 1)
    ctrl.add_signal(0, 2)
    stripe = MagicMock()
    deps["plot"].get_stripes.return_value = ["s0", "s1"]
    deps["plot"].get_signals_in_stripe.return_value = list(ctrl.active_signals)
    deps["plot"].delete_stripe.return_value = True

    assert ctrl.delete_stripe(stripe, force=True) is True

    assert ctrl.active_signals == []
    assert deps["table"].remove_row.call_count == 2
    deps["plot"].delete_stripe.assert_called_once_with(stripe)


def test_get_stripes_delegates_to_plot(ctrl: AppController, deps: dict) -> None:
    deps["plot"].get_stripes.return_value = ["s0", "s1"]
    assert ctrl.get_stripes() == ["s0", "s1"]


def test_get_stripe_for_signal_delegates_to_plot(ctrl: AppController, deps: dict) -> None:
    ctrl.add_signal(0, 1)
    active = ctrl.active_signals[0]
    deps["plot"].get_stripe_for_signal.return_value = "s0"
    # add_signal() itself already calls get_stripe_for_signal (to resolve
    # which segment the new row belongs to) — reset before exercising the
    # method under test so the assertion below is only about this call.
    deps["plot"].get_stripe_for_signal.reset_mock()
    assert ctrl.get_stripe_for_signal(active) == "s0"
    deps["plot"].get_stripe_for_signal.assert_called_once_with(active)


def test_get_signals_in_stripe_delegates_to_plot(ctrl: AppController, deps: dict) -> None:
    stripe = MagicMock()
    deps["plot"].get_signals_in_stripe.return_value = ["a", "b"]
    assert ctrl.get_signals_in_stripe(stripe) == ["a", "b"]
    deps["plot"].get_signals_in_stripe.assert_called_once_with(stripe)


@pytest.mark.requirement("REQ-PLOT-202")
def test_move_signals_to_stripe_calls_plot_per_signal(ctrl: AppController, deps: dict) -> None:
    ctrl.add_signal(0, 1)
    ctrl.add_signal(0, 2)
    stripe = MagicMock()
    ctrl.move_signals_to_stripe(ctrl.active_signals, stripe)
    assert deps["plot"].move_signal_to_stripe.call_count == 2
    for active in ctrl.active_signals:
        deps["plot"].move_signal_to_stripe.assert_any_call(active, stripe)


@pytest.mark.requirement("REQ-PLOT-202")
def test_move_signals_to_stripe_updates_table_too(ctrl: AppController, deps: dict) -> None:
    # #100 postmortem: moving a signal must also update the AST's own
    # stripe-membership tracking, not just the plot's — otherwise deleting
    # the signal's old (now plot-side-empty) stripe orphans its AST row.
    ctrl.add_signal(0, 1)
    stripe = MagicMock()
    ctrl.move_signals_to_stripe(ctrl.active_signals, stripe)
    deps["table"].move_to_stripe.assert_called_once_with(ctrl.active_signals, stripe)


def test_move_signals_to_stripe_refreshes_cursor_labels(
    ctrl: AppController, deps: dict
) -> None:
    cursor_ctrl = MagicMock()
    ctrl.set_cursor_controller(cursor_ctrl)
    ctrl.add_signal(0, 1)
    cursor_ctrl.reset_mock()
    ctrl.move_signals_to_stripe(ctrl.active_signals, MagicMock())
    cursor_ctrl.refresh.assert_called_once()


@pytest.mark.requirement("REQ-PLOT-191")
def test_move_signals_to_new_stripe_creates_then_moves(ctrl: AppController, deps: dict) -> None:
    new_stripe = MagicMock()
    deps["plot"].create_stripe.return_value = new_stripe
    ctrl.add_signal(0, 1)
    ctrl.move_signals_to_new_stripe(ctrl.active_signals)
    deps["plot"].create_stripe.assert_called_once()
    deps["plot"].move_signal_to_stripe.assert_called_once_with(ctrl.active_signals[0], new_stripe)


@pytest.mark.requirement("REQ-PLOT-191")
def test_move_signals_to_new_stripe_updates_table_too(ctrl: AppController, deps: dict) -> None:
    new_stripe = MagicMock()
    deps["plot"].create_stripe.return_value = new_stripe
    ctrl.add_signal(0, 1)
    ctrl.move_signals_to_new_stripe(ctrl.active_signals)
    deps["table"].move_to_stripe.assert_called_once_with(ctrl.active_signals, new_stripe)


def test_move_signals_to_new_stripe_refreshes_cursor_labels(
    ctrl: AppController, deps: dict
) -> None:
    cursor_ctrl = MagicMock()
    ctrl.set_cursor_controller(cursor_ctrl)
    ctrl.add_signal(0, 1)
    cursor_ctrl.reset_mock()
    ctrl.move_signals_to_new_stripe(ctrl.active_signals)
    cursor_ctrl.refresh.assert_called_once()


# ---------------------------------------------------------------------------
# Plot background color (#117)
# ---------------------------------------------------------------------------

def _ctrl_with_background_color(tmp_path, deps: dict, color: tuple) -> AppController:
    from mdf_viewer.settings import Settings
    s = Settings(path=tmp_path / "s.json")
    s.plot_background_color = color
    return AppController(
        loader=deps["loader"],
        signal_browser=deps["browser"],
        plot_area=deps["plot"],
        active_signals_table=deps["table"],
        measurement_info_box=deps["info_box"],
        signal_info_box=deps["signal_info"],
        settings=s,
    )


@pytest.mark.requirement("REQ-PLOT-015")
def test_create_stripe_applies_default_background_without_settings(
    ctrl: AppController, deps: dict
) -> None:
    new_stripe = MagicMock()
    deps["plot"].create_stripe.return_value = new_stripe
    ctrl.create_stripe()
    new_stripe.set_background.assert_called_once_with((0, 0, 0))


@pytest.mark.requirement("REQ-PLOT-015")
def test_create_stripe_applies_configured_background_color(
    tmp_path, deps: dict
) -> None:
    ctrl = _ctrl_with_background_color(tmp_path, deps, (64, 64, 64))
    new_stripe = MagicMock()
    deps["plot"].create_stripe.return_value = new_stripe
    ctrl.create_stripe()
    new_stripe.set_background.assert_called_once_with((64, 64, 64))


@pytest.mark.requirement("REQ-PLOT-015")
def test_move_signals_to_new_stripe_applies_background_color(
    tmp_path, deps: dict
) -> None:
    ctrl = _ctrl_with_background_color(tmp_path, deps, (64, 64, 64))
    new_stripe = MagicMock()
    deps["plot"].create_stripe.return_value = new_stripe
    ctrl.add_signal(0, 1)
    ctrl.move_signals_to_new_stripe(ctrl.active_signals)
    new_stripe.set_background.assert_called_once_with((64, 64, 64))


@pytest.mark.requirement("REQ-PLOT-016")
def test_refresh_plot_background_pushes_to_every_open_tab(
    tmp_path, deps: dict
) -> None:
    ctrl = _ctrl_with_background_color(tmp_path, deps, (64, 64, 64))
    other_plot = MagicMock()
    ctrl.create_tab(other_plot, MagicMock())

    ctrl.refresh_plot_background()

    deps["plot"].set_background.assert_called_once_with((64, 64, 64))
    other_plot.set_background.assert_called_once_with((64, 64, 64))


# ---------------------------------------------------------------------------
# Signal Browser view mode (#141)
# ---------------------------------------------------------------------------

def _ctrl_with_view_mode(tmp_path, deps: dict, mode: str):
    from mdf_viewer.settings import Settings
    s = Settings(path=tmp_path / "s.json")
    s.signal_browser_view_mode = mode
    ctrl = AppController(
        loader=deps["loader"],
        signal_browser=deps["browser"],
        plot_area=deps["plot"],
        active_signals_table=deps["table"],
        measurement_info_box=deps["info_box"],
        signal_info_box=deps["signal_info"],
        settings=s,
    )
    return ctrl, s


@pytest.mark.requirement("REQ-BROWSER-063")
def test_init_pushes_saved_view_mode_to_browser(tmp_path, deps: dict) -> None:
    _ctrl_with_view_mode(tmp_path, deps, "tree")
    deps["browser"].set_view_mode.assert_called_once_with("tree")


def test_init_without_settings_does_not_touch_view_mode(ctrl: AppController, deps: dict) -> None:
    deps["browser"].set_view_mode.assert_not_called()


@pytest.mark.requirement("REQ-BROWSER-063")
def test_refresh_signal_browser_view_mode_pushes_and_repopulates(
    tmp_path, deps: dict
) -> None:
    ctrl, s = _ctrl_with_view_mode(tmp_path, deps, "flat")
    deps["browser"].set_view_mode.reset_mock()
    deps["browser"].populate_all.reset_mock()
    s.signal_browser_view_mode = "tree"

    ctrl.refresh_signal_browser_view_mode()

    deps["browser"].set_view_mode.assert_called_once_with("tree")
    deps["browser"].populate_all.assert_called_once()


# ---------------------------------------------------------------------------
# Zoom scope (fixed: Zoom to Fit always all stripes, Zoom Y to View always
# the active stripe only — #170)
# ---------------------------------------------------------------------------

@pytest.mark.requirement("REQ-PLOT-053")
def test_zoom_to_fit_takes_no_scope_argument(
    ctrl: AppController, deps: dict
) -> None:
    ctrl.zoom_to_fit()
    deps["plot"].zoom_to_fit.assert_called_once_with()


@pytest.mark.requirement("REQ-PLOT-054")
def test_zoom_y_to_view_takes_no_scope_argument(
    ctrl: AppController, deps: dict
) -> None:
    ctrl.zoom_y_to_view()
    deps["plot"].zoom_y_to_view.assert_called_once_with()


@pytest.mark.requirement("REQ-PLOT-059")
def test_on_y_autozoom_requested_calls_autozoom_for_each_signal(
    ctrl: AppController, deps: dict
) -> None:
    ctrl.add_signal(0, 1)
    ctrl.add_signal(0, 2)
    ctrl.on_y_autozoom_requested(ctrl.active_signals)
    assert deps["plot"].autozoom_to_signal.call_count == 2
    called_with = {c.args[0] for c in deps["plot"].autozoom_to_signal.call_args_list}
    assert called_with == set(ctrl.active_signals)


@pytest.mark.requirement("REQ-PLOT-059")
def test_on_y_autozoom_requested_filters_out_stale_signals(
    ctrl: AppController, deps: dict
) -> None:
    ctrl.add_signal(0, 1)
    stale = ActiveSignal(
        data=SignalData(timestamps=np.array([0.0]), samples=np.array([0.0])),
        metadata=SignalMetadata(name="stale", unit="", group_index=0, channel_index=9),
        color=QColor(1, 2, 3),
    )
    ctrl.on_y_autozoom_requested(ctrl.active_signals + [stale])
    deps["plot"].autozoom_to_signal.assert_called_once_with(ctrl.active_signals[0])


@pytest.mark.requirement("REQ-PLOT-059")
def test_on_y_autozoom_requested_noop_with_no_valid_signals(
    ctrl: AppController, deps: dict
) -> None:
    ctrl.on_y_autozoom_requested([])
    deps["plot"].autozoom_to_signal.assert_not_called()




# ---------------------------------------------------------------------------
# Event bus (#70)
# ---------------------------------------------------------------------------

def _two_distinct_signals(deps: dict) -> None:
    """Make deps["loader"] return metadata matching whatever indices are requested."""
    deps["loader"].load_signal.side_effect = (
        lambda gi, ci: (_make_signal_data(), _make_metadata(name=f"s{ci}", gi=gi, ci=ci))
    )


@pytest.mark.requirement("REQ-PLUGIN-010")
def test_load_file_emits_file_loaded(ctrl: AppController) -> None:
    seen = []
    ctrl.events.file_loaded.connect(seen.append)
    ctrl.load_file("test.mf4")
    assert len(seen) == 1
    assert seen[0].path == "test.mf4"


@pytest.mark.requirement("REQ-PLUGIN-020")
def test_add_signal_emits_signal_added(ctrl: AppController) -> None:
    seen = []
    ctrl.events.signal_added.connect(seen.append)
    ctrl.add_signal(0, 1)
    assert len(seen) == 1
    assert seen[0].signal is ctrl.active_signals[0]
    assert seen[0].stripe is None


@pytest.mark.requirement("REQ-PLUGIN-020")
def test_add_signal_passes_stripe_in_event(ctrl: AppController) -> None:
    stripe = MagicMock()
    seen = []
    ctrl.events.signal_added.connect(seen.append)
    ctrl.add_signal(0, 1, stripe=stripe)
    assert seen[0].stripe is stripe


@pytest.mark.requirement("REQ-PLUGIN-020")
def test_add_signal_duplicate_does_not_emit(ctrl: AppController) -> None:
    ctrl.add_signal(0, 1)
    seen = []
    ctrl.events.signal_added.connect(seen.append)
    ctrl.add_signal(0, 1)  # duplicate — no-op
    assert seen == []


@pytest.mark.requirement("REQ-PLUGIN-030")
def test_remove_signal_emits_signal_removed(ctrl: AppController) -> None:
    ctrl.add_signal(0, 1)
    active = ctrl.active_signals[0]
    seen = []
    ctrl.events.signal_removed.connect(seen.append)
    ctrl.remove_signal(active)
    assert len(seen) == 1
    assert seen[0].signal is active


@pytest.mark.requirement("REQ-PLUGIN-030")
def test_remove_signal_noop_does_not_emit(ctrl: AppController, deps: dict) -> None:
    other = ActiveSignal(data=_make_signal_data(), metadata=_make_metadata(), color=(1, 2, 3))
    seen = []
    ctrl.events.signal_removed.connect(seen.append)
    ctrl.remove_signal(other)  # not active — no-op
    assert seen == []


@pytest.mark.requirement("REQ-PLUGIN-030")
def test_remove_signals_emits_once_per_signal(ctrl: AppController, deps: dict) -> None:
    _two_distinct_signals(deps)
    ctrl.add_signal(0, 1)
    ctrl.add_signal(0, 2)
    actives = list(ctrl.active_signals)
    seen = []
    ctrl.events.signal_removed.connect(seen.append)
    ctrl.remove_signals(actives)
    assert [e.signal for e in seen] == actives


@pytest.mark.requirement("REQ-PLUGIN-030")
def test_remove_all_emits_once_per_signal(ctrl: AppController, deps: dict) -> None:
    _two_distinct_signals(deps)
    ctrl.add_signal(0, 1)
    ctrl.add_signal(0, 2)
    actives = list(ctrl.active_signals)
    seen = []
    ctrl.events.signal_removed.connect(seen.append)
    ctrl.remove_all()
    assert [e.signal for e in seen] == actives


@pytest.mark.requirement("REQ-PLUGIN-040")
def test_set_selected_signal_emits_selection_changed(ctrl: AppController) -> None:
    ctrl.add_signal(0, 1)
    active = ctrl.active_signals[0]
    seen = []
    ctrl.events.selection_changed.connect(seen.append)
    ctrl.set_selected_signal(active)
    assert len(seen) == 1
    assert seen[0].selected == [active]


@pytest.mark.requirement("REQ-PLUGIN-040")
def test_set_selected_signal_none_emits_empty_selection(ctrl: AppController) -> None:
    ctrl.add_signal(0, 1)
    ctrl.set_selected_signal(ctrl.active_signals[0])
    seen = []
    ctrl.events.selection_changed.connect(seen.append)
    ctrl.set_selected_signal(None)
    assert seen[0].selected == []


@pytest.mark.requirement("REQ-PLUGIN-040")
def test_set_multi_selected_emits_selection_changed(ctrl: AppController, deps: dict) -> None:
    _two_distinct_signals(deps)
    ctrl.add_signal(0, 1)
    ctrl.add_signal(0, 2)
    actives = list(ctrl.active_signals)
    seen = []
    ctrl.events.selection_changed.connect(seen.append)
    ctrl.set_multi_selected(actives)
    assert seen[0].selected == actives


def test_close_measurement_emits_measurement_closed(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    (m1,) = ctrl2.measurements
    seen = []
    ctrl2.events.measurement_closed.connect(seen.append)
    ctrl2.close_measurement(m1)
    assert len(seen) == 1
    assert seen[0].label == m1.label
    assert seen[0].is_virtual is False
    assert seen[0].owner_plugin is None


def test_load_file_emits_measurement_closed_for_previous_measurement(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    (m1,) = ctrl2.measurements
    seen = []
    ctrl2.events.measurement_closed.connect(seen.append)
    ctrl2.load_file("b.mf4")
    assert [e.label for e in seen] == [m1.label]


def test_replace_measurements_emits_measurement_closed_for_every_old_measurement(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(
        deps, [_make_pool_loader(), _make_pool_loader(), _make_pool_loader()],
    )
    ctrl2.replace_measurements(["a.mf4", "b.mf4"])
    m1, m2 = ctrl2.measurements
    seen = []
    ctrl2.events.measurement_closed.connect(seen.append)
    ctrl2.replace_measurements(["c.mf4"])
    assert {e.label for e in seen} == {m1.label, m2.label}


# ---------------------------------------------------------------------------
# create_tab / switch_tab / remove_tab (#99 Main Widget Tabs)
# ---------------------------------------------------------------------------

@pytest.mark.requirement("REQ-PLOT-240")
def test_create_tab_adds_workspace_and_makes_it_active(ctrl: AppController) -> None:
    plot2, table2 = MagicMock(), MagicMock()
    workspace = ctrl.create_tab(plot2, table2)
    assert len(ctrl._workspaces) == 2
    assert ctrl.current_workspace is workspace
    assert ctrl.current_workspace.plot is plot2
    assert ctrl.current_workspace.table is table2


@pytest.mark.requirement("REQ-PLOT-245")
def test_create_tab_pushes_current_measurement_axes_to_new_tab(deps: dict) -> None:
    """A newly created tab must show the same per-measurement axis rows as
    every other open tab immediately, not just after the next pool-mutating
    event (add/replace/close/rename/sync-toggle/primary-change) happens to
    fire (#124)."""
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])

    plot2, table2 = MagicMock(), MagicMock()
    ctrl2.create_tab(plot2, table2)

    plot2.refresh_measurement_axes.assert_called_with(ctrl2.measurements, False)


@pytest.mark.requirement("REQ-PLOT-160")
def test_create_tab_pushes_current_display_name_formatter_to_new_tab(ctrl: AppController) -> None:
    """A newly created tab's Active Signals Table must show shortened/
    measurement-prefixed names immediately, matching every other open tab
    — not its own raw-name default until some unrelated event happens to
    call refresh_display_names() again (#131, found live-testing #119)."""
    plot2, table2 = MagicMock(), MagicMock()
    ctrl.create_tab(plot2, table2)
    table2.set_name_formatter.assert_called_once()


@pytest.mark.requirement("REQ-PLOT-241")
def test_create_tab_starts_with_no_active_signals(ctrl: AppController) -> None:
    ctrl.add_signal(0, 1)
    assert ctrl.active_signals != []
    ctrl.create_tab(MagicMock(), MagicMock())
    assert ctrl.active_signals == []


# ---------------------------------------------------------------------------
# create_xaxis_tab (#86 — X-Axis Signal tabs)
# ---------------------------------------------------------------------------

@pytest.mark.requirement("REQ-XAXIS-010")
def test_create_xaxis_tab_adds_workspace_and_makes_it_active(ctrl: AppController) -> None:
    plot2, table2 = MagicMock(), MagicMock()
    axis = _make_active(name="axis")
    workspace = ctrl.create_xaxis_tab(plot2, table2, axis)
    assert len(ctrl._workspaces) == 2
    assert ctrl.current_workspace is workspace
    assert workspace.view_type == "xaxis"
    assert workspace.axis_signal is axis


def test_create_xaxis_tab_pushes_axis_signal_to_plot_area(ctrl: AppController) -> None:
    plot2, table2 = MagicMock(), MagicMock()
    axis = _make_active(name="axis")
    ctrl.create_xaxis_tab(plot2, table2, axis)
    plot2.set_axis_signal.assert_called_once_with(axis)


@pytest.mark.requirement("REQ-XAXIS-030")
def test_create_xaxis_tab_pushes_axis_signal_to_table(ctrl: AppController) -> None:
    plot2, table2 = MagicMock(), MagicMock()
    axis = _make_active(name="axis")
    ctrl.create_xaxis_tab(plot2, table2, axis)
    table2.set_axis_signal.assert_called_once_with(axis)


def test_create_tab_defaults_to_plot_view_type(ctrl: AppController) -> None:
    assert ctrl.current_workspace.view_type == "plot"
    assert ctrl.current_workspace.axis_signal is None


@pytest.mark.requirement("REQ-PLOT-231")
def test_tabs_isolate_active_signals(ctrl: AppController, deps: dict) -> None:
    """Adding a signal in tab A must not appear in tab B, and vice versa."""
    _two_distinct_signals(deps)
    ctrl.add_signal(0, 1)
    tab_a_signals = list(ctrl.active_signals)

    ctrl.create_tab(MagicMock(), MagicMock())
    ctrl.add_signal(0, 2)
    tab_b_signals = list(ctrl.active_signals)

    assert tab_a_signals != tab_b_signals
    ctrl.switch_tab(0)
    assert ctrl.active_signals == tab_a_signals
    ctrl.switch_tab(1)
    assert ctrl.active_signals == tab_b_signals


@pytest.mark.requirement("REQ-BROWSER-040")
def test_same_channel_can_be_active_in_two_tabs(ctrl: AppController) -> None:
    """REQ-BROWSER-040's 'already active' check is scoped to the current tab."""
    added_in_tab_a = ctrl.add_signal(0, 1)
    ctrl.create_tab(MagicMock(), MagicMock())
    added_in_tab_b = ctrl.add_signal(0, 1)
    assert added_in_tab_a is True
    assert added_in_tab_b is True


def test_tabs_isolate_selection(ctrl: AppController) -> None:
    ctrl.add_signal(0, 1)
    sig_a = ctrl.active_signals[0]
    ctrl.set_selected_signal(sig_a)

    ctrl.create_tab(MagicMock(), MagicMock())
    assert ctrl.selected_signal is None
    ctrl.add_signal(0, 1)
    sig_b = ctrl.active_signals[0]
    ctrl.set_selected_signal(sig_b)

    ctrl.switch_tab(0)
    assert ctrl.selected_signal is sig_a
    ctrl.switch_tab(1)
    assert ctrl.selected_signal is sig_b


def test_switch_tab_out_of_range_is_noop(ctrl: AppController) -> None:
    original = ctrl.current_workspace
    ctrl.switch_tab(5)
    assert ctrl.current_workspace is original
    ctrl.switch_tab(-1)
    assert ctrl.current_workspace is original


@pytest.mark.requirement("REQ-PLOT-254")
def test_remove_tab_refuses_when_only_one_tab(ctrl: AppController) -> None:
    ctrl.remove_tab(0)
    assert len(ctrl._workspaces) == 1


@pytest.mark.requirement("REQ-PLOT-254")
def test_remove_tab_clears_signals_even_when_only_one_tab(ctrl: AppController, deps: dict) -> None:
    """Closing the last tab keeps its TabWorkspace alive (current_workspace
    must never be empty) rather than dropping it, but "close anyway" must
    still discard its content — a stale, still-populated workspace left
    behind here is what caused the view to reuse a widget that, before this
    fix, still looked "active" even though the tab had supposedly been
    closed (#130, found live-testing #124)."""
    sig = ActiveSignal(data=_make_signal_data(), metadata=_make_metadata(), color=QColor(255, 0, 0))
    ctrl.current_workspace.active.append(sig)

    ctrl.remove_tab(0)

    assert len(ctrl._workspaces) == 1
    assert ctrl.current_workspace.active == []
    deps["plot"].remove_signal.assert_called_once_with(sig)
    deps["table"].clear.assert_called_once()


def test_remove_tab_removes_workspace(ctrl: AppController) -> None:
    workspace_a = ctrl.current_workspace
    ctrl.create_tab(MagicMock(), MagicMock())
    workspace_b = ctrl.current_workspace
    ctrl.remove_tab(1)
    assert list(ctrl._workspaces) == [workspace_a]
    assert ctrl.current_workspace is workspace_a
    assert workspace_b not in ctrl._workspaces


def test_remove_tab_removes_signals_still_active_in_it(ctrl: AppController) -> None:
    """Closing a tab that still has signals in it (the view allows this after
    a confirmation prompt) must run each one through the normal remove_signal
    pipeline, not just drop the TabWorkspace — otherwise every curve/ViewBox/
    axis in that tab's plot leaks silently (found while scanning for the same
    leak class as the stripe/signal-lifecycle bugs in plot_stripe.py, #120)."""
    plot_b, table_b = MagicMock(), MagicMock()
    ctrl.create_tab(plot_b, table_b)
    workspace_b = ctrl.current_workspace
    sig = ActiveSignal(data=_make_signal_data(), metadata=_make_metadata(), color=QColor(255, 0, 0))
    workspace_b.active.append(sig)

    ctrl.remove_tab(1)

    plot_b.remove_signal.assert_called_once_with(sig)
    table_b.clear.assert_called_once()


# ---------------------------------------------------------------------------
# Duplicate Tab / Copy Signals to new Tab (#119)
# ---------------------------------------------------------------------------

def _make_active(name="sig", gi=0, ci=1, color=None, **kwargs) -> ActiveSignal:
    return ActiveSignal(
        data=_make_signal_data(),
        metadata=_make_metadata(name=name, gi=gi, ci=ci),
        color=color or QColor(1, 2, 3),
        **kwargs,
    )


@pytest.mark.requirement("REQ-PLOT-265")
def test_clone_active_signal_shares_data_and_copies_display_properties(ctrl: AppController) -> None:
    old = _make_active(
        line_style="dashes", line_width=3, marker_shape="square", display_mode="marker",
        step_mode=True, enum_display_table=False, enum_display_cursor=True, enum_display_yaxis=True,
    )
    new = ctrl._clone_active_signal(old)
    assert new is not old
    assert new.data is old.data
    assert new.metadata is old.metadata
    assert new.measurement is old.measurement
    assert new.color == old.color
    assert new.line_style == "dashes"
    assert new.line_width == 3
    assert new.marker_shape == "square"
    assert new.display_mode == "marker"
    assert new.step_mode is True
    assert new.enum_display_table is False
    assert new.enum_display_cursor is True
    assert new.enum_display_yaxis is True
    assert new.curve is None
    assert new.view_box is None


@pytest.mark.requirement("REQ-PLOT-268")
def test_copy_signals_to_new_tab_preserves_order_color_and_display_props(
    ctrl: AppController, deps: dict
) -> None:
    """Order must be sourced from workspace.active (its order survives a
    same-stripe drag-reorder), not PlotStripesArea.get_signals_in_stripe()'s
    insertion order — a real bug caught by architecture review before
    implementation (#119)."""
    stripe = MagicMock()
    sig_a = _make_active(name="a", color=QColor(10, 10, 10), line_style="dots")
    sig_b = _make_active(name="b", color=QColor(20, 20, 20))
    source = ctrl.current_workspace
    source.active.extend([sig_b, sig_a])  # deliberately not insertion order
    source.color_index = 5
    deps["plot"].get_stripes.return_value = [stripe]
    deps["plot"].get_stripe_for_signal.side_effect = lambda a: stripe

    dest_plot, dest_table = MagicMock(), MagicMock()
    dest_stripe = MagicMock()
    dest_plot.get_stripes.return_value = [dest_stripe]
    ctrl.create_tab(dest_plot, dest_table)
    dest = ctrl.current_workspace

    ctrl.copy_signals_to_new_tab(0, 1)

    assert [s.metadata.name for s in dest.active] == ["b", "a"]
    assert dest.active[0].color == sig_b.color
    assert dest.active[1].line_style == "dots"
    assert dest.color_index == 5
    dest_plot.add_signal.assert_has_calls(
        [call(dest.active[0], stripe=dest_stripe), call(dest.active[1], stripe=dest_stripe)]
    )
    dest_table.add_row.assert_has_calls(
        [call(dest.active[0], dest_stripe), call(dest.active[1], dest_stripe)]
    )


@pytest.mark.requirement("REQ-PLOT-267")
def test_copy_signals_to_new_tab_does_not_touch_zoom_grouping_or_cursor(
    ctrl: AppController, deps: dict
) -> None:
    stripe = MagicMock()
    source = ctrl.current_workspace
    source.active.append(_make_active())
    deps["plot"].get_stripes.return_value = [stripe]
    deps["plot"].get_stripe_for_signal.side_effect = lambda a: stripe

    dest_plot, dest_table = MagicMock(), MagicMock()
    dest_plot.get_stripes.return_value = [MagicMock()]
    ctrl.create_tab(dest_plot, dest_table)
    dest_cursor = MagicMock()
    ctrl.current_workspace.cursor_ctrl = dest_cursor

    ctrl.copy_signals_to_new_tab(0, 1)

    dest_plot.set_zoom_state.assert_not_called()
    dest_plot.restore_axis_grouping.assert_not_called()
    dest_cursor.restore.assert_not_called()


@pytest.mark.requirement("REQ-PLUGIN-020")
def test_copy_signals_to_new_tab_emits_signal_added_per_signal(
    ctrl: AppController, deps: dict
) -> None:
    stripe = MagicMock()
    source = ctrl.current_workspace
    source.active.extend([_make_active(name="a"), _make_active(name="b")])
    deps["plot"].get_stripes.return_value = [stripe]
    deps["plot"].get_stripe_for_signal.side_effect = lambda a: stripe

    dest_plot, dest_table = MagicMock(), MagicMock()
    dest_stripe = MagicMock()
    dest_plot.get_stripes.return_value = [dest_stripe]
    ctrl.create_tab(dest_plot, dest_table)
    dest = ctrl.current_workspace
    seen = []
    ctrl.events.signal_added.connect(seen.append)

    ctrl.copy_signals_to_new_tab(0, 1)

    assert len(seen) == 2
    assert [e.signal for e in seen] == list(dest.active)
    assert all(e.stripe is dest_stripe and e.tab is dest for e in seen)


def test_copy_signals_to_new_tab_refreshes_z_order_on_destination(
    ctrl: AppController, deps: dict
) -> None:
    """Every normal add_signal() call ends with refresh_z_order() — bypassing
    it (as this method must, to avoid loader I/O) would leave cloned curves
    at an arbitrary Z-order (#119 review finding)."""
    stripe = MagicMock()
    source = ctrl.current_workspace
    source.active.append(_make_active())
    deps["plot"].get_stripes.return_value = [stripe]
    deps["plot"].get_stripe_for_signal.side_effect = lambda a: stripe

    dest_plot, dest_table = MagicMock(), MagicMock()
    dest_plot.get_stripes.return_value = [MagicMock()]
    ctrl.create_tab(dest_plot, dest_table)

    ctrl.copy_signals_to_new_tab(0, 1)

    dest_plot.set_selected_signals.assert_called_once()


def test_copy_signals_to_new_tab_from_empty_source_adds_nothing(
    ctrl: AppController, deps: dict
) -> None:
    deps["plot"].get_stripes.return_value = [MagicMock()]
    dest_plot, dest_table = MagicMock(), MagicMock()
    dest_plot.get_stripes.return_value = [MagicMock()]
    ctrl.create_tab(dest_plot, dest_table)

    ctrl.copy_signals_to_new_tab(0, 1)

    assert ctrl.current_workspace.active == []
    dest_plot.add_signal.assert_not_called()


@pytest.mark.requirement("REQ-PLOT-265")
def test_duplicate_tab_signals_clones_into_matching_stripe(
    ctrl: AppController, deps: dict
) -> None:
    """Signals must land in the destination stripe that matches their
    source stripe's *position*, not just get flattened into one — the
    stripe skeleton (built by the view before this runs) already lines up
    dest stripes 1:1 with source stripes in the same order."""
    stripe_1, stripe_2 = MagicMock(), MagicMock()
    sig_1 = _make_active(name="in-stripe-1")
    sig_2 = _make_active(name="in-stripe-2")
    source = ctrl.current_workspace
    source.active.extend([sig_1, sig_2])
    source.color_index = 7
    deps["plot"].get_stripes.return_value = [stripe_1, stripe_2]
    deps["plot"].get_stripe_for_signal.side_effect = (
        lambda a: stripe_1 if a is sig_1 else stripe_2
    )
    deps["plot"].get_zoom_state.return_value = _make_zoom_state()
    deps["plot"].get_axis_grouping.return_value = ([], [])

    dest_plot, dest_table = MagicMock(), MagicMock()
    dest_stripe_1, dest_stripe_2 = MagicMock(), MagicMock()
    dest_plot.get_stripes.return_value = [dest_stripe_1, dest_stripe_2]
    ctrl.create_tab(dest_plot, dest_table)
    dest = ctrl.current_workspace

    ctrl.duplicate_tab_signals(0, 1)

    assert len(dest.active) == 2
    dest_plot.add_signal.assert_has_calls(
        [call(dest.active[0], stripe=dest_stripe_1), call(dest.active[1], stripe=dest_stripe_2)]
    )
    assert dest.color_index == 7


def test_duplicate_tab_signals_from_empty_source_builds_no_signals(
    ctrl: AppController, deps: dict
) -> None:
    deps["plot"].get_stripes.return_value = [MagicMock()]
    deps["plot"].get_zoom_state.return_value = _make_zoom_state()
    deps["plot"].get_axis_grouping.return_value = ([], [])
    dest_plot, dest_table = MagicMock(), MagicMock()
    dest_plot.get_stripes.return_value = [MagicMock()]
    ctrl.create_tab(dest_plot, dest_table)

    ctrl.duplicate_tab_signals(0, 1)

    assert ctrl.current_workspace.active == []
    dest_plot.add_signal.assert_not_called()


@pytest.mark.requirement("REQ-PLOT-265")
def test_duplicate_tab_signals_remaps_zoom_state_to_cloned_signals(
    ctrl: AppController, deps: dict
) -> None:
    """ZoomState.y_ranges is keyed by ActiveSignal object identity — the
    source's captured state must be remapped through old-to-new before
    being applied to the destination's (distinct) cloned objects, or the
    restore would silently apply nothing (#119 architecture note)."""
    stripe = MagicMock()
    sig = _make_active(name="sig")
    source = ctrl.current_workspace
    source.active.append(sig)
    deps["plot"].get_stripes.return_value = [stripe]
    deps["plot"].get_stripe_for_signal.side_effect = lambda a: stripe
    deps["plot"].get_zoom_state.return_value = ZoomState(x_range=(1.0, 9.0), y_ranges={sig: (2.0, 3.0)})
    deps["plot"].get_axis_grouping.return_value = ([], [])

    dest_plot, dest_table = MagicMock(), MagicMock()
    dest_plot.get_stripes.return_value = [MagicMock()]
    ctrl.create_tab(dest_plot, dest_table)
    dest = ctrl.current_workspace

    ctrl.duplicate_tab_signals(0, 1)

    dest_plot.set_zoom_state.assert_called_once()
    applied_state, applied_signals = dest_plot.set_zoom_state.call_args.args
    assert applied_state.x_range == (1.0, 9.0)
    assert list(applied_state.y_ranges.keys()) == list(dest.active)
    assert applied_state.y_ranges[dest.active[0]] == (2.0, 3.0)
    assert applied_signals == dest.active


@pytest.mark.requirement("REQ-PLOT-265")
def test_duplicate_tab_signals_restores_axis_grouping_with_no_remap(
    ctrl: AppController, deps: dict
) -> None:
    """get_axis_grouping()/restore_axis_grouping() already match by
    (name, id(measurement)) — a clone keeps the same name/measurement, so
    the source's captured pairs pass straight through unmodified."""
    stripe = MagicMock()
    source = ctrl.current_workspace
    source.active.append(_make_active(name="sig"))
    deps["plot"].get_stripes.return_value = [stripe]
    deps["plot"].get_stripe_for_signal.side_effect = lambda a: stripe
    deps["plot"].get_zoom_state.return_value = _make_zoom_state()
    merged = [[("sig", None)]]
    synced = [[]]
    deps["plot"].get_axis_grouping.return_value = (merged, synced)

    dest_plot, dest_table = MagicMock(), MagicMock()
    dest_plot.get_stripes.return_value = [MagicMock()]
    ctrl.create_tab(dest_plot, dest_table)
    dest = ctrl.current_workspace

    ctrl.duplicate_tab_signals(0, 1)

    dest_plot.restore_axis_grouping.assert_called_once_with(merged, synced, dest.active)


@pytest.mark.requirement("REQ-PLOT-265")
def test_duplicate_tab_signals_restores_cursor_state(ctrl: AppController, deps: dict) -> None:
    stripe = MagicMock()
    source = ctrl.current_workspace
    source.active.append(_make_active())
    deps["plot"].get_stripes.return_value = [stripe]
    deps["plot"].get_stripe_for_signal.side_effect = lambda a: stripe
    deps["plot"].get_zoom_state.return_value = _make_zoom_state()
    deps["plot"].get_axis_grouping.return_value = ([], [])
    source.cursor_ctrl = MagicMock()
    source.cursor_ctrl.snapshot.return_value = {"mode": "BOTH", "positions": [1.0, 2.0]}

    dest_plot, dest_table = MagicMock(), MagicMock()
    dest_plot.get_stripes.return_value = [MagicMock()]
    ctrl.create_tab(dest_plot, dest_table)
    ctrl.current_workspace.cursor_ctrl = MagicMock()

    ctrl.duplicate_tab_signals(0, 1)

    ctrl.current_workspace.cursor_ctrl.restore.assert_called_once_with(
        {"mode": "BOTH", "positions": [1.0, 2.0]}
    )


@pytest.mark.requirement("REQ-PLOT-266")
def test_duplicate_tab_signals_no_cursor_restore_when_dest_has_none(
    ctrl: AppController, deps: dict
) -> None:
    """New tab starts with no selection (REQ-PLOT-266) — cursor restore is
    skipped gracefully (not a crash) when either side has no cursor_ctrl,
    same as every other cursor_ctrl-guarded call in this class."""
    stripe = MagicMock()
    source = ctrl.current_workspace
    source.active.append(_make_active())
    deps["plot"].get_stripes.return_value = [stripe]
    deps["plot"].get_stripe_for_signal.side_effect = lambda a: stripe
    deps["plot"].get_zoom_state.return_value = _make_zoom_state()
    deps["plot"].get_axis_grouping.return_value = ([], [])
    source.cursor_ctrl = MagicMock()

    dest_plot, dest_table = MagicMock(), MagicMock()
    dest_plot.get_stripes.return_value = [MagicMock()]
    ctrl.create_tab(dest_plot, dest_table)
    # dest.cursor_ctrl stays None (default) — must not raise

    ctrl.duplicate_tab_signals(0, 1)  # no exception


def test_refresh_display_names_updates_every_tab_table(ctrl: AppController, deps: dict) -> None:
    """Display-name shortening is a global preference (REQ-PLOT-160) — every
    tab's table gets the new formatter, not just the currently active one."""
    table2 = MagicMock()
    ctrl.create_tab(MagicMock(), table2)  # also pushes the formatter itself (#131)
    ctrl.switch_tab(0)
    deps["table"].set_name_formatter.reset_mock()
    table2.set_name_formatter.reset_mock()

    ctrl.refresh_display_names()

    deps["table"].set_name_formatter.assert_called_once()
    table2.set_name_formatter.assert_called_once()


@pytest.mark.requirement("REQ-PLOT-252")
def test_tab_has_signals_false_when_empty(ctrl: AppController) -> None:
    assert ctrl.tab_has_signals(0) is False


@pytest.mark.requirement("REQ-PLOT-252")
def test_tab_has_signals_true_after_add(ctrl: AppController) -> None:
    ctrl.add_signal(0, 1)
    assert ctrl.tab_has_signals(0) is True


def test_tab_has_signals_checks_specific_tab_not_current(ctrl: AppController) -> None:
    ctrl.add_signal(0, 1)
    ctrl.create_tab(MagicMock(), MagicMock())
    assert ctrl.tab_has_signals(0) is True
    assert ctrl.tab_has_signals(1) is False


def test_tab_has_signals_out_of_range_is_false(ctrl: AppController) -> None:
    assert ctrl.tab_has_signals(5) is False
    assert ctrl.tab_has_signals(-1) is False


# ---------------------------------------------------------------------------
# EventBus tab field (#99)
# ---------------------------------------------------------------------------

def test_signal_added_event_carries_originating_tab(ctrl: AppController) -> None:
    workspace_a = ctrl.current_workspace
    seen = []
    ctrl.events.signal_added.connect(seen.append)
    ctrl.add_signal(0, 1)
    assert seen[0].tab is workspace_a


def test_signal_added_event_tab_follows_active_tab(ctrl: AppController, deps: dict) -> None:
    _two_distinct_signals(deps)
    workspace_b = ctrl.create_tab(MagicMock(), MagicMock())
    seen = []
    ctrl.events.signal_added.connect(seen.append)
    ctrl.add_signal(0, 2)
    assert seen[0].tab is workspace_b


def test_file_loaded_event_carries_current_tab(ctrl: AppController) -> None:
    seen = []
    ctrl.events.file_loaded.connect(seen.append)
    ctrl.load_file("test.mf4")
    assert seen[0].tab is ctrl.current_workspace


def test_selection_changed_event_carries_originating_tab(ctrl: AppController) -> None:
    workspace_a = ctrl.current_workspace
    ctrl.add_signal(0, 1)
    seen = []
    ctrl.events.selection_changed.connect(seen.append)
    ctrl.set_selected_signal(ctrl.active_signals[0])
    assert seen[0].tab is workspace_a


def test_cursor_moved_event_stays_tagged_with_originating_tab_after_switch() -> None:
    """Regression for the closure-binding trap (#99): a background tab's
    CursorController firing set_position_changed_callback must still tag
    the event with its OWN tab, not whichever tab is active when it fires."""
    loader = MagicMock()
    controller = AppController(
        loader=loader,
        signal_browser=MagicMock(),
        plot_area=MagicMock(),
        active_signals_table=MagicMock(),
        measurement_info_box=MagicMock(),
        signal_info_box=MagicMock(),
    )
    workspace_a = controller.current_workspace
    cursor_ctrl_a = MagicMock()
    controller.set_cursor_controller(cursor_ctrl_a)
    callback_a = cursor_ctrl_a.set_position_changed_callback.call_args[0][0]

    workspace_b = controller.create_tab(MagicMock(), MagicMock())
    cursor_ctrl_b = MagicMock()
    controller.set_cursor_controller(cursor_ctrl_b)
    callback_b = cursor_ctrl_b.set_position_changed_callback.call_args[0][0]

    # Tab B is now active, but tab A's own callback fires (e.g. a queued
    # signal from before the switch) — it must still tag tab A.
    seen = []
    controller.events.cursor_moved.connect(seen.append)
    callback_a([1.0, 2.0], "TWO")
    assert seen[0].tab is workspace_a

    callback_b([3.0, 4.0], "TWO")
    assert seen[1].tab is workspace_b


def _make_bare_controller() -> AppController:
    return AppController(
        loader=MagicMock(),
        signal_browser=MagicMock(),
        plot_area=MagicMock(),
        active_signals_table=MagicMock(),
        measurement_info_box=MagicMock(),
        signal_info_box=MagicMock(),
    )


def test_cursor_mode_callback_wired_to_tab_created_after_registration() -> None:
    """Regression for #171: set_cursor_mode_callback() only ever bound to
    whichever tab was current at the moment it was called (tab A) — every
    tab created afterward built its own CursorController via
    set_cursor_controller() without the mode-changed callback ever being
    re-registered, so its mode changes were silently never reported."""
    controller = _make_bare_controller()
    cursor_ctrl_a = MagicMock()
    controller.set_cursor_controller(cursor_ctrl_a)

    seen = []
    controller.set_cursor_mode_callback(seen.append)

    controller.create_tab(MagicMock(), MagicMock())  # tab B now active
    cursor_ctrl_b = MagicMock()
    controller.set_cursor_controller(cursor_ctrl_b)

    assert cursor_ctrl_b.set_mode_changed_callback.called
    mode_cb_b = cursor_ctrl_b.set_mode_changed_callback.call_args[0][0]
    mode_cb_b(CursorMode.TWO)
    assert seen == [CursorMode.TWO]


def test_cursor_mode_callback_ignores_background_tab_mode_change() -> None:
    """A tab that isn't active must not drive the toolbar/menu state even if
    its own CursorController somehow reports a mode change (#171)."""
    controller = _make_bare_controller()
    cursor_ctrl_a = MagicMock()
    controller.set_cursor_controller(cursor_ctrl_a)
    seen = []
    controller.set_cursor_mode_callback(seen.append)
    mode_cb_a = cursor_ctrl_a.set_mode_changed_callback.call_args[0][0]

    controller.create_tab(MagicMock(), MagicMock())  # tab B now active

    mode_cb_a(CursorMode.TWO)  # tab A is in the background now
    assert seen == []


def test_switch_tab_resyncs_cursor_mode_to_newly_active_tab() -> None:
    """Regression for #171: switch_tab() must push the newly active tab's
    already-current cursor mode explicitly, since set_cursor_mode_callback()'s
    cb only ever fires on a *change* — otherwise the toolbar/menu state stays
    stuck at whatever the previously active tab last reported."""
    controller = _make_bare_controller()
    cursor_ctrl_a = MagicMock()
    cursor_ctrl_a.mode = CursorMode.HIDDEN
    controller.set_cursor_controller(cursor_ctrl_a)
    seen = []
    controller.set_cursor_mode_callback(seen.append)

    workspace_b = controller.create_tab(MagicMock(), MagicMock())
    cursor_ctrl_b = MagicMock()
    cursor_ctrl_b.mode = CursorMode.TWO
    controller.set_cursor_controller(cursor_ctrl_b)
    seen.clear()

    controller.switch_tab(0)
    assert seen == [CursorMode.HIDDEN]

    controller.switch_tab(controller._workspaces.index(workspace_b))
    assert seen == [CursorMode.HIDDEN, CursorMode.TWO]


# ---------------------------------------------------------------------------
# reorder_tabs (#99 drag-to-reorder resync, REQ-PLOT-243)
# ---------------------------------------------------------------------------

def test_reorder_tabs_resyncs_workspace_order(ctrl: AppController) -> None:
    plot_a = ctrl.current_workspace.plot
    workspace_b = ctrl.create_tab(MagicMock(), MagicMock())
    plot_b = workspace_b.plot

    ctrl.reorder_tabs([plot_b, plot_a])

    assert ctrl._workspaces[0].plot is plot_b
    assert ctrl._workspaces[1].plot is plot_a


def test_reorder_tabs_keeps_active_workspace_pointed_at_same_tab(ctrl: AppController) -> None:
    workspace_a = ctrl.current_workspace
    plot_a = workspace_a.plot
    workspace_b = ctrl.create_tab(MagicMock(), MagicMock())  # tab B now active
    plot_b = workspace_b.plot

    ctrl.reorder_tabs([plot_b, plot_a])

    assert ctrl.current_workspace is workspace_b


def test_reorder_tabs_active_tab_follows_its_new_position(ctrl: AppController) -> None:
    workspace_a = ctrl.current_workspace
    plot_a = workspace_a.plot
    workspace_b = ctrl.create_tab(MagicMock(), MagicMock())
    plot_b = workspace_b.plot
    ctrl.switch_tab(0)  # tab A active again, now at index 0

    ctrl.reorder_tabs([plot_b, plot_a])  # A moves to index 1

    assert ctrl.current_workspace is workspace_a
    assert ctrl._active_tab_index == 1


# ---------------------------------------------------------------------------
# tab_index_for_plot (#148)
# ---------------------------------------------------------------------------

@pytest.mark.requirement("REQ-PLUGIN-341")
def test_tab_index_for_plot_finds_matching_workspace(ctrl: AppController) -> None:
    plot_a = ctrl.current_workspace.plot
    workspace_b = ctrl.create_tab(MagicMock(), MagicMock())
    plot_b = workspace_b.plot

    assert ctrl.tab_index_for_plot(plot_a) == 0
    assert ctrl.tab_index_for_plot(plot_b) == 1


def test_tab_index_for_plot_returns_none_for_unknown_plot_area(ctrl: AppController) -> None:
    assert ctrl.tab_index_for_plot(MagicMock()) is None


def test_tab_index_for_plot_reflects_reordering(ctrl: AppController) -> None:
    plot_a = ctrl.current_workspace.plot
    workspace_b = ctrl.create_tab(MagicMock(), MagicMock())
    plot_b = workspace_b.plot

    ctrl.reorder_tabs([plot_b, plot_a])

    assert ctrl.tab_index_for_plot(plot_b) == 0
    assert ctrl.tab_index_for_plot(plot_a) == 1


# ---------------------------------------------------------------------------
# switch_tab restores the shared drawer's per-tab selection (#99 M7, REQ-PLOT-233)
# ---------------------------------------------------------------------------

def test_switch_tab_restores_previously_selected_signal_in_drawer(
    ctrl: AppController, deps: dict
) -> None:
    ctrl.add_signal(0, 1)
    sig_a = ctrl.active_signals[0]
    ctrl.set_selected_signal(sig_a)
    deps["signal_info"].reset_mock()

    ctrl.create_tab(MagicMock(), MagicMock())
    ctrl.switch_tab(0)

    deps["signal_info"].set_metadata.assert_called_once_with(
        sig_a.metadata, display_name=sig_a.metadata.name,
    )


def test_switch_tab_clears_drawer_when_tab_has_no_selection(
    ctrl: AppController, deps: dict
) -> None:
    ctrl.add_signal(0, 1)
    ctrl.set_selected_signal(ctrl.active_signals[0])
    ctrl.create_tab(MagicMock(), MagicMock())  # tab B: nothing selected
    deps["signal_info"].reset_mock()

    ctrl.switch_tab(1)

    deps["signal_info"].clear.assert_called_once()
    deps["signal_info"].set_metadata.assert_not_called()


def test_switch_tab_does_not_change_either_tabs_selection(ctrl: AppController) -> None:
    ctrl.add_signal(0, 1)
    sig_a = ctrl.active_signals[0]
    ctrl.set_selected_signal(sig_a)
    ctrl.create_tab(MagicMock(), MagicMock())

    ctrl.switch_tab(0)
    ctrl.switch_tab(1)

    assert ctrl._workspaces[0].selected is sig_a
    assert ctrl._workspaces[1].selected is None


def test_switch_tab_out_of_range_does_not_touch_drawer(
    ctrl: AppController, deps: dict
) -> None:
    ctrl.add_signal(0, 1)
    ctrl.set_selected_signal(ctrl.active_signals[0])
    deps["signal_info"].reset_mock()

    ctrl.switch_tab(5)

    deps["signal_info"].set_metadata.assert_not_called()
    deps["signal_info"].clear.assert_not_called()


# ---------------------------------------------------------------------------
# Plugin support (#71): all_workspaces / active_tab_index / signal tokens
# ---------------------------------------------------------------------------

def test_all_workspaces_returns_every_tab_in_order(ctrl: AppController) -> None:
    ws0 = ctrl.current_workspace
    ws1 = ctrl.create_tab(MagicMock(), MagicMock())

    assert ctrl.all_workspaces() == [ws0, ws1]


def test_all_workspaces_returns_a_copy_not_the_live_list(ctrl: AppController) -> None:
    workspaces = ctrl.all_workspaces()
    workspaces.append(MagicMock())

    assert ctrl.tab_count == 1


def test_active_tab_index_matches_current_workspace(ctrl: AppController) -> None:
    assert ctrl.active_tab_index == 0
    ctrl.create_tab(MagicMock(), MagicMock())
    assert ctrl.active_tab_index == 1
    ctrl.switch_tab(0)
    assert ctrl.active_tab_index == 0


def test_token_for_signal_is_idempotent(ctrl: AppController) -> None:
    ctrl.add_signal(0, 1)
    sig = ctrl.active_signals[0]

    token_a = ctrl.token_for_signal(sig)
    token_b = ctrl.token_for_signal(sig)

    assert token_a == token_b


def test_token_for_signal_differs_across_signals(ctrl: AppController) -> None:
    ctrl.add_signal(0, 1)
    ctrl.add_signal(0, 2)
    sig_a, sig_b = ctrl.active_signals

    assert ctrl.token_for_signal(sig_a) != ctrl.token_for_signal(sig_b)


def test_find_active_signal_by_id_resolves_a_minted_token(ctrl: AppController) -> None:
    ctrl.add_signal(0, 1)
    sig = ctrl.active_signals[0]
    token = ctrl.token_for_signal(sig)

    assert ctrl.find_active_signal_by_id(token) is sig


def test_find_active_signal_by_id_unknown_token_returns_none(ctrl: AppController) -> None:
    assert ctrl.find_active_signal_by_id(999) is None


def test_token_dropped_by_remove_signal(ctrl: AppController) -> None:
    ctrl.add_signal(0, 1)
    sig = ctrl.active_signals[0]
    token = ctrl.token_for_signal(sig)

    ctrl.remove_signal(sig)

    assert ctrl.find_active_signal_by_id(token) is None


def test_token_dropped_by_remove_signals(ctrl: AppController) -> None:
    ctrl.add_signal(0, 1)
    sig = ctrl.active_signals[0]
    token = ctrl.token_for_signal(sig)

    ctrl.remove_signals([sig])

    assert ctrl.find_active_signal_by_id(token) is None


def test_token_dropped_by_remove_all(ctrl: AppController) -> None:
    ctrl.add_signal(0, 1)
    sig = ctrl.active_signals[0]
    token = ctrl.token_for_signal(sig)

    ctrl.remove_all()

    assert ctrl.find_active_signal_by_id(token) is None


def test_token_dropped_by_remove_tab(ctrl: AppController) -> None:
    ctrl.create_tab(MagicMock(), MagicMock())
    ctrl.add_signal(0, 1)
    sig = ctrl.active_signals[0]
    token = ctrl.token_for_signal(sig)

    ctrl.remove_tab(1)

    assert ctrl.find_active_signal_by_id(token) is None


def test_token_bookkeeping_is_a_noop_for_signals_never_exposed_to_a_plugin(
    ctrl: AppController,
) -> None:
    """Nothing should require a token to exist before a signal is removed."""
    ctrl.add_signal(0, 1)
    sig = ctrl.active_signals[0]

    ctrl.remove_signal(sig)  # no prior token_for_signal() call

    assert ctrl.active_signals == []


# ---------------------------------------------------------------------------
# import_label_list / export_label_list (#143)
# ---------------------------------------------------------------------------

_LAB_HEADER = b"[Measurement]\n"


def _lab(*groups: tuple[str, list[str]]) -> bytes:
    body = ""
    for name, names in groups:
        body += f"\n[{name}]\n" + "\n".join(names) + "\n"
    return _LAB_HEADER + body.encode("utf-8")


def _lab_ungrouped(names: list[str]) -> bytes:
    return _LAB_HEADER + ("\n".join(names) + "\n").encode("utf-8")


@pytest.mark.requirement("REQ-LABEL-010")
def test_import_label_list_raises_on_invalid_data(ctrl: AppController) -> None:
    with pytest.raises(LabelListParseError):
        ctrl.import_label_list(b"not a label list")


@pytest.mark.requirement("REQ-LABEL-030")
@pytest.mark.requirement("REQ-LABEL-040")
def test_import_label_list_adds_matched_signal_to_new_stripe(deps: dict) -> None:
    loader = _make_pool_loader()
    loader.find_signal_by_name.return_value = [_make_metadata("Speed", gi=0, ci=1)]
    ctrl2 = _make_ctrl_with_loaders(deps, [loader])
    ctrl2.replace_measurements(["a.mf4"])
    stripe = MagicMock(name="stripe")
    deps["plot"].create_stripe.return_value = stripe
    deps["plot"].get_signals_in_stripe.return_value = [MagicMock()]  # non-empty: keep it

    with patch.object(ctrl2, "delete_stripe") as mock_delete:
        result = ctrl2.import_label_list(_lab(("Group One", ["Speed"])))

    assert result.not_found == []
    assert result.already_active == []
    assert result.added == 1
    assert len(ctrl2.active_signals) == 1
    deps["table"].rename_stripe_segment.assert_called_once_with(stripe, "Group One")
    mock_delete.assert_not_called()


@pytest.mark.requirement("REQ-LABEL-032")
def test_import_label_list_reports_not_found(deps: dict) -> None:
    loader = _make_pool_loader()
    loader.find_signal_by_name.return_value = []
    ctrl2 = _make_ctrl_with_loaders(deps, [loader])
    ctrl2.replace_measurements(["a.mf4"])
    deps["plot"].get_signals_in_stripe.return_value = []

    with patch.object(ctrl2, "delete_stripe") as mock_delete:
        result = ctrl2.import_label_list(_lab(("Group One", ["Ghost"])))

    assert result.not_found == ["Ghost"]
    assert result.already_active == []
    assert result.added == 0
    mock_delete.assert_called_once()


@pytest.mark.requirement("REQ-LABEL-042")
def test_import_label_list_deletes_stripe_for_group_with_no_matches(deps: dict) -> None:
    loader = _make_pool_loader()
    loader.find_signal_by_name.return_value = []
    ctrl2 = _make_ctrl_with_loaders(deps, [loader])
    ctrl2.replace_measurements(["a.mf4"])
    stripe = MagicMock(name="stripe")
    deps["plot"].create_stripe.return_value = stripe
    deps["plot"].get_signals_in_stripe.return_value = []

    with patch.object(ctrl2, "delete_stripe") as mock_delete:
        ctrl2.import_label_list(_lab(("Empty Group", ["Ghost"])))

    mock_delete.assert_called_once_with(stripe)


@pytest.mark.requirement("REQ-LABEL-041")
def test_import_label_list_reports_already_active(deps: dict) -> None:
    loader = _make_pool_loader()
    loader.find_signal_by_name.return_value = [_make_metadata("Speed", gi=0, ci=1)]
    ctrl2 = _make_ctrl_with_loaders(deps, [loader])
    ctrl2.replace_measurements(["a.mf4"])
    (m1,) = ctrl2.measurements
    ctrl2.add_signal(0, 1, measurement=m1)  # already active before import
    deps["plot"].get_signals_in_stripe.return_value = []

    with patch.object(ctrl2, "delete_stripe"):
        result = ctrl2.import_label_list(_lab(("Group One", ["Speed"])))

    assert result.already_active == ["Speed"]
    assert result.not_found == []
    assert result.added == 0
    assert len(ctrl2.active_signals) == 1  # not duplicated


@pytest.mark.requirement("REQ-LABEL-031")
def test_import_label_list_adds_from_every_matching_measurement(deps: dict) -> None:
    loader_a, loader_b = _make_pool_loader(), _make_pool_loader()
    loader_a.find_signal_by_name.return_value = [_make_metadata("Speed", gi=0, ci=1)]
    loader_b.find_signal_by_name.return_value = [_make_metadata("Speed", gi=0, ci=1)]
    ctrl2 = _make_ctrl_with_loaders(deps, [loader_a, loader_b])
    ctrl2.replace_measurements(["a.mf4"])
    ctrl2.add_measurements(["b.mf4"])
    deps["plot"].get_signals_in_stripe.return_value = [MagicMock()]

    result = ctrl2.import_label_list(_lab(("Group One", ["Speed"])))

    assert len(ctrl2.active_signals) == 2
    assert result.not_found == []
    assert result.already_active == []
    assert result.added == 2  # one per matching measurement (REQ-LABEL-052)


def test_import_label_list_does_not_falsely_report_already_active_when_one_match_succeeds(
    deps: dict,
) -> None:
    """A candidate matching two measurements — already active in one, new in
    the other — must not appear in either result list (#143 architecture
    review Gap 6)."""
    loader_a, loader_b = _make_pool_loader(), _make_pool_loader()
    loader_a.find_signal_by_name.return_value = [_make_metadata("Speed", gi=0, ci=1)]
    loader_b.find_signal_by_name.return_value = [_make_metadata("Speed", gi=0, ci=1)]
    ctrl2 = _make_ctrl_with_loaders(deps, [loader_a, loader_b])
    ctrl2.replace_measurements(["a.mf4"])
    ctrl2.add_measurements(["b.mf4"])
    m1, m2 = ctrl2.measurements
    ctrl2.add_signal(0, 1, measurement=m2)  # already active under m2 only
    deps["plot"].get_signals_in_stripe.return_value = [MagicMock()]

    result = ctrl2.import_label_list(_lab(("Group One", ["Speed"])))

    assert result.not_found == []
    assert result.already_active == []
    assert len(ctrl2.active_signals) == 2  # the m1 copy was newly added


@pytest.mark.requirement("REQ-LABEL-033")
def test_import_label_list_folds_mdf_load_error_into_not_found(deps: dict) -> None:
    loader = _make_pool_loader()
    loader.find_signal_by_name.return_value = [_make_metadata("Speed", gi=0, ci=1)]
    loader.load_signal.side_effect = MdfLoadError("corrupt block")
    ctrl2 = _make_ctrl_with_loaders(deps, [loader])
    ctrl2.replace_measurements(["a.mf4"])
    deps["plot"].get_signals_in_stripe.return_value = []

    with patch.object(ctrl2, "delete_stripe"):
        result = ctrl2.import_label_list(_lab(("Group One", ["Speed"])))

    assert result.not_found == ["Speed"]
    assert result.already_active == []


@pytest.mark.requirement("REQ-LABEL-043")
def test_import_label_list_never_merges_into_existing_same_named_stripe(deps: dict) -> None:
    loader = _make_pool_loader()
    loader.find_signal_by_name.side_effect = lambda name: [
        _make_metadata(name, gi=0, ci={"A": 1, "B": 2}[name])
    ]
    ctrl2 = _make_ctrl_with_loaders(deps, [loader])
    ctrl2.replace_measurements(["a.mf4"])
    stripe1, stripe2 = MagicMock(name="s1"), MagicMock(name="s2")
    deps["plot"].create_stripe.side_effect = [stripe1, stripe2]
    deps["plot"].get_signals_in_stripe.return_value = [MagicMock()]

    ctrl2.import_label_list(_lab(("Display", ["A"]), ("Display", ["B"])))

    assert deps["plot"].create_stripe.call_count == 2
    deps["table"].rename_stripe_segment.assert_any_call(stripe1, "Display")
    deps["table"].rename_stripe_segment.assert_any_call(stripe2, "Display")


def test_import_label_list_within_import_duplicate_resolves_sequentially(deps: dict) -> None:
    """A name repeated twice in one import must see the earlier add as
    already-active — proves matching is sequential/live, not a batch
    pre-pass (#143 architecture review)."""
    loader = _make_pool_loader()
    loader.find_signal_by_name.return_value = [_make_metadata("Speed", gi=0, ci=1)]
    ctrl2 = _make_ctrl_with_loaders(deps, [loader])
    ctrl2.replace_measurements(["a.mf4"])
    deps["plot"].get_signals_in_stripe.return_value = [MagicMock()]

    result = ctrl2.import_label_list(_lab(("Group One", ["Speed", "Speed"])))

    assert len(ctrl2.active_signals) == 1
    assert result.not_found == []
    assert result.already_active == ["Speed"]


@pytest.mark.requirement("REQ-LABEL-044")
def test_import_label_list_ungrouped_names_go_to_active_stripe(deps: dict) -> None:
    """#175: names listed with no [Group] header at all must not be
    silently dropped — they route to the active stripe, not a new one."""
    loader = _make_pool_loader()
    loader.find_signal_by_name.return_value = [_make_metadata("Speed", gi=0, ci=1)]
    ctrl2 = _make_ctrl_with_loaders(deps, [loader])
    ctrl2.replace_measurements(["a.mf4"])
    active_stripe = MagicMock(name="active_stripe")
    deps["plot"].get_active_stripe.return_value = active_stripe

    with patch.object(ctrl2, "create_stripe") as mock_create, patch.object(
        ctrl2, "delete_stripe"
    ) as mock_delete:
        result = ctrl2.import_label_list(_lab_ungrouped(["Speed"]))

    assert result.added == 1
    assert result.not_found == []
    mock_create.assert_not_called()
    mock_delete.assert_not_called()
    deps["table"].rename_stripe_segment.assert_not_called()


@pytest.mark.requirement("REQ-LABEL-044")
def test_import_label_list_ungrouped_names_create_stripe_when_none_active(deps: dict) -> None:
    loader = _make_pool_loader()
    loader.find_signal_by_name.return_value = [_make_metadata("Speed", gi=0, ci=1)]
    ctrl2 = _make_ctrl_with_loaders(deps, [loader])
    ctrl2.replace_measurements(["a.mf4"])
    deps["plot"].get_active_stripe.return_value = None
    stripe = MagicMock(name="new_stripe")
    deps["plot"].create_stripe.return_value = stripe

    result = ctrl2.import_label_list(_lab_ungrouped(["Speed"]))

    assert result.added == 1
    deps["plot"].create_stripe.assert_called_once()
    deps["table"].rename_stripe_segment.assert_not_called()


@pytest.mark.requirement("REQ-LABEL-044")
def test_import_label_list_ungrouped_no_matches_does_not_delete_active_stripe(
    deps: dict,
) -> None:
    loader = _make_pool_loader()
    loader.find_signal_by_name.return_value = []
    ctrl2 = _make_ctrl_with_loaders(deps, [loader])
    ctrl2.replace_measurements(["a.mf4"])
    active_stripe = MagicMock(name="active_stripe")
    deps["plot"].get_active_stripe.return_value = active_stripe
    deps["plot"].get_signals_in_stripe.return_value = []

    with patch.object(ctrl2, "delete_stripe") as mock_delete:
        result = ctrl2.import_label_list(_lab_ungrouped(["Ghost"]))

    assert result.not_found == ["Ghost"]
    mock_delete.assert_not_called()


@pytest.mark.requirement("REQ-LABEL-060")
@pytest.mark.requirement("REQ-LABEL-061")
def test_export_label_list_groups_by_stripe(deps: dict) -> None:
    loader = _make_pool_loader()
    loader.load_signal.side_effect = lambda gi, ci: (
        _make_signal_data(), _make_metadata(name=f"Signal{gi}_{ci}", gi=gi, ci=ci)
    )
    ctrl2 = _make_ctrl_with_loaders(deps, [loader])
    ctrl2.replace_measurements(["a.mf4"])
    stripe_a, stripe_b = MagicMock(name="stripeA"), MagicMock(name="stripeB")
    stripe_a.name = "Group A"
    stripe_b.name = "Group B"
    deps["plot"].get_stripes.return_value = [stripe_a, stripe_b]
    ctrl2.add_signal(0, 1)
    ctrl2.add_signal(0, 2)
    active1, active2 = ctrl2.active_signals
    deps["plot"].get_stripe_for_signal.side_effect = (
        lambda a: stripe_a if a is active1 else stripe_b
    )

    groups = parse_label_list(ctrl2.export_label_list())

    assert groups == [
        LabelGroup(name="Group A", signal_names=["Signal0_1"]),
        LabelGroup(name="Group B", signal_names=["Signal0_2"]),
    ]


@pytest.mark.requirement("REQ-LABEL-062")
def test_export_label_list_excludes_virtual_signals(deps: dict) -> None:
    loader = _make_pool_loader()
    ctrl2 = _make_ctrl_with_loaders(deps, [loader])
    ctrl2.replace_measurements(["a.mf4"])
    (m1,) = ctrl2.measurements
    m1.owner_plugin = "some_plugin"
    stripe = MagicMock(name="stripe")
    stripe.name = "Group"
    deps["plot"].get_stripes.return_value = [stripe]
    ctrl2.add_signal(0, 1)
    deps["plot"].get_stripe_for_signal.return_value = stripe

    groups = parse_label_list(ctrl2.export_label_list())

    assert groups == []


@pytest.mark.requirement("REQ-LABEL-063")
def test_export_label_list_skips_stripe_with_nothing_exportable(deps: dict) -> None:
    loader = _make_pool_loader()
    ctrl2 = _make_ctrl_with_loaders(deps, [loader])
    ctrl2.replace_measurements(["a.mf4"])
    empty_stripe = MagicMock(name="empty")
    deps["plot"].get_stripes.return_value = [empty_stripe]
    deps["plot"].get_stripe_for_signal.return_value = None

    groups = parse_label_list(ctrl2.export_label_list())

    assert groups == []


def test_export_label_list_follows_active_list_order_not_stripe_insertion_order(
    deps: dict,
) -> None:
    """Regression for the #119-style footgun: export must reflect on-screen
    row order (workspace.active) even after a drag-reorder, not
    get_signals_in_stripe()'s dict-insertion order."""
    loader = _make_pool_loader()
    loader.load_signal.side_effect = lambda gi, ci: (
        _make_signal_data(), _make_metadata(name=f"Signal{ci}", gi=gi, ci=ci)
    )
    ctrl2 = _make_ctrl_with_loaders(deps, [loader])
    ctrl2.replace_measurements(["a.mf4"])
    stripe = MagicMock(name="stripe")
    stripe.name = "Group"
    deps["plot"].get_stripes.return_value = [stripe]
    deps["plot"].get_stripe_for_signal.return_value = stripe
    ctrl2.add_signal(0, 1)
    ctrl2.add_signal(0, 2)
    ctrl2.current_workspace.active.reverse()  # simulate a drag-reorder

    groups = parse_label_list(ctrl2.export_label_list())

    assert groups[0].signal_names == ["Signal2", "Signal1"]


@pytest.mark.requirement("REQ-LABEL-060")
def test_export_label_list_scoped_to_active_tab_only(deps: dict) -> None:
    loader = _make_pool_loader()
    ctrl2 = _make_ctrl_with_loaders(deps, [loader])
    ctrl2.replace_measurements(["a.mf4"])
    stripe1 = MagicMock(name="stripe1")
    stripe1.name = "Tab One Group"
    deps["plot"].get_stripes.return_value = [stripe1]
    ctrl2.add_signal(0, 1)
    deps["plot"].get_stripe_for_signal.return_value = stripe1

    plot2, table2 = MagicMock(), MagicMock()
    plot2.get_stripes.return_value = []
    ctrl2.create_tab(plot2, table2)  # now active, empty

    groups = parse_label_list(ctrl2.export_label_list())

    assert groups == []


# ---------------------------------------------------------------------------
# Undo/Redo proxy (#166)
# ---------------------------------------------------------------------------

@pytest.mark.requirement("REQ-PLOT-067")
def test_undo_returns_false_when_no_zoom_controller(ctrl: AppController) -> None:
    assert ctrl.current_workspace.zoom_ctrl is None
    assert ctrl.undo() is False


@pytest.mark.requirement("REQ-PLOT-067")
def test_redo_returns_false_when_no_zoom_controller(ctrl: AppController) -> None:
    assert ctrl.current_workspace.zoom_ctrl is None
    assert ctrl.redo() is False


@pytest.mark.requirement("REQ-PLOT-067")
def test_undo_returns_zoom_controllers_result(ctrl: AppController) -> None:
    zoom_ctrl = MagicMock()
    zoom_ctrl.undo.return_value = True
    ctrl.set_zoom_controller(zoom_ctrl)
    assert ctrl.undo() is True


@pytest.mark.requirement("REQ-PLOT-067")
def test_redo_returns_zoom_controllers_result(ctrl: AppController) -> None:
    zoom_ctrl = MagicMock()
    zoom_ctrl.redo.return_value = False
    ctrl.set_zoom_controller(zoom_ctrl)
    assert ctrl.redo() is False


# ---------------------------------------------------------------------------
# Signal Value Search (#110)
# ---------------------------------------------------------------------------

def _make_search_signal(timestamps: list[float], samples: list[float]) -> ActiveSignal:
    data = SignalData(timestamps=np.array(timestamps), samples=np.array(samples))
    return ActiveSignal(data=data, metadata=_make_metadata(), color=QColor(0, 0, 0))


def test_workspace_owning_signal_finds_current_tab(ctrl: AppController) -> None:
    signal = _make_search_signal([0.0, 1.0], [1.0, 1.0])
    ctrl.current_workspace.active.append(signal)
    assert ctrl._workspace_owning_signal(signal) is ctrl.current_workspace


def test_workspace_owning_signal_finds_other_tab(deps: dict) -> None:
    ctrl2 = AppController(
        loader=deps["loader"],
        signal_browser=deps["browser"],
        plot_area=deps["plot"],
        active_signals_table=deps["table"],
        measurement_info_box=deps["info_box"],
        signal_info_box=deps["signal_info"],
    )
    tab_a = ctrl2.current_workspace
    signal = _make_search_signal([0.0, 1.0], [1.0, 1.0])
    tab_a.active.append(signal)
    plot2, table2 = MagicMock(), MagicMock()
    ctrl2.create_tab(plot2, table2)  # tab B now current
    assert ctrl2.current_workspace is not tab_a

    assert ctrl2._workspace_owning_signal(signal) is tab_a


def test_workspace_owning_signal_returns_none_when_removed(ctrl: AppController) -> None:
    signal = _make_search_signal([0.0, 1.0], [1.0, 1.0])
    assert ctrl._workspace_owning_signal(signal) is None


def test_search_reset_delegates_to_search_controller(ctrl: AppController) -> None:
    ctrl._search_controller = MagicMock()
    ctrl.search_reset()
    ctrl._search_controller.reset.assert_called_once()


def test_cursor1_value_for_returns_none_without_owning_workspace(ctrl: AppController) -> None:
    signal = _make_search_signal([0.0, 1.0], [1.0, 1.0])
    assert ctrl.cursor1_value_for(signal) is None


def test_cursor1_value_for_delegates_to_owning_workspace_cursor_ctrl(ctrl: AppController) -> None:
    signal = _make_search_signal([0.0, 1.0], [1.0, 1.0])
    ctrl.current_workspace.active.append(signal)
    cursor_ctrl = MagicMock()
    cursor_ctrl.cursor1_value_for.return_value = 3.5
    ctrl.set_cursor_controller(cursor_ctrl)
    assert ctrl.cursor1_value_for(signal) == 3.5
    cursor_ctrl.cursor1_value_for.assert_called_once_with(signal)


@pytest.mark.requirement("REQ-SEARCH-040")
def test_search_execute_moves_cursor_and_pans_current_tab(ctrl: AppController) -> None:
    from mdf_viewer.model.signal_search import SearchOperator, SearchRow

    signal = _make_search_signal([0.0, 1.0, 2.0], [5.0, 5.0, 5.0])
    ctrl.current_workspace.active.append(signal)
    cursor_ctrl, zoom_ctrl = MagicMock(), MagicMock()
    ctrl.set_cursor_controller(cursor_ctrl)
    ctrl.set_zoom_controller(zoom_ctrl)

    rows = [SearchRow(signal=signal, operator=SearchOperator.EQ, value=5.0)]
    match = ctrl.search_execute(rows)

    assert match == 0.0
    cursor_ctrl.jump_cursor1_to.assert_called_once_with(0.0)
    ctrl.current_workspace.plot.pan_to_center.assert_called_once_with(0.0)
    zoom_ctrl.before_discrete_action.assert_called_once()
    zoom_ctrl.after_discrete_action.assert_called_once()


@pytest.mark.requirement("REQ-SEARCH-055")
def test_search_execute_pans_by_axis_value_in_xaxis_tab(ctrl: AppController) -> None:
    from mdf_viewer.model.signal_search import SearchOperator, SearchRow

    axis_signal = _make_search_signal([0.0, 1.0, 2.0], [10.0, 20.0, 30.0])
    signal = _make_search_signal([0.0, 1.0, 2.0], [5.0, 5.0, 5.0])
    ctrl.current_workspace.active.append(signal)
    ctrl.current_workspace.view_type = "xaxis"
    ctrl.current_workspace.axis_signal = axis_signal
    cursor_ctrl, zoom_ctrl = MagicMock(), MagicMock()
    ctrl.set_cursor_controller(cursor_ctrl)
    ctrl.set_zoom_controller(zoom_ctrl)

    rows = [SearchRow(signal=signal, operator=SearchOperator.EQ, value=5.0)]
    match = ctrl.search_execute(rows)

    assert match == 0.0
    cursor_ctrl.jump_cursor1_to.assert_called_once_with(0.0)  # cursor still stores raw time
    # pan_to_center() gets the axis signal's own value at that time (10.0), not the raw time (0.0)
    ctrl.current_workspace.plot.pan_to_center.assert_called_once_with(10.0)


def test_search_execute_returns_none_when_no_match(ctrl: AppController) -> None:
    from mdf_viewer.model.signal_search import SearchOperator, SearchRow

    signal = _make_search_signal([0.0, 1.0, 2.0], [1.0, 1.0, 1.0])
    ctrl.current_workspace.active.append(signal)
    ctrl.set_cursor_controller(MagicMock())

    rows = [SearchRow(signal=signal, operator=SearchOperator.EQ, value=99.0)]
    assert ctrl.search_execute(rows) is None


@pytest.mark.requirement("REQ-SEARCH-041")
def test_search_execute_finds_next_on_repeated_call(ctrl: AppController) -> None:
    from mdf_viewer.model.signal_search import SearchOperator, SearchRow

    signal = _make_search_signal([0.0, 1.0, 2.0], [5.0, 5.0, 5.0])
    ctrl.current_workspace.active.append(signal)
    ctrl.set_cursor_controller(MagicMock())
    ctrl.set_zoom_controller(MagicMock())

    rows = [SearchRow(signal=signal, operator=SearchOperator.EQ, value=5.0)]
    assert ctrl.search_execute(rows) == 0.0
    assert ctrl.search_execute(rows) == 1.0
    assert ctrl.search_execute(rows) == 2.0
    assert ctrl.search_execute(rows) is None


def test_search_execute_targets_tab_owning_signals_not_current_tab(deps: dict) -> None:
    """Regression for the cross-tab bug caught in architecture review (#110):
    search must resolve the tab owning the searched signals, never
    current_workspace, since the non-modal dialog can outlive a tab switch.
    """
    ctrl2 = AppController(
        loader=deps["loader"],
        signal_browser=deps["browser"],
        plot_area=deps["plot"],
        active_signals_table=deps["table"],
        measurement_info_box=deps["info_box"],
        signal_info_box=deps["signal_info"],
    )
    tab_a = ctrl2.current_workspace
    cursor_ctrl_a, zoom_ctrl_a = MagicMock(), MagicMock()
    ctrl2.set_cursor_controller(cursor_ctrl_a)
    ctrl2.set_zoom_controller(zoom_ctrl_a)

    signal = _make_search_signal([0.0, 1.0, 2.0], [5.0, 5.0, 5.0])
    tab_a.active.append(signal)

    plot_b, table_b = MagicMock(), MagicMock()
    ctrl2.create_tab(plot_b, table_b)  # tab B now current
    cursor_ctrl_b, zoom_ctrl_b = MagicMock(), MagicMock()
    ctrl2.set_cursor_controller(cursor_ctrl_b)
    ctrl2.set_zoom_controller(zoom_ctrl_b)
    assert ctrl2.current_workspace is not tab_a

    from mdf_viewer.model.signal_search import SearchOperator, SearchRow

    rows = [SearchRow(signal=signal, operator=SearchOperator.EQ, value=5.0)]
    match = ctrl2.search_execute(rows)

    assert match == 0.0
    cursor_ctrl_a.jump_cursor1_to.assert_called_once_with(0.0)
    deps["plot"].pan_to_center.assert_called_once_with(0.0)
    cursor_ctrl_b.jump_cursor1_to.assert_not_called()
    plot_b.pan_to_center.assert_not_called()


def test_search_execute_noops_when_signal_removed_from_workspace(ctrl: AppController) -> None:
    from mdf_viewer.model.signal_search import SearchOperator, SearchRow

    signal = _make_search_signal([0.0, 1.0, 2.0], [5.0, 5.0, 5.0])
    # Never added to any workspace's active list — simulates a signal
    # removed after the dialog captured its rows.
    ctrl.set_cursor_controller(MagicMock())

    rows = [SearchRow(signal=signal, operator=SearchOperator.EQ, value=5.0)]
    assert ctrl.search_execute(rows) is None


# ---------------------------------------------------------------------------
# Pool mutation during discard (#189)
# ---------------------------------------------------------------------------

@pytest.mark.requirement("REQ-PLUGIN-594")
def test_restore_measurements_closes_previous_pool_including_virtual(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), _make_pool_loader()])
    ctrl2.replace_measurements(["old.mf4"])
    ctrl2.add_virtual_measurement(_make_virtual_loader("p"), label="Virtual", owner_plugin="p")
    seen = []
    ctrl2.events.measurement_closed.connect(seen.append)

    ctrl2.restore_measurements(
        [_make_measurement_config("new.mf4", "Restored")], primary_index=0, synchronized=False,
    )

    assert [(e.label, e.is_virtual) for e in seen] == [("M1", False), ("Virtual", True)]
    assert [m.label for m in ctrl2.measurements] == ["Restored"]


@pytest.mark.requirement("REQ-PLUGIN-561")
@pytest.mark.parametrize("action", ["load_file", "replace_measurements", "restore_measurements"])
def test_bulk_discard_removes_each_measurement_before_the_next_close(deps: dict, action: str) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader() for _ in range(3)])
    ctrl2.replace_measurements(["a.mf4", "b.mf4"])
    pools_seen: list[list[str]] = []
    ctrl2.events.measurement_closed.connect(
        lambda _e: pools_seen.append([m.label for m in ctrl2.measurements])
    )

    if action == "load_file":
        ctrl2.load_file("c.mf4")
    elif action == "replace_measurements":
        ctrl2.replace_measurements(["c.mf4"])
    else:
        ctrl2.restore_measurements(
            [_make_measurement_config("c.mf4", "C")], primary_index=0, synchronized=False,
        )

    # Each close is announced while that measurement is still in the pool,
    # but an already-closed one is never still there for the next handler.
    assert pools_seen == [["M1", "M2"], ["M2"]]


def test_failed_load_file_leaves_empty_pool_and_no_primary(ctrl: AppController, deps: dict) -> None:
    ctrl.load_file("a.mf4")
    assert ctrl.primary_measurement is not None
    deps["loader"].open.side_effect = MdfLoadError("bad file")

    with pytest.raises(MdfLoadError):
        ctrl.load_file("broken.mf4")

    assert ctrl.measurements == []
    assert ctrl.primary_measurement is None


@pytest.mark.requirement("REQ-PLOT-321")
def test_close_measurement_ignores_measurement_not_in_pool(ctrl: AppController) -> None:
    measurement = ctrl.add_virtual_measurement(_make_virtual_loader("p"), label="V", owner_plugin="p")
    ctrl.close_measurement(measurement)
    seen = []
    ctrl.events.measurement_closed.connect(seen.append)

    ctrl.close_measurement(measurement)

    assert seen == []


# ---------------------------------------------------------------------------
# Measurement tokens (#189)
# ---------------------------------------------------------------------------

@pytest.mark.requirement("REQ-PLUGIN-561")
def test_close_measurement_kills_its_token(ctrl: AppController) -> None:
    measurement = ctrl.add_virtual_measurement(_make_virtual_loader("p"), label="V", owner_plugin="p")
    token = ctrl.token_for_measurement(measurement)
    assert ctrl.find_measurement_by_token(token) is measurement

    ctrl.close_measurement(measurement)

    assert ctrl.find_measurement_by_token(token) is None


@pytest.mark.requirement("REQ-PLUGIN-560")
def test_token_for_measurement_is_reused_while_measurement_lives(ctrl: AppController) -> None:
    measurement = ctrl.add_virtual_measurement(_make_virtual_loader("p"), label="V", owner_plugin="p")
    assert ctrl.token_for_measurement(measurement) == ctrl.token_for_measurement(measurement)


@pytest.mark.requirement("REQ-PLUGIN-562")
def test_replace_single_measurement_gives_a_new_token(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), _make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    measurement = ctrl2.measurements[0]
    old_token = ctrl2.token_for_measurement(measurement)
    tokens_seen_in_close_handler = []
    ctrl2.events.measurement_closed.connect(
        lambda _e: tokens_seen_in_close_handler.append(ctrl2.find_measurement_by_token(old_token))
    )

    ctrl2.replace_single_measurement(measurement, "b.mf4")

    assert tokens_seen_in_close_handler == [measurement]  # still valid inside the emit
    assert ctrl2.find_measurement_by_token(old_token) is None
    new_token = ctrl2.token_for_measurement(measurement)
    assert new_token != old_token
    assert ctrl2.find_measurement_by_token(new_token) is measurement


@pytest.mark.requirement("REQ-PLUGIN-592")
def test_replace_single_measurement_emits_measurement_closed(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), _make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    seen = []
    ctrl2.events.measurement_closed.connect(seen.append)

    ctrl2.replace_single_measurement(ctrl2.measurements[0], "b.mf4")

    assert [e.label for e in seen] == ["M1"]


@pytest.mark.requirement("REQ-PLUGIN-561")
def test_measurement_tokens_are_never_reused(ctrl: AppController) -> None:
    first = ctrl.add_virtual_measurement(_make_virtual_loader("p"), label="A", owner_plugin="p")
    first_token = ctrl.token_for_measurement(first)
    ctrl.close_measurement(first)
    second = ctrl.add_virtual_measurement(_make_virtual_loader("p"), label="B", owner_plugin="p")

    assert ctrl.token_for_measurement(second) != first_token


def test_token_for_measurement_rejects_a_measurement_outside_the_pool(ctrl: AppController) -> None:
    measurement = ctrl.add_virtual_measurement(_make_virtual_loader("p"), label="V", owner_plugin="p")
    ctrl.close_measurement(measurement)

    with pytest.raises(AssertionError):
        ctrl.token_for_measurement(measurement)


# ---------------------------------------------------------------------------
# measurement_added (#189)
# ---------------------------------------------------------------------------

def _record_added(ctrl2: AppController) -> list:
    """Each measurement_added as (label, pool labels at emit, is_primary)."""
    seen = []
    ctrl2.events.measurement_added.connect(
        lambda e: seen.append((
            e.measurement.label,
            [m.label for m in ctrl2.measurements],
            e.measurement is ctrl2.primary_measurement,
        ))
    )
    return seen


@pytest.mark.requirement("REQ-PLUGIN-590")
def test_load_file_emits_measurement_added_before_file_loaded(ctrl: AppController) -> None:
    order = []
    ctrl.events.measurement_added.connect(lambda e: order.append(("added", e.measurement.label)))
    ctrl.events.file_loaded.connect(lambda e: order.append(("file_loaded", e.path)))

    ctrl.load_file("a.mf4")

    assert order == [("added", "M1"), ("file_loaded", "a.mf4")]


@pytest.mark.requirement("REQ-PLUGIN-593")
def test_replace_measurements_emits_added_after_whole_batch_in_pool_order(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), _make_pool_loader()])
    seen = _record_added(ctrl2)

    ctrl2.replace_measurements(["a.mf4", "b.mf4"])

    assert seen == [("M1", ["M1", "M2"], True), ("M2", ["M1", "M2"], False)]


@pytest.mark.requirement("REQ-PLUGIN-593")
def test_add_measurements_emits_only_for_files_that_loaded(deps: dict) -> None:
    bad = MagicMock()
    bad.open.side_effect = MdfLoadError("missing")
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), bad, _make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    seen = _record_added(ctrl2)

    ctrl2.add_measurements(["missing.mf4", "c.mf4"])

    assert seen == [("M2", ["M1", "M2"], False)]


@pytest.mark.requirement("REQ-PLUGIN-590")
def test_add_virtual_measurement_emits_measurement_added(ctrl: AppController) -> None:
    seen = _record_added(ctrl)

    ctrl.add_virtual_measurement(_make_virtual_loader("p"), label="Calc", owner_plugin="p")

    assert seen == [("Calc", ["Calc"], True)]


@pytest.mark.requirement("REQ-PLUGIN-602")
def test_restore_measurements_emits_added_with_saved_offset(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), _make_pool_loader()])
    offsets = []
    ctrl2.events.measurement_added.connect(lambda e: offsets.append(e.measurement.offset_s))
    seen = _record_added(ctrl2)

    ctrl2.restore_measurements(
        [_make_measurement_config("a.mf4", "Engine", 0.0), _make_measurement_config("b.mf4", "Chassis", 2.5)],
        primary_index=1, synchronized=False,
    )

    assert seen == [
        ("Engine", ["Engine", "Chassis"], False),
        ("Chassis", ["Engine", "Chassis"], True),
    ]
    assert offsets == [0.0, 2.5]


@pytest.mark.requirement("REQ-PLUGIN-592")
def test_replace_single_measurement_emits_closed_then_added_then_file_loaded(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), _make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    measurement = ctrl2.measurements[0]
    measurement.offset_s = 1.5
    order = []
    ctrl2.events.measurement_closed.connect(lambda e: order.append("closed"))
    ctrl2.events.measurement_added.connect(lambda e: order.append(("added", e.measurement.offset_s)))
    ctrl2.events.file_loaded.connect(lambda e: order.append("file_loaded"))

    ctrl2.replace_single_measurement(measurement, "b.mf4")

    # The offset carries over through Replace… (REQ-PLUGIN-602).
    assert order == ["closed", ("added", 1.5), "file_loaded"]


@pytest.mark.requirement("REQ-PLUGIN-591")
def test_measurement_closed_carries_the_measurement(ctrl: AppController) -> None:
    measurement = ctrl.add_virtual_measurement(_make_virtual_loader("p"), label="V", owner_plugin="p")
    seen = []
    ctrl.events.measurement_closed.connect(seen.append)

    ctrl.close_measurement(measurement)

    assert seen[0].measurement is measurement


def test_failed_replace_single_measurement_emits_nothing(deps: dict) -> None:
    bad = MagicMock()
    bad.open.side_effect = MdfLoadError("missing")
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader(), bad])
    ctrl2.replace_measurements(["a.mf4"])
    events = []
    ctrl2.events.measurement_closed.connect(events.append)
    ctrl2.events.measurement_added.connect(events.append)

    ctrl2.replace_single_measurement(ctrl2.measurements[0], "missing.mf4")

    assert events == []


# ---------------------------------------------------------------------------
# measurement_offset_changed (#189)
# ---------------------------------------------------------------------------

@pytest.fixture()
def offset_ctrl(deps: dict) -> AppController:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    return ctrl2


def _record_offsets(ctrl2: AppController) -> list:
    seen = []
    ctrl2.events.measurement_offset_changed.connect(lambda e: seen.append(e.measurement.offset_s))
    return seen


@pytest.mark.requirement("REQ-PLUGIN-600")
def test_offset_settled_announces_a_changed_offset_once(offset_ctrl: AppController) -> None:
    seen = _record_offsets(offset_ctrl)
    measurement = offset_ctrl.measurements[0]

    offset_ctrl.on_measurement_offset_drag_started(measurement)
    measurement.offset_s = 2.0
    offset_ctrl.on_measurement_offset_settled(measurement)
    offset_ctrl.on_measurement_offset_settled(measurement)  # nothing changed since

    assert seen == [2.0]


@pytest.mark.requirement("REQ-PLUGIN-601")
def test_click_without_movement_announces_nothing(offset_ctrl: AppController) -> None:
    seen = _record_offsets(offset_ctrl)
    measurement = offset_ctrl.measurements[0]

    offset_ctrl.on_measurement_offset_drag_started(measurement)
    offset_ctrl.on_measurement_offset_settled(measurement)

    assert seen == []


@pytest.mark.requirement("REQ-PLUGIN-600")
def test_drag_with_lost_finish_is_announced_at_next_drag_start(offset_ctrl: AppController) -> None:
    seen = _record_offsets(offset_ctrl)
    measurement = offset_ctrl.measurements[0]

    offset_ctrl.on_measurement_offset_drag_started(measurement)
    measurement.offset_s = 3.0  # ...the finish event never arrives
    offset_ctrl.on_measurement_offset_drag_started(measurement)

    assert seen == [3.0]


def test_offset_settled_on_closed_measurement_is_ignored(offset_ctrl: AppController) -> None:
    seen = _record_offsets(offset_ctrl)
    measurement = offset_ctrl.measurements[0]
    offset_ctrl.close_measurement(measurement)
    measurement.offset_s = 5.0

    offset_ctrl.on_measurement_offset_settled(measurement)

    assert seen == []


@pytest.mark.requirement("REQ-PLUGIN-602")
def test_restored_offset_is_not_re_announced(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader()])
    ctrl2.restore_measurements(
        [_make_measurement_config("a.mf4", "Engine", 2.5)], primary_index=0, synchronized=False,
    )
    seen = _record_offsets(ctrl2)

    ctrl2.on_measurement_offset_settled(ctrl2.measurements[0])

    assert seen == []  # the starting offset already arrived with measurement_added


# ---------------------------------------------------------------------------
# Resolving saved virtual references (#190 M3)
# ---------------------------------------------------------------------------

def _vref(name: str, plugin: str = "p", label: str = "Virtual"):
    from mdf_viewer.model.viewer_config import SignalRef, VirtualRef
    return SignalRef(name=name, measurement_index=-1, virtual=VirtualRef(plugin, label))


@pytest.mark.requirement("REQ-PLUGIN-631")
def test_find_virtual_measurement_matches_plugin_and_registered_label(ctrl: AppController) -> None:
    ctrl.add_virtual_measurement(_make_virtual_loader(), label="Virtual", owner_plugin="other")
    mine = ctrl.add_virtual_measurement(_make_virtual_loader(), label="Virtual", owner_plugin="p")
    assert mine.label == "Virtual (2)"
    ctrl.rename_measurement(mine, "Renamed")
    assert ctrl.find_virtual_measurement("p", "Virtual") is mine
    assert ctrl.find_virtual_measurement("p", "Renamed") is None
    assert ctrl.find_virtual_measurement("nobody", "Virtual") is None


@pytest.mark.requirement("REQ-PLUGIN-632")
def test_find_virtual_measurement_duplicate_uses_first_and_logs(
    ctrl: AppController, caplog
) -> None:
    first = ctrl.add_virtual_measurement(_make_virtual_loader(), label="Virtual", owner_plugin="p")
    ctrl.add_virtual_measurement(_make_virtual_loader(), label="Virtual", owner_plugin="p")
    with caplog.at_level("WARNING", logger="mdf_viewer.controller"):
        assert ctrl.find_virtual_measurement("p", "Virtual") is first
    assert "using the first" in caplog.text


@pytest.mark.requirement("REQ-PLUGIN-633")
def test_resolve_saved_measurement_real_virtual_and_missing(ctrl: AppController) -> None:
    from mdf_viewer.model.viewer_config import SignalRef

    real = MagicMock()
    virtual = ctrl.add_virtual_measurement(_make_virtual_loader(), label="Virtual", owner_plugin="p")
    assert ctrl.resolve_saved_measurement(SignalRef("a", 0), [real]) is real
    assert ctrl.resolve_saved_measurement(SignalRef("a", 1), [real]) is None
    assert ctrl.resolve_saved_measurement(SignalRef("a", -1), [real]) is None
    assert ctrl.resolve_saved_measurement(_vref("a"), [real]) is virtual
    assert ctrl.resolve_saved_measurement(_vref("a", plugin="gone"), [real]) is None


@pytest.mark.requirement("REQ-PLUGIN-643")
def test_close_all_virtual_measurements_closes_only_virtual_and_announces(deps: dict) -> None:
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4"])
    (real,) = ctrl2.measurements
    ctrl2.add_virtual_measurement(_make_virtual_loader(), label="A", owner_plugin="p")
    ctrl2.add_virtual_measurement(_make_virtual_loader(), label="B", owner_plugin="q")
    closed = []
    ctrl2.events.measurement_closed.connect(lambda e: closed.append(e.label))

    ctrl2.close_all_virtual_measurements()

    assert ctrl2.measurements == [real]
    assert closed == ["A", "B"]


@pytest.mark.requirement("REQ-PLUGIN-631")
def test_restore_config_resolves_virtual_groups_y_range_and_selection(
    ctrl: AppController, deps: dict
) -> None:
    virtual_loader = _make_virtual_loader()
    _attach_virtual_signal(virtual_loader, name="derived")
    virtual = ctrl.add_virtual_measurement(virtual_loader, label="Virtual", owner_plugin="p")
    snap = _make_snapshot("derived", measurement=virtual)
    config = _make_viewer_config(
        merged_groups=((_vref("derived"),),),
        y_ranges=((_vref("derived"), (1.0, 2.0)),),
        selected_signal=_vref("derived"),
    )

    ctrl.restore_config(config, {0: [(snap, 0, 0, virtual)]}, measurements=[])

    (active,) = ctrl.active_signals
    assert active.measurement is virtual
    assert ctrl.selected_signal is active
    merged_arg = deps["plot"].restore_axis_grouping.call_args.args[0]
    assert merged_arg == [[("derived", virtual)]]
    zoom = deps["plot"].set_zoom_state.call_args.args[0]
    assert zoom.y_ranges == {active: (1.0, 2.0)}


# ---------------------------------------------------------------------------
# Re-applying virtual measurement offsets and labels (#190 M5)
# ---------------------------------------------------------------------------

def _vm_cfg(registered="Virtual", label="Virtual", offset=0.0, plugin="p"):
    from mdf_viewer.model.viewer_config import VirtualMeasurementConfig
    return VirtualMeasurementConfig(plugin=plugin, registered_label=registered, label=label, offset_s=offset)


@pytest.mark.requirement("REQ-PLUGIN-640")
def test_apply_virtual_settings_sets_offset_and_announces_once(ctrl: AppController) -> None:
    m = ctrl.add_virtual_measurement(_make_virtual_loader(), label="Virtual", owner_plugin="p")
    events = []
    ctrl.events.measurement_offset_changed.connect(lambda e: events.append(e.measurement.offset_s))

    ctrl.apply_virtual_measurement_settings((_vm_cfg(offset=2.5),))
    ctrl.apply_virtual_measurement_settings((_vm_cfg(offset=2.5),))

    assert m.offset_s == 2.5
    assert events == [2.5]


@pytest.mark.requirement("REQ-PLUGIN-640")
def test_apply_virtual_settings_reapplies_free_shown_label_only(ctrl: AppController) -> None:
    m = ctrl.add_virtual_measurement(_make_virtual_loader(), label="Virtual", owner_plugin="p")
    other = ctrl.add_virtual_measurement(_make_virtual_loader(), label="Taken", owner_plugin="q")

    ctrl.apply_virtual_measurement_settings((_vm_cfg(label="Taken"),))
    assert m.label == "Virtual" and other.label == "Taken"

    ctrl.apply_virtual_measurement_settings((_vm_cfg(label="Mine"),))
    assert m.label == "Mine"


@pytest.mark.requirement("REQ-PLUGIN-641")
def test_apply_virtual_settings_ignores_unmatched_entry(ctrl: AppController) -> None:
    m = ctrl.add_virtual_measurement(_make_virtual_loader(), label="Virtual", owner_plugin="p")
    ctrl.apply_virtual_measurement_settings((
        _vm_cfg(plugin="gone", offset=9.0), _vm_cfg(registered="Other", offset=9.0),
    ))
    assert m.offset_s == 0.0


@pytest.mark.requirement("REQ-PLUGIN-640")
def test_apply_virtual_settings_matches_registered_label_after_disambiguation(ctrl: AppController) -> None:
    ctrl.add_virtual_measurement(_make_virtual_loader(), label="Virtual", owner_plugin="q")
    m = ctrl.add_virtual_measurement(_make_virtual_loader(), label="Virtual", owner_plugin="p")
    assert m.label == "Virtual (2)"
    ctrl.apply_virtual_measurement_settings((_vm_cfg(label="Virtual (2)", offset=1.0),))
    assert m.offset_s == 1.0


# ---------------------------------------------------------------------------
# Prepared loaders: OpenRequest, notices, closing, restore (#199 M5)
# ---------------------------------------------------------------------------

def _prepared_loader(damage: str | None = None) -> MagicMock:
    loader = _make_pool_loader()
    loader.damage = damage
    return loader


def test_open_request_uses_the_prepared_loader_without_opening(deps: dict) -> None:
    from mdf_viewer.controller.app_controller import OpenRequest

    factory_loader = _make_pool_loader()
    prepared = _prepared_loader()
    ctrl2 = _make_ctrl_with_loaders(deps, [factory_loader])
    result = ctrl2.replace_measurements([OpenRequest("drive.blf", loader=prepared), "run.mf4"])
    assert [m.loader for m in result.succeeded] == [prepared, factory_loader]
    prepared.open.assert_not_called()
    factory_loader.open.assert_called_once_with("run.mf4")


def test_open_request_error_is_reported_like_a_failed_open(deps: dict) -> None:
    from mdf_viewer.controller.app_controller import OpenRequest

    err = MdfLoadError("bad header")
    ctrl2 = _make_ctrl_with_loaders(deps, [_make_pool_loader()])
    result = ctrl2.add_measurements([OpenRequest("x.blf", error=err), "ok.mf4"])
    assert result.failed == [("x.blf", err)]
    assert len(result.succeeded) == 1


@pytest.mark.requirement("REQ-BUS-112")
def test_damaged_recording_adds_a_notice(deps: dict) -> None:
    from mdf_viewer.controller.app_controller import OpenRequest

    ctrl2 = _make_ctrl_with_loaders(deps, [])
    damaged = _prepared_loader("The file is damaged: bad block at byte 99. 12 frames were read before it.")
    result = ctrl2.add_measurements([OpenRequest("/rec/drive.blf", loader=damaged)])
    assert result.notices == [
        "drive.blf: The file is damaged: bad block at byte 99. 12 frames were read before it."
    ]


def test_discarded_measurements_close_their_loaders(deps: dict) -> None:
    a, b = _make_pool_loader(), _make_pool_loader()
    ctrl2 = _make_ctrl_with_loaders(deps, [a, b, _make_pool_loader()])
    ctrl2.replace_measurements(["a.mf4", "b.mf4"])
    ctrl2.close_measurement(ctrl2.measurements[0])
    a.close.assert_called_once()
    b.close.assert_not_called()
    ctrl2.replace_measurements(["c.mf4"])
    b.close.assert_called_once()


@pytest.mark.requirement("REQ-FILE-109")
def test_replace_single_accepts_a_prepared_loader_and_closes_the_old_one(deps: dict) -> None:
    from mdf_viewer.controller.app_controller import OpenRequest

    old = _make_pool_loader()
    ctrl2 = _make_ctrl_with_loaders(deps, [old])
    ctrl2.replace_measurements(["run.mf4"])
    measurement = ctrl2.measurements[0]
    new = _prepared_loader()
    result = ctrl2.replace_single_measurement(measurement, OpenRequest("drive.blf", loader=new))
    assert result.succeeded == [measurement]
    assert measurement.loader is new
    old.close.assert_called_once()


def test_replace_single_failure_leaves_measurement_untouched(deps: dict) -> None:
    from mdf_viewer.controller.app_controller import OpenRequest

    old = _make_pool_loader()
    ctrl2 = _make_ctrl_with_loaders(deps, [old])
    ctrl2.replace_measurements(["run.mf4"])
    measurement = ctrl2.measurements[0]
    result = ctrl2.replace_single_measurement(
        measurement, OpenRequest("drive.blf", error=MdfLoadError("nope")))
    assert result.failed and measurement.loader is old
    old.close.assert_not_called()


@pytest.mark.requirement("REQ-FILE-062")
def test_restore_uses_prepared_loaders_and_never_retries_a_failed_one(deps: dict) -> None:
    by_path = _make_pool_loader()
    ctrl2 = _make_ctrl_with_loaders(deps, [by_path])
    prepared = _prepared_loader()
    configs = [
        _make_measurement_config("drive.blf", "Bus"),
        _make_measurement_config("run.mf4", "Run"),
        _make_measurement_config("broken.blf", "Broken"),
    ]
    results = ctrl2.restore_measurements(
        configs, primary_index=0, synchronized=False, prepared={0: prepared, 2: None})
    assert results[0].loader is prepared
    assert results[1].loader is by_path
    assert results[2] is None
    by_path.open.assert_called_once_with("run.mf4")  # broken.blf never opened as MDF


@pytest.mark.requirement("REQ-FILE-062")
def test_capture_config_saves_a_bus_recordings_databases(deps: dict, tmp_path) -> None:
    from mdf_viewer.controller.app_controller import OpenRequest
    from mdf_viewer.model.blf_loader import BlfLoader
    from mdf_viewer.model.blf_reader import read_blf
    from tests.model.blf_writer import can_message, write_blf
    from tests.model.dbc_text import message, write_dbc

    dbc = write_dbc(tmp_path / "body.dbc", message(
        "Body", 0x123, ['SG_ Door : 0|8@1+ (1,0) [0|0] "" ECU'], extended=False))
    blf = write_blf(tmp_path / "drive.blf", [can_message(0.1, 2, 0x123, b"\x01", extended=False)])
    loader = BlfLoader.build(read_blf(blf), [(dbc, 2)])
    ctrl2 = _make_ctrl_with_loaders(deps, [])
    ctrl2.replace_measurements([OpenRequest(str(blf), loader=loader)])
    deps["plot"].get_zoom_state.return_value = _make_zoom_state()
    deps["plot"].get_axis_grouping.return_value = ([], [])
    config = ctrl2.capture_config(tmp_path / "ws.mvc")
    (mc,) = config.measurements
    assert mc.path == str(blf)
    assert [(d.path, d.channel) for d in mc.databases] == [(str(dbc), 2)]
