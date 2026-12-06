"""Shared interpolation helper used by CursorController and CursorView."""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from mdf_viewer.view_model.active_signal import ActiveSignal


def interpolate(active: ActiveSignal, x: float) -> float | None:
    """Linearly interpolate the signal value at display-time *x*.

    *x* is in shared "display time" (REQ-PLOT-305) — when the signal
    belongs to a measurement with a nonzero X-axis offset, *x* is shifted
    back to that measurement's own raw recorded time before indexing into
    its timestamps, so cursor values stay correct regardless of how far
    that measurement's axis has been panned.

    Returns None when *x* is outside the signal's recorded range, and NaN
    when the governing sample is invalid (#199, REQ-PLOT-351): the preceding
    sample in step mode, or either neighbour when interpolating. NaN
    propagates through the arithmetic, so that needs no special case here;
    every caller must handle it.
    """
    ts = active.data.timestamps
    ys = active.data.samples
    offset = active.measurement.offset_s if active.measurement is not None else 0.0
    x -= offset
    if len(ts) == 0 or x < ts[0] or x > ts[-1]:
        return None
    idx = int(np.searchsorted(ts, x))
    if idx == 0:
        return float(ys[0])
    if idx >= len(ts):
        return float(ys[-1])
    y0 = float(ys[idx - 1])
    if active.step_mode:
        return y0
    t0, t1 = float(ts[idx - 1]), float(ts[idx])
    y1 = float(ys[idx])
    alpha = (x - t0) / (t1 - t0) if t1 != t0 else 0.0
    return y0 + alpha * (y1 - y0)
