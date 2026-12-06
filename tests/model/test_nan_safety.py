"""Invalid (NaN) samples are handled everywhere a value is read (#199 M4).

MDF float channels could always contain NaN; bus recordings add J1939
invalid values as NaN. These tests use both MDF-loaded and hand-built data.
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pytest
from PyQt6.QtGui import QColor

from mdf_viewer.controller.cursor_controller import _fmt, _fmt_value
from mdf_viewer.model.axis_cursor import (
    nearest_instant_by_value,
    step_by_axis_value,
    time_to_axis_render_x,
)
from mdf_viewer.model.axis_resample import resample_to_axis
from mdf_viewer.model.interpolate import interpolate
from mdf_viewer.model.mdf_loader import MdfLoader
from mdf_viewer.model.signal_data import SignalData
from mdf_viewer.model.signal_metadata import SignalMetadata
from mdf_viewer.model.signal_search import SearchOperator, SearchRow, find_match
from mdf_viewer.view_model.active_signal import ActiveSignal

NAN = float("nan")
ENUM = {0: "Off", 1: "On"}


def _active(t, values, *, step: bool = False, enum: dict | None = None) -> ActiveSignal:
    data = SignalData(timestamps=np.asarray(t, float), samples=np.asarray(values, float))
    meta = SignalMetadata(name="s", group_index=0, channel_index=0, enum_map=enum or {})
    active = ActiveSignal(data=data, metadata=meta, color=QColor(255, 0, 0))
    active.step_mode = step
    return active


# -- interpolation -----------------------------------------------------------


@pytest.mark.requirement("REQ-PLOT-351")
def test_interpolate_returns_nan_from_an_invalid_governing_sample():
    step = _active([0, 1, 2, 3], [1.0, NAN, 3.0, 4.0], step=True)
    assert math.isnan(interpolate(step, 1.5))   # preceding sample invalid
    assert interpolate(step, 2.5) == 3.0
    linear = _active([0, 1, 2, 3], [1.0, NAN, 3.0, 4.0])
    assert math.isnan(interpolate(linear, 0.5))  # either neighbour invalid
    assert math.isnan(interpolate(linear, 1.5))
    assert interpolate(linear, 2.5) == 3.5
    assert interpolate(linear, 5.0) is None      # out of range stays None


# -- cursor value formatting -------------------------------------------------------


@pytest.mark.requirement("REQ-PLOT-351")
@pytest.mark.requirement("REQ-PLOT-353")
def test_cursor_values_show_n_a_for_invalid_samples():
    assert _fmt(NAN) == "n/a"
    assert _fmt_value(NAN, {}, False) == "n/a"
    assert _fmt_value(NAN, ENUM, True) == "n/a"  # used to raise ValueError
    assert _fmt_value(1.0, ENUM, True) == "On (1)"


# -- X-axis cursors ----------------------------------------------------------------


@pytest.mark.requirement("REQ-XAXIS-025")
def test_axis_render_x_is_never_nan():
    axis = _active([0, 1, 2, 3], [10.0, 20.0, NAN, 40.0], step=True)
    assert time_to_axis_render_x(axis, 2.5) == 20.0      # last valid before
    first_invalid = _active([0, 1, 2], [NAN, 5.0, 6.0], step=True)
    assert time_to_axis_render_x(first_invalid, 0.0) == 5.0  # none before: first valid
    assert time_to_axis_render_x(_active([0, 1], [NAN, NAN]), 0.5) == 0.0


@pytest.mark.requirement("REQ-XAXIS-025")
def test_nearest_instant_ignores_invalid_axis_samples():
    axis = _active([0, 1, 2, 3], [10.0, NAN, 30.0, NAN])
    assert nearest_instant_by_value(axis, 29.0, None) == 2.0   # used to raise
    assert nearest_instant_by_value(_active([0, 1], [NAN, NAN]), 5.0, 0.7) == 0.7


@pytest.mark.requirement("REQ-XAXIS-025")
def test_axis_value_stepping_skips_invalid_samples():
    axis = _active([0, 1, 2, 3, 4], [10.0, NAN, 10.0, NAN, 12.0])
    assert step_by_axis_value(axis, 0.0, +1, 1.0) == 4.0
    assert step_by_axis_value(axis, 4.0, -1, 1.0) == 2.0
    # Starting on an invalid sample compares against the last valid one behind.
    assert step_by_axis_value(axis, 1.0, +1, 1.0) == 4.0
    # Nothing further: clamps at the last valid sample, not an invalid one.
    tail = _active([0, 1, 2], [10.0, 10.0, NAN])
    assert step_by_axis_value(tail, 0.0, +1, 1.0) == 1.0


@pytest.mark.requirement("REQ-XAXIS-025")
def test_resampling_keeps_invalid_rows_so_the_curve_breaks():
    axis = _active([0, 1, 2, 3], [0.0, NAN, 2.0, 3.0])
    other = _active([0, 1, 2, 3], [5.0, 6.0, NAN, 8.0])
    x, y = resample_to_axis(axis, other)
    assert len(x) == len(y) == 4
    assert math.isnan(x[1]) and math.isnan(y[2])


# -- search ---------------------------------------------------------------------------


@pytest.mark.requirement("REQ-SEARCH-033")
@pytest.mark.parametrize("op", list(SearchOperator))
def test_invalid_samples_match_no_condition(op: SearchOperator):
    signal = _active([0, 1, 2], [NAN, NAN, NAN])
    assert find_match([SearchRow(signal, op, 1.0)], None) is None


@pytest.mark.requirement("REQ-SEARCH-033")
def test_conjunction_does_not_hold_while_a_row_is_invalid():
    a = _active([0, 1, 2, 3], [1.0, 1.0, 1.0, 1.0])
    b = _active([0, 1, 2, 3], [NAN, NAN, 7.0, 7.0])
    rows = [SearchRow(a, SearchOperator.EQ, 1.0), SearchRow(b, SearchOperator.NE, 5.0)]
    assert find_match(rows, None) == 2.0


# -- MDF channels with NaN (the latent MDF bug) ------------------------------------


def _write_mdf(path: Path, samples: np.ndarray) -> Path:
    from asammdf import MDF, Signal

    mdf = MDF(version="4.10")
    mdf.append([Signal(samples=samples, timestamps=np.arange(len(samples), dtype=float), name="Temp")])
    mdf.save(path, overwrite=True)
    mdf.close()
    return path


@pytest.mark.requirement("REQ-PLOT-352")
def test_mdf_channel_with_nan_has_finite_min_max(tmp_path: Path):
    loader = MdfLoader()
    loader.open(_write_mdf(tmp_path / "nan.mf4", np.array([1.0, NAN, 5.0, -2.0])))
    meta = next(m for g in loader.channel_tree() for m in g.channels if m.name == "Temp")
    data, full = loader.load_signal(meta.group_index, meta.channel_index)
    assert math.isnan(data.samples[1])
    assert (full.min_value, full.max_value) == (-2.0, 5.0)
    loader.close()


def test_all_invalid_mdf_channel_has_no_min_max(tmp_path: Path):
    loader = MdfLoader()
    loader.open(_write_mdf(tmp_path / "allnan.mf4", np.array([NAN, NAN])))
    meta = next(m for g in loader.channel_tree() for m in g.channels if m.name == "Temp")
    _, full = loader.load_signal(meta.group_index, meta.channel_index)
    assert (full.min_value, full.max_value) == (None, None)
    loader.close()
