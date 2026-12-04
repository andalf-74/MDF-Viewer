from __future__ import annotations

from pathlib import Path

from PyQt6.QtGui import QColor, QKeySequence
from PyQt6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QKeySequenceEdit,
    QLabel,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from mdf_viewer.logging_config import open_log_folder
from mdf_viewer.settings import (
    DEFAULT_CONFIG_PATH_MODE,
    DEFAULT_CURSOR_COLOR_C1,
    DEFAULT_CURSOR_COLOR_C2,
    DEFAULT_CURSOR_COLOR_CL,
    DEFAULT_CURSOR_COLOR_CR,
    DEFAULT_CURSOR_STEP_PIXELS,
    DEFAULT_CURSOR_STEP_SAMPLES,
    DEFAULT_CURSOR_STEP_TIME_MS,
    DEFAULT_DELTA_TIME_COLOR,
    DEFAULT_KEEP_SIGNALS_ON_LOAD,
    DEFAULT_PLOT_BACKGROUND_COLOR,
    DEFAULT_SELECTED_LINE_BOOST,
    DEFAULT_SHOW_ONLY_SELECTED_Y_AXIS,
    Settings,
)
from mdf_viewer.view.keymap_presets import (
    ACTION_IDS,
    ACTION_LABELS,
    BUILTIN_PRESETS,
    DEFAULT_PRESET,
    KeymapValidationError,
    keymap_to_dict,
    load_mvck,
    resolve_keymap,
    save_mvck,
)

_LOGGING_LEVELS = ["DEBUG", "INFO", "WARNING", "ERROR"]

_Z_ORDER_OPTIONS: list[tuple[str, str]] = [
    ("top_first",    "Top row on top"),
    ("bottom_first", "Bottom row on top"),
]

_SIGNAL_BROWSER_VIEW_MODE_OPTIONS: list[tuple[str, str]] = [
    ("flat", "Flat"),
    ("tree", "Tree"),
]


_FALLBACK_PREVIEW = "ZF_DTI._.AutoDiagPosition.PosADP"


