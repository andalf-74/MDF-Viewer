"""Invalid (NaN) samples stay visible when a curve is zoomed out (#199 M4, REQ-PLOT-350)."""

from __future__ import annotations

import numpy as np
import pyqtgraph as pg
import pytest
from PyQt6.QtGui import QColor
from pytestqt.qtbot import QtBot

from mdf_viewer.model.signal_data import SignalData
from mdf_viewer.model.signal_metadata import SignalMetadata
from mdf_viewer.view.plot_stripe import PlotStripe
from mdf_viewer.view_model.active_signal import ActiveSignal


def _samples(n: int = 100_000, nan_share: float = 0.01) -> np.ndarray:
    y = np.sin(np.linspace(0, 200, n))
    y[np.random.default_rng(0).choice(n, int(n * nan_share), replace=False)] = np.nan
    return y


def _active(samples: np.ndarray, *, step: bool = False) -> ActiveSignal:
    t = np.linspace(0.0, 100.0, len(samples))
    meta = SignalMetadata(name="s", group_index=0, channel_index=0)
    active = ActiveSignal(data=SignalData(timestamps=t, samples=samples), metadata=meta,
                          color=QColor(255, 85, 85))
    active.step_mode = step
    return active


@pytest.fixture()
def plot(qtbot: QtBot) -> PlotStripe:
    w = PlotStripe()
    qtbot.addWidget(w)
    return w


def test_pyqtgraph_peak_downsampling_blanks_bins_with_nan():
    """Why the workaround exists: peak takes max/min per bin, and one NaN
    turns the whole bin into NaN. If pyqtgraph ever fixes this, this test
    fails and the workaround in PlotStripe._set_curve_data can be revisited."""
    curve = pg.PlotDataItem()
    curve.setDownsampling(ds=1000, auto=False, method="peak")
    curve.setData(np.linspace(0, 100, 100_000), _samples())
    assert np.isfinite(curve._getDisplayDataset().y).mean() < 0.01


@pytest.mark.requirement("REQ-PLOT-350")
@pytest.mark.parametrize("step", [False, True])
def test_curve_with_invalid_samples_is_not_peak_downsampled(plot: PlotStripe, step: bool):
    active = _active(_samples(), step=step)
    plot.add_signal(active)
    assert active.curve.opts["autoDownsample"] is False
    assert active.curve.opts["downsample"] == 1
    assert active.curve.opts["clipToView"] is True
    shown = active.curve._getDisplayDataset().y
    assert np.isfinite(shown).mean() > 0.98


@pytest.mark.requirement("REQ-PLOT-350")
def test_curve_without_invalid_samples_keeps_peak_downsampling(plot: PlotStripe):
    active = _active(np.sin(np.linspace(0, 200, 100_000)))
    plot.add_signal(active)
    assert active.curve.opts["autoDownsample"] is True
    assert active.curve.opts["downsampleMethod"] == "peak"


@pytest.mark.requirement("REQ-PLOT-350")
def test_downsampling_follows_the_data_when_it_changes(plot: PlotStripe):
    active = _active(np.sin(np.linspace(0, 200, 1000)))
    plot.add_signal(active)
    assert active.curve.opts["autoDownsample"] is True
    plot.set_step_mode(active, True)
    assert active.curve.opts["autoDownsample"] is True

    nan_active = _active(_samples(1000))
    plot.add_signal(nan_active)
    plot.set_step_mode(nan_active, True)
    assert nan_active.curve.opts["autoDownsample"] is False
    plot.refresh_signal_data(nan_active)
    assert nan_active.curve.opts["autoDownsample"] is False


@pytest.mark.requirement("REQ-PLOT-350")
def test_invalid_samples_break_the_line(plot: PlotStripe, qtbot: QtBot):
    """pyqtgraph's default connect='auto' switches to 'finite' for data with
    NaN, so no segment is drawn into or out of an invalid sample. (pyqtgraph
    only builds the curve for a visible item, hence the show.)"""
    plot.show()
    qtbot.waitExposed(plot)
    y = np.array([0.0, 1.0, np.nan, 3.0, 4.0])
    active = _active(y)
    plot.add_signal(active)
    plot.zoom_to_fit()  # clipToView otherwise clips to the view's initial range
    qtbot.wait(50)
    assert active.curve.opts["connect"] == "auto"
    path = active.curve.curve.getPath()
    # Two finite runs of two points each: two separate subpaths.
    moves = sum(1 for i in range(path.elementCount()) if path.elementAt(i).isMoveTo())
    assert moves == 2


# -- Y ranges use valid samples only (REQ-PLOT-352) ------------------------------


def _values(values: list[float], *, enum: dict | None = None) -> ActiveSignal:
    t = np.arange(len(values), dtype=float)
    meta = SignalMetadata(name="v", group_index=0, channel_index=0, enum_map=enum or {})
    return ActiveSignal(data=SignalData(timestamps=t, samples=np.array(values)), metadata=meta,
                        color=QColor(255, 85, 85))


@pytest.mark.requirement("REQ-PLOT-352")
def test_autorange_ignores_invalid_samples(plot: PlotStripe):
    active = _values([np.nan, 1.0, 5.0, np.nan, 3.0])
    plot.add_signal(active)
    plot.zoom_to_fit()
    y_lo, y_hi = active.view_box.viewRange()[1]
    assert np.isfinite([y_lo, y_hi]).all()
    assert y_lo == pytest.approx(1.0 - 0.05 * 4, abs=0.05)
    assert y_hi == pytest.approx(5.0 + 0.05 * 4, abs=0.05)


@pytest.mark.requirement("REQ-PLOT-352")
def test_zoom_y_to_view_ignores_invalid_samples(plot: PlotStripe):
    active = _values([np.nan, 2.0, 4.0, np.nan])
    plot.add_signal(active)
    plot.zoom_to_fit()
    plot.zoom_y_to_view()
    y_lo, y_hi = active.view_box.viewRange()[1]
    assert np.isfinite([y_lo, y_hi]).all()
    assert y_lo < 2.0 < 4.0 < y_hi < 5.0


@pytest.mark.requirement("REQ-PLOT-352")
def test_all_invalid_signal_contributes_no_range(plot: PlotStripe):
    active = _values([np.nan, np.nan, np.nan])
    plot.add_signal(active)
    before = active.view_box.viewRange()[1]
    plot.zoom_y_to_view()
    plot.autorange_y()
    assert active.view_box.viewRange()[1] == before


# -- Canvas cursor labels (REQ-PLOT-351/353) ---------------------------------------


@pytest.mark.requirement("REQ-PLOT-351")
@pytest.mark.requirement("REQ-PLOT-353")
@pytest.mark.parametrize("enum", [None, {0: "Off", 1: "On"}])
def test_cursor_label_at_invalid_sample_shows_n_a(plot: PlotStripe, enum):
    from mdf_viewer.enums import CursorMode
    from mdf_viewer.view.cursors import CursorStripesView

    active = _values([1.0, 0.0, np.nan, 1.0], enum=enum)
    active.step_mode = True
    active.enum_display_cursor = enum is not None
    plot.add_signal(active)
    view = CursorStripesView()
    view.add_stripe(plot)
    view.apply_mode(CursorMode.ONE, [2.5, 3.0])
    view.update_labels([active], [2.5, 3.0], CursorMode.ONE)  # used to raise for enums
    label, _vb = view._labels[(0, active)]
    assert label.textItem.toPlainText() == "n/a"
    assert label.pos().y() == 0.0  # at the last valid sample before the cursor
