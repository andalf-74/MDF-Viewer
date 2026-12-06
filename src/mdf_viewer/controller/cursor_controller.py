"""CursorController — owns cursor toggle state and position memory.

Cursor behaviour is self-contained enough to isolate from AppController:
  * toggle cycle: HIDDEN -> ONE -> TWO -> HIDDEN
  * remembers each cursor's last position across hide/show
  * computes per-signal interpolated values and delta
  * drives ActiveSignalsTable cursor columns and CursorView labels

The active signal list is *not* stored here — it is read on demand via
the ``get_active_signals`` callable injected at construction, so there is
a single authoritative list (owned by AppController).
"""

from __future__ import annotations

import math

from typing import TYPE_CHECKING, Any, Callable

import numpy as np

from mdf_viewer.enums import CursorMode
from mdf_viewer.model.interpolate import interpolate as _interpolate
from mdf_viewer.model.signal_rate import highest_rate_signal as _highest_rate_signal

if TYPE_CHECKING:
    from mdf_viewer.controller.interfaces import CursorValueSinkProtocol, CursorViewProtocol
    from mdf_viewer.view_model.active_signal import ActiveSignal

_ModeCallback = Callable[["CursorMode"], None]
_PositionCallback = Callable[[list, "CursorMode"], None]

# Cursor line colors (RGB tuples consumed by CursorView.set_line_colors)
_COLOR_C1 = (220, 220, 50)   # yellow — Cursor 1 and Cursor L
_COLOR_C2 = (255, 140, 0)    # orange — Cursor 2
_COLOR_CR = (50, 150, 255)   # blue   — Cursor R

# Stable dict key for the delta-time-position memory when no get_active_stripe
# is injected (single-stripe callers/tests) — keeps that whole codepath
# behaving as "one implicit stripe" with zero call-site changes.
_DEFAULT_STRIPE = object()

# Sentinel distinct from any real signal (including None) so the first
# samples-mode step after cursors are shown/reset always re-snaps (REQ-PLOT-094).
_UNSET_REFERENCE = object()