class PreferencesDialog(QDialog):
    def __init__(
        self,
        settings: Settings,
        parent: QWidget | None = None,
        preview_name: str | None = None,
        initial_tab_index: int = 0,
    ) -> None:
        super().__init__(parent)
        self._settings = settings
        self._preview_name = preview_name or _FALLBACK_PREVIEW
        self.setWindowTitle("Preferences")
        self.setMinimumWidth(380)
        self._build_ui()
        self._tabs.setCurrentIndex(initial_tab_index)

    @property
    def current_tab_index(self) -> int:
        """The tab showing right now — read after `exec()` to remember it
        for the next open (#169), regardless of OK vs Cancel."""
        return self._tabs.currentIndex()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)

        tabs = QTabWidget()

        general = QWidget()
        general_layout = QVBoxLayout(general)

        undo_row = QHBoxLayout()
        undo_row.addWidget(QLabel("Undo steps:"))
        self._undo_steps = QSpinBox()
        self._undo_steps.setMinimum(1)
        self._undo_steps.setMaximum(100)
        self._undo_steps.setValue(self._settings.max_undo_steps)
        self._undo_steps.setToolTip(
            "Number of zoom steps that can be undone (Ctrl+Z).\n"
            "Higher values use more memory."
        )
        undo_row.addWidget(self._undo_steps)
        undo_row.addStretch()
        general_layout.addLayout(undo_row)

        general_layout.addSpacing(8)
        general_layout.addWidget(QLabel("When loading a new file while signals are active:"))
        self._keep_signals_group = QButtonGroup(self)
        self._keep_always = QRadioButton("Always keep active signals")
        self._keep_ask = QRadioButton("Ask each time")
        self._keep_never = QRadioButton("Always discard active signals")
        self._keep_signals_group.addButton(self._keep_always, 0)
        self._keep_signals_group.addButton(self._keep_ask, 1)
        self._keep_signals_group.addButton(self._keep_never, 2)
        setting = self._settings.keep_signals_on_load
        if setting == "ask":
            self._keep_ask.setChecked(True)
        elif setting == "never":
            self._keep_never.setChecked(True)
        else:
            self._keep_always.setChecked(True)
        general_layout.addWidget(self._keep_always)
        general_layout.addWidget(self._keep_ask)
        general_layout.addWidget(self._keep_never)

        general_layout.addSpacing(8)
        path_mode_row = QHBoxLayout()
        path_mode_row.addWidget(QLabel("Store measurement path in config as:"))
        self._config_path_mode = QComboBox()
        self._config_path_mode.addItem("Absolute", "absolute")
        self._config_path_mode.addItem("Relative", "relative")
        idx = 1 if self._settings.config_path_mode == "relative" else 0
        self._config_path_mode.setCurrentIndex(idx)
        self._config_path_mode.setToolTip(
            "Absolute: the full path is stored (always works, not portable).\n"
            "Relative: the path is stored relative to the .mvc file (portable)."
        )
        path_mode_row.addWidget(self._config_path_mode)
        path_mode_row.addStretch()
        general_layout.addLayout(path_mode_row)

        self._prompt_save_config = QCheckBox("Prompt to save configuration when closing")
        self._prompt_save_config.setChecked(self._settings.prompt_save_config_on_close)
        self._prompt_save_config.setToolTip(
            "When active signals are loaded, ask whether to save a .mvc config file on exit."
        )
        general_layout.addWidget(self._prompt_save_config)

        general_layout.addSpacing(8)
        self._logging_enabled = QCheckBox("Enable logging")
        self._logging_enabled.setChecked(self._settings.logging_enabled)
        self._logging_enabled.setToolTip(
            "Write application lifecycle events and errors to a log file."
        )
        general_layout.addWidget(self._logging_enabled)

        log_level_row = QHBoxLayout()
        log_level_row.addWidget(QLabel("Log level:"))
        self._log_level = QComboBox()
        self._log_level.addItems(_LOGGING_LEVELS)
        level = self._settings.logging_level
        self._log_level.setCurrentIndex(
            _LOGGING_LEVELS.index(level) if level in _LOGGING_LEVELS else 1
        )
        # Set explicitly, not left to the toggled signal below: a freshly
        # constructed QCheckBox already unchecked doesn't emit `toggled` when
        # .setChecked(False) is a no-op, so a dialog opened with logging
        # already disabled would otherwise leave this incorrectly enabled.
        self._log_level.setEnabled(self._logging_enabled.isChecked())
        self._logging_enabled.toggled.connect(self._log_level.setEnabled)
        log_level_row.addWidget(self._log_level)
        log_level_row.addStretch()
        self._open_log_folder_btn = QPushButton("Open log folder")
        self._open_log_folder_btn.clicked.connect(lambda: open_log_folder(self._settings))
        log_level_row.addWidget(self._open_log_folder_btn)
        general_layout.addLayout(log_level_row)

        general_layout.addStretch()
        tabs.addTab(general, "General")

        cursors = QWidget()
        cursors_layout = QVBoxLayout(cursors)

        self._cursor_mode_group = QButtonGroup(self)
        self._cursor_12 = QRadioButton("Cursor 1 / 2")
        self._cursor_12.setToolTip(
            "Cursor 1 and Cursor 2 always stay the same cursor, regardless of their position.\n"
            "Delta is always Cursor 2 − Cursor 1."
        )
        self._cursor_lr = QRadioButton("Cursor L / R")
        self._cursor_lr.setToolTip(
            "Cursor L is always the cursor on the left, Cursor R is always the cursor on the right.\n"
            "Delta is always Cursor R − Cursor L."
        )
        self._cursor_mode_group.addButton(self._cursor_12, 0)
        self._cursor_mode_group.addButton(self._cursor_lr, 1)
        if self._settings.cursor_mode == "L/R":
            self._cursor_lr.setChecked(True)
        else:
            self._cursor_12.setChecked(True)
        mode_row = QHBoxLayout()
        mode_row.addWidget(self._cursor_12)
        mode_row.addWidget(self._cursor_lr)
        mode_row.addStretch()
        cursors_layout.addLayout(mode_row)

        self._cursor_persistent = QCheckBox("Persistent cursors")
        self._cursor_persistent.setChecked(self._settings.cursor_persistent)
        self._cursor_persistent.setToolTip(
            "If activated, cursors keep their last position when hidden and reshown.\n"
            "If deactivated, toggling the cursors makes them reappear in the current view."
        )
        cursors_layout.addWidget(self._cursor_persistent)

        cursors_layout.addSpacing(8)

        def _make_swatch(rgb: tuple[int, int, int], label: str) -> _CursorColorSwatch:
            return _CursorColorSwatch(QColor(*rgb), f"Click to change {label}'s color")

        self._swatch_c1 = _make_swatch(self._settings.cursor_color_c1, "Cursor 1")
        self._swatch_c2 = _make_swatch(self._settings.cursor_color_c2, "Cursor 2")
        self._swatch_cl = _make_swatch(self._settings.cursor_color_cl, "Cursor L")
        self._swatch_cr = _make_swatch(self._settings.cursor_color_cr, "Cursor R")

        color_grid = QGridLayout()
        color_grid.setHorizontalSpacing(6)
        color_grid.setColumnStretch(2, 1)  # gap column between the two pairs
        color_grid.setColumnStretch(5, 1)  # trailing stretch
        color_grid.addWidget(self._swatch_c1, 0, 0)
        color_grid.addWidget(QLabel("Cursor 1"), 0, 1)
        color_grid.addWidget(self._swatch_c2, 0, 3)
        color_grid.addWidget(QLabel("Cursor 2"), 0, 4)
        color_grid.addWidget(self._swatch_cl, 1, 0)
        color_grid.addWidget(QLabel("Cursor L"), 1, 1)
        color_grid.addWidget(self._swatch_cr, 1, 3)
        color_grid.addWidget(QLabel("Cursor R"), 1, 4)
        cursors_layout.addLayout(color_grid)

        cursors_layout.addSpacing(8)

        delta_row = QHBoxLayout()
        self._show_delta_time = QCheckBox("Show ∆-Time in Plot")
        self._show_delta_time.setChecked(self._settings.show_delta_time_in_plot)
        self._swatch_delta = _make_swatch(self._settings.delta_time_color, "∆-Time")
        delta_row.addWidget(self._show_delta_time)
        delta_row.addStretch()
        delta_row.addWidget(self._swatch_delta)
        delta_row.addWidget(QLabel("∆-Time color"))
        cursors_layout.addLayout(delta_row)

        cursors_layout.addSpacing(8)

        value_display_row = QHBoxLayout()
        value_display_row.addWidget(QLabel("Display values at cursors:"))
        self._value_display_combo = QComboBox()
        self._value_display_combo.addItems(["Neither", "Active", "Both"])
        self._value_display_combo.setToolTip(
            "Neither: no per-signal value labels shown on the plot.\n"
            "Active: shows values at whichever cursor is nearest the mouse "
            "when two cursors are active (the default).\n"
            "Both: shows values at both cursors at once when two cursors "
            "are active."
        )
        value_index = {"neither": 0, "active": 1, "both": 2}.get(
            self._settings.cursor_value_display, 1
        )
        self._value_display_combo.setCurrentIndex(value_index)
        value_display_row.addWidget(self._value_display_combo)
        value_display_row.addStretch()
        cursors_layout.addLayout(value_display_row)

        cursors_layout.addSpacing(8)

        # Arrow-key step
        step_row = QHBoxLayout()
        step_row.addWidget(QLabel("Arrow key step:"))
        self._step_unit = QComboBox()
        self._step_unit.addItems(["Samples", "Pixels", "Time"])
        self._step_unit.setToolTip(
            "Samples: steps by a number of the reference signal's recorded "
            "samples.\n"
            "Pixels: steps by a number of screen pixels.\n"
            "Time: steps by an amount of time. In an X-Axis Signal tab, "
            "steps by an amount of the axis signal's own recorded value "
            "instead, since the axis is not time there."
        )
        unit_index = {"samples": 0, "pixels": 1, "time": 2}.get(
            self._settings.cursor_step_unit, 0
        )
        self._step_unit.setCurrentIndex(unit_index)
        step_row.addWidget(self._step_unit)

        self._step_amount = QDoubleSpinBox()
        self._step_amount.setMinimum(0.1)
        self._step_amount.setMaximum(99999.0)
        self._step_amount.setFixedWidth(80)
        step_row.addWidget(self._step_amount)

        self._step_unit_label = QLabel()
        step_row.addWidget(self._step_unit_label)
        step_row.addStretch()
        cursors_layout.addLayout(step_row)

        # Per-unit cached amounts (so switching units doesn't lose the value)
        self._step_values = {
            "samples": float(self._settings.cursor_step_samples),
            "pixels": float(self._settings.cursor_step_pixels),
            "time": self._settings.cursor_step_time_ms,
        }
        self._step_unit.currentIndexChanged.connect(self._on_step_unit_changed)
        self._on_step_unit_changed(unit_index)  # configure spinbox for current unit

        reset_row = QHBoxLayout()
        reset_row.addStretch()
        self._cursor_reset_btn = QPushButton("Reset to defaults")
        self._cursor_reset_btn.setToolTip(
            "Reset cursor colors, ∆-Time display, cursor value display, "
            "and arrow-key step settings to their defaults"
        )
        self._cursor_reset_btn.clicked.connect(self._reset_cursor_colors)
        reset_row.addWidget(self._cursor_reset_btn)
        cursors_layout.addLayout(reset_row)

        cursors_layout.addStretch()
        tabs.addTab(cursors, "Cursors")

        signals = QWidget()
        signals_layout = QVBoxLayout(signals)

        view_mode_row = QHBoxLayout()
        view_mode_row.addWidget(QLabel("Signal Browser view:"))
        self._view_mode_combo = QComboBox()
        for _, label in _SIGNAL_BROWSER_VIEW_MODE_OPTIONS:
            self._view_mode_combo.addItem(label)
        view_mode_keys = [k for k, _ in _SIGNAL_BROWSER_VIEW_MODE_OPTIONS]
        self._view_mode_combo.setCurrentIndex(
            view_mode_keys.index(self._settings.signal_browser_view_mode)
            if self._settings.signal_browser_view_mode in view_mode_keys else 0
        )
        self._view_mode_combo.setToolTip(
            "Flat: every channel from every loaded measurement in one list.\n"
            "Tree: channels grouped by measurement and channel group."
        )
        view_mode_row.addWidget(self._view_mode_combo)
        view_mode_row.addStretch()
        signals_layout.addLayout(view_mode_row)

        signals_layout.addSpacing(8)

        z_row = QHBoxLayout()
        z_row.addWidget(QLabel("Z-Order:"))
        self._z_order_combo = QComboBox()
        for _, label in _Z_ORDER_OPTIONS:
            self._z_order_combo.addItem(label)
        z_keys = [k for k, _ in _Z_ORDER_OPTIONS]
        self._z_order_combo.setCurrentIndex(
            z_keys.index(self._settings.signal_z_order)
            if self._settings.signal_z_order in z_keys else 0
        )
        self._z_order_combo.setToolTip(
            "Which row of the Active Signals Table appears in the foreground of the plot."
        )
        z_row.addWidget(self._z_order_combo)
        z_row.addStretch()
        signals_layout.addLayout(z_row)

        boost_row = QHBoxLayout()
        boost_row.addWidget(QLabel("Selected signal line boost:"))
        self._line_boost = QSpinBox()
        self._line_boost.setMinimum(0)
        self._line_boost.setMaximum(5)
        self._line_boost.setSuffix(" px")
        self._line_boost.setValue(self._settings.selected_line_boost)
        self._line_boost.setToolTip(
            "Extra line width applied to the selected signal.\n"
            "Set to 0 to disable the boost."
        )
        boost_row.addWidget(self._line_boost)
        boost_row.addStretch()
        signals_layout.addLayout(boost_row)

        self._show_only_selected_y_axis = QCheckBox("Show only selected signal's Y-axis")
        self._show_only_selected_y_axis.setChecked(self._settings.show_only_selected_y_axis)
        self._show_only_selected_y_axis.setToolTip(
            "When checked, only the Y-axis of the currently selected signal is shown.\n"
            "All other Y-axes are hidden to give the plot more horizontal space.\n"
            "When no signal is selected, all Y-axes are shown."
        )
        signals_layout.addWidget(self._show_only_selected_y_axis)

        self._ast_unit_column = QCheckBox("Show Unit column in the Active Signals Table")
        self._ast_unit_column.setChecked(self._settings.ast_unit_column_visible)
        self._ast_unit_column.setToolTip(
            "Adds a Unit column next to the signal name in every tab's\n"
            "Active Signals Table. Also available from the table's context menu."
        )
        signals_layout.addWidget(self._ast_unit_column)

        signals_layout.addSpacing(8)

        bg_row = QHBoxLayout()
        bg_row.addWidget(QLabel("Plot background color:"))
        self._swatch_bg = _CursorColorSwatch(
            QColor(*self._settings.plot_background_color),
            "Click to change the plot canvas background color",
        )
        bg_row.addWidget(self._swatch_bg)
        bg_row.addStretch()
        bg_reset_btn = QPushButton("Reset to default")
        bg_reset_btn.clicked.connect(self._reset_plot_background_color)
        bg_row.addWidget(bg_reset_btn)
        signals_layout.addLayout(bg_row)

        signals_layout.addSpacing(8)

        from mdf_viewer.view._display_name_controls import DisplayNameRuleControls
        self._display_name_controls = DisplayNameRuleControls(
            self._settings, self._preview_name
        )
        signals_layout.addWidget(self._display_name_controls)

        signals_layout.addStretch()
        tabs.addTab(signals, "Signals")

        self._build_shortcuts_tab(tabs)

        self._tabs = tabs
        layout.addWidget(tabs)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._apply)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _apply(self) -> None:
        self._settings.max_undo_steps = self._undo_steps.value()
        bid = self._keep_signals_group.checkedId()
        self._settings.keep_signals_on_load = ("always", "ask", "never")[bid] if bid >= 0 else DEFAULT_KEEP_SIGNALS_ON_LOAD
        self._settings.config_path_mode = self._config_path_mode.currentData() or DEFAULT_CONFIG_PATH_MODE
        self._settings.prompt_save_config_on_close = self._prompt_save_config.isChecked()
        self._settings.logging_enabled = self._logging_enabled.isChecked()
        self._settings.logging_level = self._log_level.currentText()
        self._settings.signal_browser_view_mode = _SIGNAL_BROWSER_VIEW_MODE_OPTIONS[self._view_mode_combo.currentIndex()][0]
        self._settings.signal_z_order = _Z_ORDER_OPTIONS[self._z_order_combo.currentIndex()][0]
        self._settings.selected_line_boost = self._line_boost.value()
        self._settings.show_only_selected_y_axis = self._show_only_selected_y_axis.isChecked()
        self._settings.ast_unit_column_visible = self._ast_unit_column.isChecked()
        self._settings.plot_background_color = self._swatch_bg.rgb()
        self._display_name_controls.apply_to_settings(self._settings)
        self._settings.cursor_persistent = self._cursor_persistent.isChecked()
        self._settings.cursor_mode = "L/R" if self._cursor_lr.isChecked() else "1/2"
        self._settings.cursor_color_c1 = self._swatch_c1.rgb()
        self._settings.cursor_color_c2 = self._swatch_c2.rgb()
        self._settings.cursor_color_cl = self._swatch_cl.rgb()
        self._settings.cursor_color_cr = self._swatch_cr.rgb()
        self._settings.show_delta_time_in_plot = self._show_delta_time.isChecked()
        self._settings.delta_time_color = self._swatch_delta.rgb()
        # Flush the current spinbox value back to the cache before saving
        self._flush_step_amount()
        unit_key = ["samples", "pixels", "time"][self._step_unit.currentIndex()]
        self._settings.cursor_step_unit = unit_key
        self._settings.cursor_step_samples = max(1, int(self._step_values["samples"]))
        self._settings.cursor_step_pixels = max(1, int(self._step_values["pixels"]))
        self._settings.cursor_step_time_ms = max(0.1, self._step_values["time"])
        value_display_key = ["neither", "active", "both"][self._value_display_combo.currentIndex()]
        self._settings.cursor_value_display = value_display_key
        self._settings.keymap = keymap_to_dict(self._keymap_working)
        self._settings.keymap_preset_label = self._keymap_label_value
        self.accept()

    def _on_step_unit_changed(self, index: int) -> None:
        self._flush_step_amount()
        unit_key = ["samples", "pixels", "time"][index]
        if unit_key == "time":
            self._step_amount.setDecimals(1)
            self._step_amount.setSingleStep(1.0)
            self._step_unit_label.setText("ms")
        else:
            self._step_amount.setDecimals(0)
            self._step_amount.setSingleStep(1.0)
            self._step_unit_label.setText("samples" if unit_key == "samples" else "px")
        self._step_amount.setValue(self._step_values[unit_key])
        self._current_step_unit_key = unit_key

    def _flush_step_amount(self) -> None:
        key = getattr(self, "_current_step_unit_key", None)
        if key is not None:
            self._step_values[key] = self._step_amount.value()

    def _reset_plot_background_color(self) -> None:
        self._swatch_bg.set_color(QColor(*DEFAULT_PLOT_BACKGROUND_COLOR))

    def _reset_cursor_colors(self) -> None:
        self._swatch_c1.set_color(QColor(*DEFAULT_CURSOR_COLOR_C1))
        self._swatch_c2.set_color(QColor(*DEFAULT_CURSOR_COLOR_C2))
        self._swatch_cl.set_color(QColor(*DEFAULT_CURSOR_COLOR_CL))
        self._swatch_cr.set_color(QColor(*DEFAULT_CURSOR_COLOR_CR))
        self._swatch_delta.set_color(QColor(*DEFAULT_DELTA_TIME_COLOR))
        self._show_delta_time.setChecked(True)
        self._step_values = {
            "samples": float(DEFAULT_CURSOR_STEP_SAMPLES),
            "pixels": float(DEFAULT_CURSOR_STEP_PIXELS),
            "time": DEFAULT_CURSOR_STEP_TIME_MS,
        }
        self._on_step_unit_changed(0)
        self._step_unit.setCurrentIndex(0)
        self._value_display_combo.setCurrentIndex(1)  # "Active"

    # ------------------------------------------------------------------
    # Shortcuts tab (#111)
    # ------------------------------------------------------------------

    def _build_shortcuts_tab(self, tabs: QTabWidget) -> None:
        """A working copy of the keymap, edited entirely in this dialog's
        own state — nothing touches `self._settings` until `_apply()`
        (REQ-KEYS-050–055), matching every other tab's one-call-per-
        `_apply()` convention."""
        self._keymap_working: dict = dict(
            resolve_keymap(self._settings.keymap, self._settings.keymap_preset_label)
        )
        self._keymap_label_value: str = self._settings.keymap_preset_label
        self._keymap_row_widgets: dict = {}
        self._keymap_edits_in_progress: set = set()

        shortcuts = QWidget()
        shortcuts_layout = QVBoxLayout(shortcuts)

        preset_row = QHBoxLayout()
        preset_row.addWidget(QLabel("Preset:"))
        self._keymap_preset_combo = QComboBox()
        self._keymap_preset_combo.addItems(list(BUILTIN_PRESETS))
        self._keymap_preset_combo.setCurrentIndex(-1)
        self._keymap_preset_combo.currentTextChanged.connect(self._on_keymap_preset_selected)
        preset_row.addWidget(self._keymap_preset_combo)
        load_btn = QPushButton("Load…")
        load_btn.clicked.connect(self._on_keymap_load_clicked)
        preset_row.addWidget(load_btn)
        save_btn = QPushButton("Save As…")
        save_btn.clicked.connect(self._on_keymap_save_clicked)
        preset_row.addWidget(save_btn)
        preset_row.addStretch()
        shortcuts_layout.addLayout(preset_row)

        self._keymap_status_label = QLabel()
        shortcuts_layout.addWidget(self._keymap_status_label)
        self._refresh_keymap_status_label()

        # QGridLayout (not one QHBoxLayout per row) so every row's key
        # fields line up in fixed columns regardless of each action's
        # label length — a per-row QHBoxLayout left the fields starting at
        # whatever X position that row's own label happened to end at
        # (live-testing feedback).
        rows_layout = QGridLayout()
        rows_layout.setHorizontalSpacing(10)
        rows_container = QWidget()
        rows_container.setLayout(rows_layout)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(rows_container)
        shortcuts_layout.addWidget(scroll)

        header_font_bold = QLabel("Action").font()
        header_font_bold.setBold(True)
        for col, text in enumerate(["Action", "Primary", "Secondary", ""]):
            header = QLabel(text)
            header.setFont(header_font_bold)
            rows_layout.addWidget(header, 0, col)

        for row_index, action_id in enumerate(ACTION_IDS, start=1):
            rows_layout.addWidget(QLabel(ACTION_LABELS[action_id]), row_index, 0)

            primary_edit = QKeySequenceEdit()
            primary_edit.setMaximumSequenceLength(1)
            secondary_edit = QKeySequenceEdit()
            secondary_edit.setMaximumSequenceLength(1)
            primary, secondary = self._keymap_working[action_id]
            primary_edit.setKeySequence(primary)
            if secondary is not None:
                secondary_edit.setKeySequence(secondary)
            primary_edit.editingFinished.connect(
                lambda aid=action_id, slot="primary": self._on_keymap_field_edited(aid, slot)
            )
            secondary_edit.editingFinished.connect(
                lambda aid=action_id, slot="secondary": self._on_keymap_field_edited(aid, slot)
            )
            rows_layout.addWidget(primary_edit, row_index, 1)
            rows_layout.addWidget(secondary_edit, row_index, 2)

            reset_btn = QPushButton("Reset")
            reset_btn.setToolTip(f'Reset "{ACTION_LABELS[action_id]}" to its default binding')
            reset_btn.clicked.connect(lambda checked=False, aid=action_id: self._reset_keymap_row(aid))
            rows_layout.addWidget(reset_btn, row_index, 3)

            self._keymap_row_widgets[action_id] = (primary_edit, secondary_edit)

        rows_layout.setColumnStretch(0, 1)  # label column absorbs extra width
        rows_layout.setRowStretch(len(ACTION_IDS) + 1, 1)  # push rows to the top

        reset_all_row = QHBoxLayout()
        reset_all_row.addStretch()
        reset_all_btn = QPushButton("Reset All to Defaults")
        reset_all_btn.clicked.connect(self._on_keymap_reset_all)
        reset_all_row.addWidget(reset_all_btn)
        shortcuts_layout.addLayout(reset_all_row)

        tabs.addTab(shortcuts, "Shortcuts")

    def _refresh_keymap_status_label(self) -> None:
        self._keymap_status_label.setText(f"Current: {self._keymap_label_value}")

    def _find_keymap_conflict(self, action_id: str, seq: QKeySequence) -> "str | None":
        """The action id already using *seq* (primary or secondary),
        excluding *action_id* itself — or None (REQ-KEYS-040)."""
        for other_id, (primary, secondary) in self._keymap_working.items():
            if other_id == action_id:
                continue
            if (not primary.isEmpty() and primary == seq) or (
                secondary is not None and secondary == seq
            ):
                return other_id
        return None

    def _on_keymap_field_edited(self, action_id: str, slot: str) -> None:
        # Reentrancy guard (#111, live-testing found the conflict warning
        # appeared twice): showing the modal QMessageBox below moves focus
        # away from *edit*, and QKeySequenceEdit.editingFinished fires on
        # focus-out as well as on sequence-complete — without this guard,
        # that focus-out re-enters this same handler for the same (still
        # conflicting) value before the revert below has run.
        key = (action_id, slot)
        if key in self._keymap_edits_in_progress:
            return
        self._keymap_edits_in_progress.add(key)
        try:
            primary_edit, secondary_edit = self._keymap_row_widgets[action_id]
            edit = primary_edit if slot == "primary" else secondary_edit
            new_seq = edit.keySequence()
            primary, secondary = self._keymap_working[action_id]
            previous = primary if slot == "primary" else (secondary or QKeySequence())

            if not new_seq.isEmpty():
                conflict = self._find_keymap_conflict(action_id, new_seq)
                if conflict is not None:
                    QMessageBox.warning(
                        self,
                        "Shortcut Conflict",
                        f'"{new_seq.toString()}" is already assigned to '
                        f'"{ACTION_LABELS[conflict]}".',
                    )
                    edit.setKeySequence(previous)
                    return

            if slot == "primary":
                self._keymap_working[action_id] = (new_seq, secondary)
            else:
                self._keymap_working[action_id] = (
                    primary, new_seq if not new_seq.isEmpty() else None,
                )
            self._keymap_label_value = "Custom"
            self._refresh_keymap_status_label()
        finally:
            self._keymap_edits_in_progress.discard(key)

    def _reset_keymap_row(self, action_id: str) -> None:
        primary, secondary = DEFAULT_PRESET[action_id]
        self._keymap_working[action_id] = (QKeySequence(primary), secondary)
        primary_edit, secondary_edit = self._keymap_row_widgets[action_id]
        primary_edit.setKeySequence(primary)
        secondary_edit.setKeySequence(secondary or QKeySequence())
        self._keymap_label_value = "Custom"
        self._refresh_keymap_status_label()

    def _load_keymap_preset(self, preset: dict, label: str) -> None:
        self._keymap_working = dict(preset)
        for action_id, (primary_edit, secondary_edit) in self._keymap_row_widgets.items():
            primary, secondary = preset[action_id]
            primary_edit.setKeySequence(primary)
            secondary_edit.setKeySequence(secondary or QKeySequence())
        self._keymap_label_value = label
        self._refresh_keymap_status_label()

    def _on_keymap_preset_selected(self, name: str) -> None:
        if name in BUILTIN_PRESETS:
            self._load_keymap_preset(BUILTIN_PRESETS[name], name)

    def _on_keymap_reset_all(self) -> None:
        self._load_keymap_preset(DEFAULT_PRESET, "Default")

    def _on_keymap_load_clicked(self) -> None:
        path_str, _ = QFileDialog.getOpenFileName(
            self, "Load Shortcut Preset", "", "MDF Viewer Keymap (*.mvck);;All Files (*)"
        )
        if not path_str:
            return
        try:
            keymap, label = load_mvck(path_str)
        except KeymapValidationError as exc:
            QMessageBox.critical(self, "Load Shortcut Preset", str(exc))
            return
        self._load_keymap_preset(keymap, label)

    def _on_keymap_save_clicked(self) -> None:
        path_str, _ = QFileDialog.getSaveFileName(
            self, "Save Shortcut Preset As", "", "MDF Viewer Keymap (*.mvck);;All Files (*)"
        )
        if not path_str:
            return
        label = Path(path_str).stem
        try:
            save_mvck(path_str, self._keymap_working, label)
        except OSError as exc:
            QMessageBox.critical(self, "Save Shortcut Preset", f"Could not write '{path_str}':\n{exc}")
            return
        self._keymap_label_value = label
        self._refresh_keymap_status_label()


class _CursorColorSwatch(QPushButton):
    """Flat colored button that opens a color picker on click."""

    def __init__(self, color: QColor, tooltip: str = "Click to change color", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(20, 16)
        self.setFlat(True)
        self.setToolTip(tooltip)
        self.set_color(color)
        self.clicked.connect(self._pick_color)

    def set_color(self, color: QColor) -> None:
        self._color = color
        self.setStyleSheet(
            f"background-color: {color.name()};"
            "border: 1px solid #666;"
            "border-radius: 2px;"
        )

    @property
    def color(self) -> QColor:
        return self._color

    def rgb(self) -> tuple[int, int, int]:
        return (self._color.red(), self._color.green(), self._color.blue())

    def _pick_color(self) -> None:
        # Parent to the top-level window, not self — self carries a
        # `background-color` stylesheet (set_color(), above) that Qt's
        # stylesheet cascade would otherwise bleed into the dialog (#176).
        color = QColorDialog.getColor(self._color, self.window())
        if color.isValid():
            self.set_color(color)