class CursorController:
    """Manages cursor mode, remembered positions, and value computation.

    Dependencies are injected so the class remains testable without a
    QApplication or real MDF file.
    """

    def __init__(
        self,
        cursor_view: CursorViewProtocol,
        get_x_range: Callable[[], tuple[float, float]],
        active_signals_table: CursorValueSinkProtocol,
        get_active_signals: Callable[[], list] | None = None,
        get_cursor_persistent: Callable[[], bool] | None = None,
        get_cursor_mode: Callable[[], str] | None = None,
        get_cursor_colors: Callable[[], tuple] | None = None,
        get_y_range: Callable[[], tuple[float, float]] | None = None,
        get_show_delta_time: Callable[[], bool] | None = None,
        get_delta_time_color: Callable[[], tuple] | None = None,
        get_selected_signals: Callable[[], list] | None = None,
        get_cursor_step_unit: Callable[[], str] | None = None,
        get_cursor_value_display: Callable[[], str] | None = None,
        get_cursor_step_samples: Callable[[], int] | None = None,
        get_cursor_step_pixels: Callable[[], int] | None = None,
        get_cursor_step_time_ms: Callable[[], float] | None = None,
        get_x_per_pixel: Callable[[], float] | None = None,
        get_active_stripe: Callable[[], Any] | None = None,
        pin_reference_signal: Callable[[], Any] | None = None,
        to_render_x: Callable[[float], float] | None = None,
        resolve_time_at_render_x: Callable[[float, float | None], float] | None = None,
        step_value: Callable[[float, int, float], float] | None = None,
        get_axis_signal: Callable[[], Any] | None = None,
    ) -> None:
        """
        Parameters
        ----------
        cursor_view:
            The CursorView that owns the InfiniteLines in the plot.
        get_x_range:
            Callable returning the current plot X range as (x_min, x_max).
            Used to place cursors on first activation.
        active_signals_table:
            ActiveSignalsTable — receives update_cursor_values calls.
        get_active_signals:
            Callable returning the current list of ActiveSignal objects.
            AppController passes ``lambda: controller.active_signals``.
            Defaults to an empty-list callable when omitted (useful in tests
            that only exercise toggle/mode behaviour).
        get_cursor_persistent:
            Callable returning whether cursors should remember their last
            position across hide/show cycles.  Defaults to ``lambda: True``.
        get_cursor_mode:
            Callable returning ``"1/2"`` or ``"L/R"``.  Defaults to
            ``lambda: "1/2"``.
        get_cursor_colors:
            Callable returning a 4-tuple ``(c1, c2, cl, cr)`` of RGB tuples.
            Defaults to the module-level color constants.
        get_y_range:
            Callable returning the current plot Y range as (y_min, y_max).
            Used to place the delta-time line on first TWO activation.
            Defaults to ``lambda: (0.0, 1.0)``.
        get_show_delta_time:
            Callable returning whether to show the delta-time line in the plot.
            Defaults to ``lambda: True``.
        get_delta_time_color:
            Callable returning the delta-time line color as an RGB tuple.
            Defaults to ``lambda: (200, 200, 200)``.
        get_active_stripe:
            Callable returning the currently active plot stripe (any hashable
            identity). Used only to key the delta-time line's remembered
            vertical position independently per stripe (REQ-PLOT-105).
            Defaults to a single fixed sentinel, so single-stripe callers see
            no behavior change.
        pin_reference_signal, to_render_x, resolve_time_at_render_x, step_value:
            The X-Axis Signal tab (#86) coordinate-space translation seam —
            all default to None/identity, so an ordinary time-based tab is
            unaffected. ``pin_reference_signal``, when set, pins
            ``_resolve_reference_signal()`` to always return this signal
            (the tab's axis signal, REQ-XAXIS-052) instead of running the
            selection-based highest-rate-signal logic (REQ-PLOT-091).
            ``to_render_x``/``resolve_time_at_render_x`` mirror CursorView's
            own seam (see its docstring) — used here for ``zoom_to_cursors()``
            and viewport-relative cursor placement. ``step_value``, when set,
            replaces the "time" step unit's plain time arithmetic with
            REQ-XAXIS-050/051's "step until the axis signal's value changes
            by at least this amount" algorithm.
        get_axis_signal:
            Callable returning the tab's axis signal (#86), or None outside
            an X-Axis Signal tab. When set, its own interpolated value is
            pushed to the Active Signals Table's pinned axis row on every
            refresh, the same way an ordinary active signal's row is
            (REQ-XAXIS-032).
        """
        self._view = cursor_view
        self._get_x_range = get_x_range
        self._table = active_signals_table
        self._get_active_signals: Callable[[], list] = (
            get_active_signals if get_active_signals is not None else (lambda: [])
        )
        self._get_cursor_persistent: Callable[[], bool] = (
            get_cursor_persistent if get_cursor_persistent is not None else (lambda: True)
        )
        self._get_cursor_mode: Callable[[], str] = (
            get_cursor_mode if get_cursor_mode is not None else (lambda: "1/2")
        )
        self._get_cursor_colors: Callable[[], tuple] = (
            get_cursor_colors
            if get_cursor_colors is not None
            else (lambda: (_COLOR_C1, _COLOR_C2, _COLOR_C1, _COLOR_CR))
        )
        self._get_y_range: Callable[[], tuple[float, float]] = (
            get_y_range if get_y_range is not None else (lambda: (0.0, 1.0))
        )
        self._get_show_delta_time: Callable[[], bool] = (
            get_show_delta_time if get_show_delta_time is not None else (lambda: True)
        )
        self._get_delta_time_color: Callable[[], tuple] = (
            get_delta_time_color
            if get_delta_time_color is not None
            else (lambda: (200, 200, 200))
        )
        self._get_selected_signals: Callable[[], list] = (
            get_selected_signals if get_selected_signals is not None else (lambda: [])
        )
        self._get_cursor_step_unit: Callable[[], str] = (
            get_cursor_step_unit if get_cursor_step_unit is not None else (lambda: "samples")
        )
        self._get_cursor_value_display: Callable[[], str] = (
            get_cursor_value_display
            if get_cursor_value_display is not None
            else (lambda: "active")
        )
        self._get_cursor_step_samples: Callable[[], int] = (
            get_cursor_step_samples if get_cursor_step_samples is not None else (lambda: 1)
        )
        self._get_cursor_step_pixels: Callable[[], int] = (
            get_cursor_step_pixels if get_cursor_step_pixels is not None else (lambda: 1)
        )
        self._get_cursor_step_time_ms: Callable[[], float] = (
            get_cursor_step_time_ms if get_cursor_step_time_ms is not None else (lambda: 10.0)
        )
        self._get_x_per_pixel: Callable[[], float] = (
            get_x_per_pixel if get_x_per_pixel is not None else (lambda: 1.0)
        )
        self._get_active_stripe: Callable[[], Any] = (
            get_active_stripe if get_active_stripe is not None else (lambda: _DEFAULT_STRIPE)
        )
        self._pin_reference_signal: Callable[[], Any] | None = pin_reference_signal
        self._to_render_x: Callable[[float], float] = to_render_x or (lambda t: t)
        self._resolve_time_at_render_x: Callable[[float, float | None], float] = (
            resolve_time_at_render_x or (lambda render_x, current_time: render_x)
        )
        self._step_value: Callable[[float, int, float], float] | None = step_value
        self._get_axis_signal: Callable[[], Any] | None = get_axis_signal

        self._mode = CursorMode.HIDDEN
        self._positions: list[float] = [0.0, 0.0]
        # Keyed by stripe identity so each stripe remembers its own delta-time
        # line position independently (REQ-PLOT-105); a single implicit key
        # is used when get_active_stripe isn't injected.
        self._delta_y_pos_by_stripe: dict[Any, float | None] = {}
        self._initialized = False
        self._left_idx: int = 0
        self._mode_changed_cb: _ModeCallback | None = None
        self._position_changed_cb: _PositionCallback | None = None
        self._active_cursor_idx: int | None = None
        # Tracks the reference signal used by the previous samples-mode step
        # (REQ-PLOT-094); _UNSET_REFERENCE so the very first step re-snaps too.
        self._last_sample_reference: Any = _UNSET_REFERENCE

        cursor_view.cursor_moved.connect(self._on_cursor_dragged)
        cursor_view.cursor_clicked.connect(self._on_cursor_clicked)
        cursor_view.delta_line_moved.connect(self._on_delta_line_dragged)
        cursor_view.cursor_fetch_requested.connect(self._on_cursor_fetch)
        cursor_view.delta_fetch_requested.connect(self._on_delta_fetch)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    @property
    def mode(self) -> CursorMode:
        return self._mode

    def set_mode_changed_callback(self, cb: _ModeCallback) -> None:
        """Register a callable invoked with the new CursorMode on every mode change."""
        self._mode_changed_cb = cb

    def set_position_changed_callback(self, cb: _PositionCallback) -> None:
        """Register a callable invoked with (positions, mode) whenever a visible cursor moves."""
        self._position_changed_cb = cb

    def zoom_to_cursors(self) -> tuple[float, float] | None:
        """Return (x_min, x_max) spanning the two cursors, or None if not in TWO mode.

        Returned in render space (identity for an ordinary tab; the axis
        signal's own values for an X-Axis Signal tab, #86) since the caller
        feeds this straight into zoom_to_x_range().
        """
        if self._mode != CursorMode.TWO:
            return None
        x1, x2 = (self._to_render_x(p) for p in self._positions)
        return (min(x1, x2), max(x1, x2))

    def press_left(self) -> None:
        """Move the active cursor one step to the left."""
        self._move_active_cursor(-1)

    def press_right(self) -> None:
        """Move the active cursor one step to the right."""
        self._move_active_cursor(+1)

    def toggle(self) -> None:
        """Advance: HIDDEN → ONE → TWO → HIDDEN."""
        if self._mode == CursorMode.HIDDEN:
            self._ensure_initialized()
            self._mode = CursorMode.ONE
        elif self._mode == CursorMode.ONE:
            self._mode = CursorMode.TWO
        else:
            self._mode = CursorMode.HIDDEN
        self._commit_mode()

    def press_cursor1(self) -> None:
        """Dot key: HIDDEN→ONE, ONE→HIDDEN, TWO→ONE."""
        if self._mode == CursorMode.HIDDEN:
            self._ensure_initialized()
            self._mode = CursorMode.ONE
        elif self._mode == CursorMode.ONE:
            self._mode = CursorMode.HIDDEN
        else:  # TWO
            self._mode = CursorMode.ONE
        self._commit_mode()

    def press_cursor2(self) -> None:
        """Comma key: HIDDEN→TWO, ONE→TWO, TWO→HIDDEN."""
        if self._mode == CursorMode.HIDDEN:
            self._ensure_initialized()
            self._mode = CursorMode.TWO
        elif self._mode == CursorMode.ONE:
            self._mode = CursorMode.TWO
        else:  # TWO
            self._mode = CursorMode.HIDDEN
        self._commit_mode()

    def jump_cursor1_to(self, x: float) -> None:
        """Move Cursor 1 to *x*, auto-enabling it if cursors are hidden (#110).

        Mirrors press_cursor1()'s HIDDEN→ONE transition; leaves Cursor 2/R
        untouched (REQ-SEARCH-050/051/052).
        """
        if self._mode == CursorMode.HIDDEN:
            self._ensure_initialized()
            self._mode = CursorMode.ONE
        self._positions[0] = x
        self._commit_mode()

    def cursor1_value_for(self, active: Any) -> float | None:
        """Cursor 1's current interpolated value for *active* (#110).

        Returns None while cursors are hidden — there is no "current
        position" to read a value at (REQ-SEARCH-013).
        """
        if self._mode == CursorMode.HIDDEN:
            return None
        return _interpolate(active, self._positions[0])

    def reset(self) -> None:
        """Called by AppController on file load — next toggle re-places cursors."""
        self._initialized = False
        self._delta_y_pos_by_stripe.clear()
        self._active_cursor_idx = None
        self._last_sample_reference = _UNSET_REFERENCE
        if self._mode != CursorMode.HIDDEN:
            self._mode = CursorMode.HIDDEN
            self._view.apply_mode(CursorMode.HIDDEN, self._positions)
            self._table.show_cursor_columns(False)
            if self._mode_changed_cb is not None:
                self._mode_changed_cb(self._mode)

    def recolor_signal(self, active: ActiveSignal, color) -> None:
        """Update cursor label colors when a signal's color changes."""
        self._view.recolor_labels(active, color)

    def on_signal_removed(self, active: ActiveSignal) -> None:
        """Remove cursor labels before the signal's ViewBox is destroyed.

        Must be called *before* PlotStripe.remove_signal() so the ViewBox
        is still in the scene when the label is removed.
        """
        self._view.remove_labels_for(active)

    def on_all_signals_cleared(self) -> None:
        """Clear all cursor labels before ViewBoxes are destroyed."""
        self._view.clear_labels()

    def on_active_stripe_changed(self, stripe: Any) -> None:
        """Re-show the delta-time line (if applicable) in the newly active stripe.

        Must be wired *after* the view's own set_active_stripe() in the same
        signal, so get_active_stripe() already reflects the new stripe by the
        time this re-triggers update_delta_time() with that stripe's own
        remembered position (REQ-PLOT-105).
        """
        if self._mode == CursorMode.TWO:
            self._refresh_delta_time()

    def refresh(self) -> None:
        """Re-compute cursor values and labels for the current active signals.

        Called by AppController after any change to the active signal list
        (add, remove, reorder).
        """
        self._refresh(update_labels=True)

    def snapshot(self) -> dict:
        """Return a serializable snapshot of the current cursor state."""
        return {
            "mode": self._mode.name,
            "positions": list(self._positions),
        }

    def restore(self, snapshot: dict) -> None:
        """Restore cursor state from a snapshot produced by snapshot()."""
        mode_name = snapshot.get("mode", "HIDDEN")
        try:
            self._mode = CursorMode[mode_name]
        except KeyError:
            self._mode = CursorMode.HIDDEN
        positions = snapshot.get("positions", [0.0, 0.0])
        if len(positions) >= 2:
            self._positions = [float(positions[0]), float(positions[1])]
        if self._mode != CursorMode.HIDDEN:
            self._initialized = True
        self._commit_mode()

    # ------------------------------------------------------------------
    # Slots (private)
    # ------------------------------------------------------------------

    def _on_cursor_clicked(self, index: int) -> None:
        self._active_cursor_idx = index

    def _on_cursor_dragged(self, index: int, x: float) -> None:
        self._active_cursor_idx = index
        self._positions[index] = x
        self._refresh(update_labels=True)
        self._notify_moved()

    def _on_delta_line_dragged(self, y: float) -> None:
        self._delta_y_pos_by_stripe[self._get_active_stripe()] = y

    def _on_cursor_fetch(self, index: int, x: float) -> None:
        """Move cursor to the X position clicked on the chevron."""
        self._positions[index] = x
        self._view.apply_mode(self._mode, self._positions)
        self._refresh(update_labels=True)
        self._notify_moved()

    def _on_delta_fetch(self, y: float) -> None:
        """Move the delta-time line to the Y position clicked on the chevron."""
        self._delta_y_pos_by_stripe[self._get_active_stripe()] = y
        self._refresh(update_labels=False)

    def _move_active_cursor(self, direction: int) -> None:
        """Move the active cursor one step in the given direction (-1 left, +1 right)."""
        if self._mode == CursorMode.HIDDEN:
            return
        idx = 0 if self._mode == CursorMode.ONE else self._active_cursor_idx
        if idx is None:
            return

        x = self._positions[idx]
        unit = self._get_cursor_step_unit()
        signal = self._resolve_reference_signal()

        if unit == "samples":
            if signal is None:
                self._last_sample_reference = _UNSET_REFERENCE
                return
            n = self._get_cursor_step_samples()
            reference_changed = (
                self._last_sample_reference is not _UNSET_REFERENCE
                and signal is not self._last_sample_reference
            )
            if reference_changed:
                new_x = self._snap_to_nearest_sample(signal, x)
            else:
                new_x = self._step_by_sample(signal, x, direction, n)
            self._last_sample_reference = signal
        elif unit == "pixels":
            px = self._get_cursor_step_pixels()
            # get_x_per_pixel() is in render-space units (axis-signal value
            # per pixel for an X-Axis Signal tab, #86) — the delta is applied
            # in render space, then resolved back to a time, rather than
            # added directly to a stored time (which would silently mix units).
            render_x = self._to_render_x(x) + direction * px * self._get_x_per_pixel()
            new_x = self._resolve_time_at_render_x(render_x, x)
            new_x = self._clamp_to_signal(new_x, signal)
        else:  # "time" (an axis-signal *value* amount for an X-Axis Signal tab)
            if self._step_value is not None and signal is not None:
                amount = self._get_cursor_step_time_ms()
                new_x = self._step_value(x, direction, amount)
            else:
                ms = self._get_cursor_step_time_ms()
                new_x = x + direction * ms / 1000.0
                new_x = self._clamp_to_signal(new_x, signal)

        self._positions[idx] = new_x
        self._view.apply_mode(self._mode, self._positions)
        self._refresh(update_labels=True)
        self._notify_moved()

    def _resolve_reference_signal(self) -> Any:
        """Return the reference signal for arrow-key stepping (REQ-PLOT-091).

        The highest-sample-rate signal among the current selection, or,
        when nothing is selected, among all active signals — unless
        pin_reference_signal is set (#86, REQ-XAXIS-052), in which case the
        tab's axis signal is always the reference regardless of selection.
        """
        if self._pin_reference_signal is not None:
            return self._pin_reference_signal()
        selected = self._get_selected_signals()
        candidates = selected if selected else self._get_active_signals()
        return _highest_rate_signal(candidates)

    def _snap_to_nearest_sample(self, signal: Any, x: float) -> float:
        """Return the reference signal's own sample nearest to *x* (REQ-PLOT-094)."""
        ts = signal.data.timestamps
        if len(ts) == 0:
            return x
        idx = int(np.searchsorted(ts, x))
        idx = min(max(idx, 0), len(ts) - 1)
        if idx > 0 and abs(float(ts[idx - 1]) - x) <= abs(float(ts[idx]) - x):
            idx -= 1
        return float(ts[idx])

    def _step_by_sample(self, signal: Any, x: float, direction: int, n: int) -> float:
        ts = signal.data.timestamps
        if len(ts) == 0:
            return x
        if direction > 0:
            idx = int(np.searchsorted(ts, x, side="right"))
            new_idx = min(idx + n - 1, len(ts) - 1)
        else:
            idx = int(np.searchsorted(ts, x, side="left")) - 1
            new_idx = max(idx - (n - 1), 0)
        return float(ts[new_idx])

    def _clamp_to_signal(self, x: float, signal: Any) -> float:
        if signal is not None and len(signal.data.timestamps) > 0:
            ts = signal.data.timestamps
            return max(float(ts[0]), min(float(ts[-1]), x))
        try:
            x_min, x_max = self._get_x_range()
            return max(x_min, min(x_max, x))
        except Exception:
            return x

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _ensure_initialized(self) -> None:
        if not self._initialized:
            self._place_viewport_positions()
            self._initialized = True
        elif not self._get_cursor_persistent():
            self._place_viewport_positions()

    def _commit_mode(self) -> None:
        if self._mode == CursorMode.HIDDEN:
            self._active_cursor_idx = None
        elif self._mode == CursorMode.ONE:
            self._active_cursor_idx = 0
        self._view.apply_mode(self._mode, self._positions)
        self._table.show_cursor_columns(self._mode != CursorMode.HIDDEN)
        self._refresh(update_labels=True)
        if self._mode_changed_cb is not None:
            self._mode_changed_cb(self._mode)
        self._notify_moved()

    def _notify_moved(self) -> None:
        """Invoke the position-changed callback, unless cursors are hidden."""
        if self._mode == CursorMode.HIDDEN:
            return
        if self._position_changed_cb is not None:
            self._position_changed_cb(list(self._positions), self._mode)

    def _place_viewport_positions(self) -> None:
        try:
            x_min, x_max = self._get_x_range()
        except Exception:
            x_min, x_max = 0.0, 1.0
        span = max(x_max - x_min, 0.0)
        # get_x_range() is render-space (identity for an ordinary tab; the
        # axis signal's own value range for an X-Axis Signal tab, #86) —
        # resolved back to a time before storing.
        self._positions[0] = self._resolve_time_at_render_x(x_min + span * 0.25, self._positions[0])
        self._positions[1] = self._resolve_time_at_render_x(x_min + span * 0.75, self._positions[1])

    def _refresh(self, *, update_labels: bool) -> None:
        """Update table values, cursor colors, and (optionally) plot labels."""
        if self._mode == CursorMode.HIDDEN:
            return

        cursor_mode = self._get_cursor_mode()
        active_signals = self._get_active_signals()
        color_c1, color_c2, color_cl, color_cr = self._get_cursor_colors()
        self._view.set_value_display_mode(self._get_cursor_value_display())

        if cursor_mode == "L/R":
            self._table.set_cursor_column_headers("Cursor L", "Cursor R")
            if self._mode == CursorMode.TWO:
                p0, p1 = self._positions
                if p0 < p1:
                    self._left_idx = 0
                elif p1 < p0:
                    self._left_idx = 1
                # equal positions: keep _left_idx unchanged (tie-breaking)
                right_idx = 1 - self._left_idx
                cl_x = self._positions[self._left_idx]
                cr_x = self._positions[right_idx]
                line_colors: list = [None, None]
                line_colors[self._left_idx] = color_cl
                line_colors[right_idx] = color_cr
                self._view.set_line_colors(line_colors[0], line_colors[1])
                for active in active_signals:
                    cl_val = _interpolate(active, cl_x)
                    cr_val = _interpolate(active, cr_x)
                    delta: float | None = (
                        cr_val - cl_val
                        if cl_val is not None and cr_val is not None
                        else None
                    )
                    em = active.metadata.enum_map
                    ed = active.enum_display_table
                    self._table.update_cursor_values(
                        active,
                        _fmt_value(cl_val, em, ed),
                        _fmt_value(cr_val, em, ed),
                        _fmt(delta),
                    )
                self._push_axis_cursor_values(cl_x, cr_x)
            else:  # ONE — single cursor is always Cursor L by definition
                self._view.set_line_colors(color_cl, color_cr)
                c_x = self._positions[0]
                for active in active_signals:
                    em = active.metadata.enum_map
                    ed = active.enum_display_table
                    self._table.update_cursor_values(
                        active, _fmt_value(_interpolate(active, c_x), em, ed), "", ""
                    )
                self._push_axis_cursor_values(c_x, None)
        else:  # "1/2" mode (default)
            self._table.set_cursor_column_headers("Cursor 1", "Cursor 2")
            self._view.set_line_colors(color_c1, color_c2)
            c1_x = self._positions[0]
            c2_x = self._positions[1] if self._mode == CursorMode.TWO else None
            for active in active_signals:
                c1_val = _interpolate(active, c1_x)
                c2_val = _interpolate(active, c2_x) if c2_x is not None else None
                delta2: float | None = (
                    c2_val - c1_val
                    if c1_val is not None and c2_val is not None
                    else None
                )
                em = active.metadata.enum_map
                ed = active.enum_display_table
                self._table.update_cursor_values(
                    active,
                    _fmt_value(c1_val, em, ed),
                    _fmt_value(c2_val, em, ed),
                    _fmt(delta2),
                )
            self._push_axis_cursor_values(c1_x, c2_x)

        if update_labels:
            if cursor_mode == "L/R":
                n0 = "Cursor L" if self._left_idx == 0 else "Cursor R"
                n1 = "Cursor R" if self._left_idx == 0 else "Cursor L"
            else:
                n0, n1 = "Cursor 1", "Cursor 2"
            self._view.set_cursor_names(n0, n1)
            self._view.update_labels(active_signals, self._positions, self._mode)

        self._refresh_delta_time()

    def _push_axis_cursor_values(self, x1: float, x2: float | None) -> None:
        """Push the axis signal's own interpolated value(s) to the Active
        Signals Table's pinned axis row (#86, REQ-XAXIS-032) — a no-op
        outside an X-Axis Signal tab. *x1*/*x2* are whatever cursor-column
        positions the caller just used for every ordinary row, so the axis
        row's columns show the same pair the rest of the table does,
        respecting cursor_mode's "1/2" vs "L/R" left/right assignment.
        """
        axis_signal = self._get_axis_signal() if self._get_axis_signal is not None else None
        if axis_signal is None:
            return
        val1 = _interpolate(axis_signal, x1)
        val2 = _interpolate(axis_signal, x2) if x2 is not None else None
        delta: float | None = val2 - val1 if val1 is not None and val2 is not None else None
        em = axis_signal.metadata.enum_map
        ed = axis_signal.enum_display_table
        self._table.update_axis_cursor_values(
            _fmt_value(val1, em, ed), _fmt_value(val2, em, ed), _fmt(delta)
        )

    def _refresh_delta_time(self) -> None:
        """Update the delta-time line, label, and table column header."""
        if self._mode == CursorMode.TWO:
            delta_t_str = self._format_delta_label()
            self._table.set_delta_column_header(delta_t_str)
            self._view.update_delta_time(
                x1=self._positions[0],
                x2=self._positions[1],
                delta_t_str=delta_t_str,
                y_pos=self._delta_y_pos_by_stripe.get(self._get_active_stripe()),
                show=self._get_show_delta_time(),
                color=self._get_delta_time_color(),
            )
        else:
            self._table.set_delta_column_header("Δ")
            self._view.update_delta_time(
                x1=0.0, x2=0.0, delta_t_str="", y_pos=None, show=False, color=(0, 0, 0)
            )

    def _format_delta_label(self) -> str:
        """Format the TWO-cursor delta label.

        In an X-Axis Signal tab (#86, REQ-XAXIS-060), the shared X-axis is
        the axis signal's own value rather than time, so the delta shown
        here is the axis signal's value delta/unit between the two cursors
        (mirroring _push_axis_cursor_values' own delta) instead of a raw
        time difference.
        """
        axis_signal = self._get_axis_signal() if self._get_axis_signal is not None else None
        if axis_signal is not None:
            val1 = _interpolate(axis_signal, self._positions[0])
            val2 = _interpolate(axis_signal, self._positions[1])
            if val1 is None or val2 is None:
                return "Δ = —"
            if math.isnan(val1) or math.isnan(val2):
                return f"Δ = {INVALID_TEXT}"
            unit = axis_signal.metadata.unit
            suffix = f" {unit}" if unit else ""
            return f"Δ = {abs(val2 - val1):.4g}{suffix}"
        delta_t = abs(self._positions[1] - self._positions[0])
        return f"Δt = {delta_t:.4g} s"



#: Shown for a cursor value read from an invalid sample (REQ-PLOT-351/353).
INVALID_TEXT = "n/a"


def _fmt(value: float | None) -> str:
    """Format a cursor value for display in the table."""
    if value is None:
        return ""
    if math.isnan(value):
        return INVALID_TEXT
    return f"{value:.6g}"


def _fmt_value(value: float | None, enum_map: dict[int, str], enum_display: bool) -> str:
    """Format a signal cursor value, using enum labels when applicable.

    When *enum_map* is non-empty and *enum_display* is True, formats as
    ``"LABEL (n)"``.  Falls back to plain numeric formatting otherwise.
    """
    if value is None:
        return ""
    if math.isnan(value):
        # Checked before int(round()), which raises on NaN (REQ-PLOT-353).
        return INVALID_TEXT
    if enum_map and enum_display:
        key = int(round(value))
        label = enum_map.get(key)
        if label is not None:
            return f"{label} ({key})"
    return f"{value:.6g}"
