"""MainWindow — top-level window: menu bar, toolbar, and the splitter layout.

Layout (per CLAUDE.md):

    +-----------------------------------------------------------------+
    | Menu bar (File: Open / Exit)                                    |
    | Toolbar (Load File | Zoom to Fit | Cursor Toggle)               |
    +------------+------------------------+----------+---------------+
    | Signal     |                        | Active   | Signal Info / |
    | Browser /  | Plot Stripes Area      | Signals  | Properties    |
    | Meas. Info | (one or more stripes)  | Table    | (drawer)      |
    | (drawer)   |                        |          |               |
    +------------+------------------------+----------+---------------+

The Signal Browser/Measurement Info panel (left) and the Signal Info/
Properties panel (right) are each a `DockablePanel` (#98): pinned as a
docked column by default, or collapsible into a hover-reveal overlay.

This module only assembles widgets and exposes signals/slots; it contains no
data-loading or plotting logic.
"""

from __future__ import annotations

import logging
import math
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from PyQt6.QtCore import (
    QEvent,
    QSize,
    Qt,
    QTimer,
)
from PyQt6.QtGui import QAction, QCursor, QIcon, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QTabBar,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)


def _candidate_indices(candidate, measurement_aware: bool) -> tuple:
    """Unpack one `_classify_signal_name()` candidate into the trailing
    fields of a resolved-signal tuple (#106 M5 shared-helper extraction).

    `measurement_aware=False` candidates are plain `SignalMetadata` →
    `(group_index, channel_index)`. `measurement_aware=True` candidates
    are `(LoadedMeasurement, SignalMetadata)` pairs →
    `(group_index, channel_index, measurement)`.
    """
    if measurement_aware:
        measurement, meta = candidate
        return meta.group_index, meta.channel_index, measurement
    return candidate.group_index, candidate.channel_index


def _keybinding_to_list(binding) -> list:
    """A keymap_presets Keybinding (primary, secondary|None) -> the list
    QAction.setShortcuts()/QShortcut.setKeys() expect (#111) — an empty
    primary means "unbound", so it's dropped rather than passed through as
    an empty QKeySequence."""
    primary, secondary = binding
    seqs = [] if primary.isEmpty() else [primary]
    if secondary is not None and not secondary.isEmpty():
        seqs.append(secondary)
    return seqs


from mdf_viewer import __version__
from mdf_viewer.errors import LabelListParseError, MdfLoadError
from mdf_viewer.license.license_info import LicenseInfo
from mdf_viewer.license.license_manager import LicenseManager
from mdf_viewer.settings import Settings
from mdf_viewer.model.viewer_config import StripeConfig
from mdf_viewer.view.active_signals_table import ActiveSignalsTable
from mdf_viewer.view.dockable_panel import DockablePanel
from mdf_viewer.view.label_import_result_dialog import LabelImportResultDialog
from mdf_viewer.view.license_dialog import LicenseDialog
from mdf_viewer.view.measurement_info_box import MeasurementInfoBox
from mdf_viewer.view.plot_stripes_area import PlotStripesArea
from mdf_viewer.view.search_dialog import SearchDialog
from mdf_viewer.view.signal_browser import SignalBrowser
from mdf_viewer.view.keymap_presets import ACTION_IDS, DEFAULT_PRESET, resolve_keymap
from mdf_viewer.view.signal_info_box import SignalInfoBox
from mdf_viewer.view.status_history_dialog import StatusHistoryDialog
from mdf_viewer.view.status_message_history import StatusMessageHistory
from mdf_viewer.view import theme
from mdf_viewer.view.widgets import busy_cursor, make_splitter
from mdf_viewer.view.widgets.icons import _ICONS_DIR, _icon_color, _load_icon
from mdf_viewer.view.workspace_session_controller import WorkspaceSessionController

if TYPE_CHECKING:
    from mdf_viewer.controller.app_controller import AppController
    from mdf_viewer.plugin_api.loader import PluginLoadResult, PluginPackageInfo
    from mdf_viewer.plugin_api.registry import (
        DockWidgetRegistration,
        MenuActionRegistration,
        PluginRegistry,
        PreferencesPageRegistration,
        TabTypeRegistration,
    )
    from mdf_viewer.view_model.active_signal import ActiveSignal

logger = logging.getLogger("mdf_viewer.view.main_window")

_PANEL_W = 260         # left panel default width in pixels
_INFO_DRAWER_W = 260   # info/properties drawer default width in pixels
_MIN_REAL_TAB_WIDTH = 110  # px — REQ-PLOT-255


class _TabBar(QTabBar):
    """`QTabBar` enforcing a minimum width on every real tab (REQ-PLOT-255).

    A short tab name (e.g. "DTI") otherwise shrinks the whole tab down to
    barely more than its own close ("×") button, making the close control
    disproportionately easy to hit by accident instead of the tab itself
    (#140). The pinned "+" new-tab tab is exempt — identified by having no
    close button at all (`MainWindow` clears both button positions for it),
    it should stay compact like a button, not stretch to the same minimum.
    """

    def tabSizeHint(self, index: int) -> QSize:
        hint = super().tabSizeHint(index)
        has_close_button = (
            self.tabButton(index, QTabBar.ButtonPosition.LeftSide) is not None
            or self.tabButton(index, QTabBar.ButtonPosition.RightSide) is not None
        )
        if not has_close_button:
            return hint
        return QSize(max(hint.width(), _MIN_REAL_TAB_WIDTH), hint.height())



class _PluginPreferencesDialog(QDialog):
    """One tab per plugin that registered a preferences page (#159).

    No OK/Cancel/Apply (REQ-PLUGIN-432) — a plugin's page is responsible
    for persisting its own edits live, through its own `context.set_setting`
    calls; this dialog offers only Close.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Plugin Preferences")
        self.tabs = QTabWidget()
        layout = QVBoxLayout(self)
        layout.addWidget(self.tabs)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.accept)
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)


def _plugin_overview_row_label(pkg: "PluginPackageInfo") -> str:
    """Folder name always; declared metadata appended once known
    (REQ-PLUGIN-500/501). A multi-plugin "toolsuite" folder shows every
    active plugin's name, joined — version/description aren't shown in
    that case since it would be ambiguous which one they belong to."""
    if not pkg.metadata:
        return pkg.folder_name
    if len(pkg.metadata) == 1:
        meta = pkg.metadata[0]
        version = f" v{meta['version']}" if meta["version"] else ""
        return f"{pkg.folder_name} ({meta['name']}{version})"
    names = ", ".join(m["name"] for m in pkg.metadata)
    return f"{pkg.folder_name} ({names})"


class _PluginOverviewDialog(QDialog):
    """Lists every discovered plugin package with a checkbox to enable or
    disable it (#160).

    No OK/Cancel/Apply (REQ-PLUGIN-483) — toggling a checkbox acts and
    persists immediately, the same convention `_PluginPreferencesDialog`
    already established; this dialog offers only Close.

    Unlike `_PluginPreferencesDialog`'s per-plugin tabs (built once,
    cached, and reused across opens), this dialog's row list is fully
    rebuilt from a fresh `list_packages()` call every time it is opened
    (see `populate()`) — active/failed/enabled state can go stale between
    openings, and there is no per-row widget state worth preserving.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Plugin Overview")
        self._rows_layout = QVBoxLayout()
        self._rows_layout.addStretch()
        rows_container = QWidget()
        rows_container.setLayout(self._rows_layout)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(rows_container)

        layout = QVBoxLayout(self)
        layout.addWidget(scroll)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.accept)
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)

        self.checkboxes: dict[str, QCheckBox] = {}

    def populate(
        self, packages: list["PluginPackageInfo"], on_toggled: Callable[[str, bool], None],
    ) -> None:
        """Rebuild every row from *packages*. *on_toggled(folder_name,
        enabled)* fires when the user toggles a row's checkbox."""
        while self._rows_layout.count() > 1:  # leave the trailing stretch
            item = self._rows_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self.checkboxes.clear()

        for pkg in packages:
            row = QWidget()
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)

            checkbox = QCheckBox(_plugin_overview_row_label(pkg))
            checkbox.setChecked(pkg.enabled)
            # F6: default-argument capture, not a bare closure over the
            # loop variable — this exact mistake was a real one caught
            # during #150's first design draft.
            checkbox.toggled.connect(
                lambda checked, folder=pkg.folder_name: on_toggled(folder, checked)
            )
            row_layout.addWidget(checkbox)

            if pkg.failed:
                warning = QLabel("⚠")
                warning.setToolTip(pkg.failure_reason or "Failed to activate")
                row_layout.addWidget(warning)

            row_layout.addStretch()
            self._rows_layout.insertWidget(self._rows_layout.count() - 1, row)
            self.checkboxes[pkg.folder_name] = checkbox


_MEASUREMENT_FILE_FILTER = (
    "Measurement Files (*.mf4 *.mdf *.dat *.blf);;MDF Files (*.mf4 *.mdf *.dat);;"
    "Bus Recordings (*.blf);;All Files (*)"
)
_ALL_FILE_FILTER = (
    "All Supported Files (*.mf4 *.mdf *.dat *.blf *.dbc *.mvc);;"
    "MDF Files (*.mf4 *.mdf *.dat);;Bus Recordings (*.blf);;"
    "MDF Viewer Config (*.mvc);;All Files (*)"
)
_MVC_FILE_FILTER = "MDF Viewer Config (*.mvc);;All Files (*)"
_LAB_FILE_FILTER = "Label List (*.lab);;All Files (*)"
_GITHUB_URL = "https://github.com/andalf-74/MDF-Viewer"


class MainWindow(QMainWindow):
    """Assembles the menu bar, toolbar, and nested-splitter main layout."""

    def __init__(self) -> None:
        super().__init__()
        self._controller: AppController | None = None
        self._tab_factory: Callable[[PlotStripesArea, ActiveSignalsTable], None] | None = None
        # #86 — mirrors _tab_factory but for X-Axis Signal tabs; app.py
        # injects both the same way.
        self._xaxis_tab_factory: (
            Callable[[PlotStripesArea, ActiveSignalsTable, "ActiveSignal"], None] | None
        ) = None
        self._recent_provider: Callable[[], list[Path]] | None = None
        self._recent_actions: list[QAction] = []
        self._recent_sep: QAction | None = None
        self._license_info: LicenseInfo | None = None
        self._license_manager: LicenseManager | None = None
        self._settings: Settings | None = None
        # Preferences dialog tab-position memory (#169): session-only, not
        # persisted to Settings — a fresh dialog is built every open, so
        # this is what makes it reopen on the last-viewed tab.
        self._preferences_last_tab_index: int = 0
        self._plugins_menu: QMenu | None = None
        self._plugin_dialogs: dict["DockWidgetRegistration", QDialog] = {}
        # Shared "Plugin Preferences…" dialog (#159): one QTabWidget with
        # one tab per plugin, built lazily and reused across opens (like
        # _plugin_dialogs above), rather than one dialog per registration.
        self._plugin_preferences_dialog: "_PluginPreferencesDialog | None" = None
        self._plugin_preferences_tab_widgets: dict[str, QWidget] = {}
        # Shared "Plugin Overview" dialog (#160): built lazily, reused
        # across opens, but its row list is rebuilt fresh every time (see
        # _PluginOverviewDialog).
        self._plugin_overview_dialog: "_PluginOverviewDialog | None" = None
        # Populated from set_controller() and refreshed by _sync_plugin_ui()
        # after every Rescan/Reload (#150) — no longer a one-time snapshot.
        self._tab_types: list["TabTypeRegistration"] = []
        # plugin_name -> its docked-section container widget(s) currently
        # in signal_info_box's splitter (#150) — lets _sync_plugin_ui() add
        # only what's new and _teardown_plugin_ui() remove only one
        # plugin's own sections, instead of rebuilding every plugin's dock
        # widget from scratch on every Rescan/Reload.
        self._plugin_dock_widgets: dict[str, list[QWidget]] = {}
        # Rescan/Reload/active-name hooks (#150), supplied by app.py via
        # set_plugin_loader_hooks() against the real PluginLoader — None
        # (and the corresponding menu entries disabled) until wired.
        self._rescan_hook: Callable[[], "PluginLoadResult"] | None = None
        self._reload_plugin_hook: Callable[[str], bool] | None = None
        self._active_plugin_names_hook: Callable[[], list[str]] | None = None
        # Plugin Overview hooks (#160), supplied the same way as above.
        self._list_packages_hook: Callable[[], list["PluginPackageInfo"]] | None = None
        self._set_plugin_enabled_hook: Callable[[str, bool], "PluginLoadResult"] | None = None
        self._active_plugin_names_for_hook: Callable[[str], list[str]] | None = None
        self._plugin_state_present_hook: Callable[[], bool] | None = None  # #190
        # A page's presence here is the one place MainWindow distinguishes
        # a non-plot tab from a plot tab (which instead carries
        # .plot_area/.active_signals_table attributes, set by
        # _make_tab_page()) — AppController stays entirely unaware either
        # kind exists.
        self._tab_type_by_page: dict[QWidget, "TabTypeRegistration"] = {}
        # A plot-shaped page (still passes _is_plot_page()) that's actually
        # an X-Axis Signal tab (#86) — kept separate from _tab_type_by_page
        # deliberately, since that dict is structurally plugin-attributed
        # (see docs/architecture.md "X-Axis Signal Tabs (#86)"). Populated
        # by whatever creates/restores an xaxis tab; cleared on close since
        # a parked page (#130) is reused as an ordinary Plot tab next.
        self._xaxis_pages: set[QWidget] = set()
        # In-session status bar message history (#125) — view-owned, no
        # AppController/PluginContext involvement (REQ-STATUS-010/011).
        self._status_history = StatusMessageHistory()
        # Built lazily on first click (REQ-STATUS-020), reused/raised on
        # every later click while still open (REQ-STATUS-022).
        self._status_history_dialog: StatusHistoryDialog | None = None
        # Built lazily on first trigger, reused/raised on every later one
        # while still open, but its rows are always rebuilt fresh (#110,
        # REQ-SEARCH-010/013/014) — unlike _status_history_dialog above,
        # which never rebuilds content on re-trigger.
        self._search_dialog: SearchDialog | None = None
        self.setWindowTitle("MDF-Viewer — unregistered")
        self.setWindowIcon(QIcon(str(_ICONS_DIR / "app_icon.ico")))
        self.resize(1280, 800)
        self._build_actions()
        self._build_menu()
        self._build_toolbar()
        self._build_layout()
        self.statusBar()  # pre-create so its height is always reserved
        self._build_status_history_button()
        # Every callable below is a lambda that looks up the target method on
        # `self` at CALL time, not a bound method captured here at __init__
        # time — tests patch these via patch.object(window, "_method_name")
        # *after* construction, which only shadows the instance attribute;
        # a bound method captured up front would keep pointing at the
        # original unpatched function forever (confirmed the hard way: an
        # early draft passed `save_config_as=self._on_save_config_as`
        # directly, and a test patching `_on_save_config_as` away had no
        # effect, so the real QFileDialog.getSaveFileName ran and hung the
        # test process waiting for a dialog nothing could close).
        self._session = WorkspaceSessionController(
            parent=self,
            tab_widget=self._tab_widget,
            get_controller=lambda: self._controller,
            get_settings=lambda: self._settings,
            on_new_tab=lambda: self._on_new_tab(),
            resolve_and_confirm_snapshots=lambda snaps: self._resolve_and_confirm_snapshots(
                snaps, use_group_name=True
            ),
            capture_window_geometry=lambda: self._capture_window_geometry(),
            capture_splitter_sizes=lambda: self._capture_splitter_sizes(),
            apply_window_geometry=lambda g: self._apply_window_geometry(g),
            apply_splitter_sizes=lambda s: self._apply_splitter_sizes(s),
            tab_names=lambda: self._tab_names(),
            tab_page_splitter_sizes=lambda: self._tab_page_splitter_sizes(),
            save_config_as=lambda: self._on_save_config_as(),
            show_status=lambda msg, ms: self.show_status(msg, ms),
            clear_status=lambda: self.statusBar().clearMessage(),
            # #148 — pluggable tab types.
            is_plot_page=lambda page: self._is_plot_page(page),
            discard_non_plot_page=lambda page: self._discard_non_plot_page(page),
            find_tab_type=lambda type_id: self._find_tab_type(type_id),
            create_non_plot_tab=lambda registration, title: self._create_non_plot_tab(
                registration, title
            ),
            tab_specs=lambda: self._capture_tab_specs(),
            # #86 — X-Axis Signal tabs.
            create_xaxis_tab=lambda axis_signal: self._on_new_xaxis_tab(axis_signal),
            # #199 — bus recordings in a restored session.
            prepare_bus_recordings=lambda items: self._prepare_saved_bus_recordings(items),
        )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def set_controller(self, controller: AppController) -> None:
        """Wire the controller after it has been constructed with this window's views."""
        self._controller = controller
        controller.set_cursor_mode_callback(self._on_cursor_mode_changed)
        self.signal_browser.add_signals_requested.connect(self._on_add_signals)
        self.signal_browser.names_copied.connect(self._on_names_copied)
        self.measurement_info_box.primary_change_requested.connect(
            controller.set_primary_measurement
        )
        self.measurement_info_box.rename_requested.connect(controller.rename_measurement)
        self.measurement_info_box.replace_requested.connect(self._replace_single_measurement)
        self.measurement_info_box.close_requested.connect(
            self._on_close_measurement_requested
        )
        self._wire_tab_view(self.plot_area, self.active_signals_table)
        self.signal_info_box.display_mode_requested.connect(
            controller.on_display_mode_requested
        )
        self.signal_info_box.marker_shape_requested.connect(
            controller.on_marker_shape_requested
        )
        self.signal_info_box.line_width_requested.connect(
            controller.on_line_width_requested
        )
        self.signal_info_box.line_style_requested.connect(
            controller.on_line_style_requested
        )
        self.signal_info_box.enum_table_requested.connect(
            controller.on_enum_table_requested
        )
        self.signal_info_box.enum_cursor_requested.connect(
            controller.on_enum_cursor_requested
        )
        self.signal_info_box.enum_yaxis_requested.connect(
            controller.on_enum_yaxis_requested
        )
        self._sync_plugin_ui()

    def _sync_plugin_ui(self) -> None:
        """Refresh the Plugins menu, its dock sections, and the tab-type
        list from the plugin registry's *current* contents (#150).

        Called once from set_controller() and again after every
        Rescan/Reload completes — registrations can change while the
        application is already running now, unlike when this was a
        one-shot build (REQ-PLUGIN-200/390). A no-op if the controller
        isn't wired yet — set_plugin_loader_hooks() may run before
        set_controller() does, depending on app.py's construction order.
        """
        if self._controller is None:
            return
        registry = self._controller.plugin_registry
        self._rebuild_plugins_menu(registry)
        self._sync_plugin_dock_sections(registry)
        self._tab_types = list(registry.tab_types)

    def _sync_plugin_dock_sections(self, registry: "PluginRegistry") -> None:
        """Add a docked section for any plugin not yet tracked in
        self._plugin_dock_widgets (#73, #150).

        Deliberately add-only: an already-active plugin's section(s) are
        left completely untouched here, never rebuilt from scratch, so
        in-widget state (typed text, scroll position, ...) survives a
        Rescan/Reload of some *other* plugin. A reloaded plugin's own
        stale section(s), if any, are removed first by
        _teardown_plugin_ui() — by the time this runs, its plugin_name key
        is already gone from _plugin_dock_widgets, so it's treated as new.
        """
        for dock_reg in registry.dock_widgets:
            if dock_reg.mode != "docked":
                continue
            if dock_reg.plugin_name in self._plugin_dock_widgets:
                continue
            widget = dock_reg.build()
            if widget is None:
                continue
            section = self.signal_info_box.add_plugin_section(dock_reg.title, widget)
            self._plugin_dock_widgets.setdefault(dock_reg.plugin_name, []).append(section)

    def _rebuild_plugins_menu(self, registry: "PluginRegistry") -> None:
        """(Re)build the Plugins menu from *registry*'s current contents and
        the Rescan/Reload hooks (#73, #150).

        Always created now (REQ-PLUGIN-391) — Rescan must be reachable
        even with zero plugins active (e.g. bootstrapping from an empty
        plugins/ folder), reversing the original "hidden when empty" rule
        (formerly REQ-PLUGIN-211). Fully torn down and rebuilt every time:
        unlike dock sections and dialogs (handled separately, see
        _sync_plugin_dock_sections and _teardown_plugin_ui), no live
        widget survives across a menu rebuild — QActions are stateless,
        so there's nothing to preserve.
        """
        if self._plugins_menu is not None:
            self.menuBar().removeAction(self._plugins_menu.menuAction())
            self._plugins_menu.deleteLater()
            self._plugins_menu = None

        self._plugins_menu = QMenu("&Plugins", self)

        rescan_action = QAction("Rescan Plugins", self)
        rescan_action.setEnabled(self._rescan_hook is not None)
        rescan_action.triggered.connect(self._on_rescan_plugins)
        self._plugins_menu.addAction(rescan_action)

        overview_action = QAction("Plugin Overview…", self)
        overview_action.setEnabled(self._list_packages_hook is not None)
        overview_action.triggered.connect(self._on_plugin_overview)
        self._plugins_menu.addAction(overview_action)

        reload_menu = QMenu("Reload Plugin", self._plugins_menu)
        active_names = self._active_plugin_names_hook() if self._active_plugin_names_hook else []
        reload_menu.setEnabled(bool(active_names))
        for name in active_names:
            action = QAction(name, self)
            action.triggered.connect(lambda checked, n=name: self._on_reload_plugin(n))
            reload_menu.addAction(action)
        self._plugins_menu.addMenu(reload_menu)

        preferences_action = QAction("Plugin Preferences…", self)
        preferences_action.setEnabled(bool(registry.preferences_pages))
        preferences_action.triggered.connect(
            lambda checked, r=registry: self._on_plugin_preferences(r)
        )
        self._plugins_menu.addAction(preferences_action)

        self._plugins_menu.addSeparator()

        has_dialog_widget = any(d.mode == "dialog" for d in registry.dock_widgets)
        for action_reg in registry.menu_actions:
            action = QAction(action_reg.label, self)
            action.triggered.connect(lambda checked, r=action_reg: self._on_plugin_menu_action(r))
            self._plugins_menu.addAction(action)

        if registry.menu_actions and has_dialog_widget:
            self._plugins_menu.addSeparator()

        for dock_reg in registry.dock_widgets:
            if dock_reg.mode != "dialog":
                continue
            action = QAction(f"{dock_reg.title}…", self)
            action.triggered.connect(lambda checked, r=dock_reg: self._on_plugin_dialog_action(r))
            self._plugins_menu.addAction(action)

        self.menuBar().insertMenu(self._help_menu.menuAction(), self._plugins_menu)

    def _on_rescan_plugins(self) -> None:
        """Re-scan the plugins directory on demand (#150). No-op with a
        clear disabled action (see _rebuild_plugins_menu) if no loader is
        wired — this handler should never actually fire without a hook."""
        if self._rescan_hook is None:
            return
        result = self._rescan_hook()
        self._sync_plugin_ui()
        if result.loaded or result.failed:
            # log=False: plugin_api/loader.py already logs each plugin's
            # own activation/error independently (#166).
            self.show_status(
                f"Rescan: loaded {len(result.loaded)}, failed {len(result.failed)}", 5000, log=False,
            )
        else:
            self.show_status("Rescan: nothing new", 5000, log=False)

    def _on_plugin_overview(self) -> None:
        """Open the "Plugin Overview" dialog (#160): every discovered
        plugin package with a checkbox to enable/disable it. No-op with a
        clear disabled action (see _rebuild_plugins_menu) if no loader is
        wired — this handler should never actually fire without a hook."""
        if self._list_packages_hook is None:
            return
        if self._plugin_overview_dialog is None:
            self._plugin_overview_dialog = _PluginOverviewDialog(self)
        self._plugin_overview_dialog.populate(
            self._list_packages_hook(), self._on_plugin_overview_toggled,
        )
        self._plugin_overview_dialog.exec()

    def _on_plugin_overview_toggled(self, folder_name: str, enabled: bool) -> None:
        """Enable/disable one plugin package immediately (#160).

        Disabling queries the loader's *live* active-plugin-names for this
        folder right now, via active_plugin_names_for_hook — never the
        PluginPackageInfo the Overview dialog was populated with, which
        can be stale by the time a checkbox is toggled (the F4 finding
        from the architecture review). Each of those live names is torn
        down first, matching _on_reload_plugin's existing ordering (no
        live widget still pointing at a plugin mid-stop()).

        Always ends by refreshing the whole Overview dialog from a fresh
        list_packages() call, rather than hand-patching the one checkbox
        just toggled: a checkbox that re-enables a still-broken plugin
        genuinely does persist as enabled (matching how a freshly
        discovered broken plugin already shows checked + a failure
        indicator, REQ-PLUGIN-490) — the loader keeps retrying it on every
        future Rescan/restart, the same "never permanently remembered as
        broken" policy REQ-PLUGIN-360 already established. An earlier
        version of this handler instead reverted the checkbox to unchecked
        on a failed enable without touching the persisted setting, which
        left the dialog showing unchecked while settings.json still said
        enabled — a real, live-tested bug (the mismatch survived a
        restart, silently reappearing as checked). Always re-deriving the
        dialog from the backend's actual state makes that whole class of
        drift impossible rather than chasing it case by case.
        """
        if self._set_plugin_enabled_hook is None:
            return

        if not enabled:
            live_names = (
                self._active_plugin_names_for_hook(folder_name)
                if self._active_plugin_names_for_hook is not None
                else []
            )
            for name in live_names:
                self._teardown_plugin_ui(name)
            self._set_plugin_enabled_hook(folder_name, False)
        else:
            result = self._set_plugin_enabled_hook(folder_name, True)
            live_names = (
                self._active_plugin_names_for_hook(folder_name)
                if self._active_plugin_names_for_hook is not None
                else []
            )
            if not live_names:
                reason = ", ".join(result.failed) if result.failed else "activation failed"
                # log=False: plugin_api/loader.py already logs the
                # activation failure independently (#166).
                self.show_status(
                    f"'{folder_name}' is enabled but failed to activate — {reason}", 5000,
                    log=False,
                )

        self._sync_plugin_ui()
        if self._plugin_overview_dialog is not None and self._list_packages_hook is not None:
            self._plugin_overview_dialog.populate(
                self._list_packages_hook(), self._on_plugin_overview_toggled,
            )

    def _on_reload_plugin(self, name: str) -> None:
        """Reload one already-active plugin by name (#150).

        Sequencing is deliberate: _teardown_plugin_ui() first (no live
        widget still pointing at a plugin mid-stop()), then the reload
        hook itself (stop -> purge caches -> re-import -> reactivate), then
        _sync_plugin_ui() (the registry only reflects the new state once
        the hook returns).
        """
        if self._reload_plugin_hook is None:
            return
        self._teardown_plugin_ui(name)
        ok = self._reload_plugin_hook(name)
        self._sync_plugin_ui()
        # log=False on both: plugin_api/loader.py already logs the
        # deactivate/reactivate outcome independently (#166).
        if ok:
            self.show_status(f"Reloaded '{name}'.", 5000, log=False)
        else:
            self.show_status(f"Reload of '{name}' failed — see log for detail.", 5000, log=False)

    def _teardown_plugin_ui(self, plugin_name: str) -> None:
        """Remove every currently-visible trace of *plugin_name*'s
        contributed UI (#150): its docked section(s), any open dialog it
        registered, and any open tab created from one of its tab types.

        Called before deactivating/reloading a plugin so no live widget is
        left pointing at a plugin mid-teardown — matching the #120
        postmortem's rule that a removed-but-not-deleteLater()'d Qt object
        can crash the app much later.
        """
        for section in self._plugin_dock_widgets.pop(plugin_name, []):
            self.signal_info_box.remove_plugin_section(section)

        for registration in list(self._plugin_dialogs):
            if registration.plugin_name == plugin_name:
                dialog = self._plugin_dialogs.pop(registration)
                dialog.close()
                dialog.deleteLater()

        # Evict this plugin's preferences tab (#159), if it was ever built —
        # unconditional, the same as the dialog-mode teardown above, not
        # gated on the shared dialog currently being visible.
        preferences_widget = self._plugin_preferences_tab_widgets.pop(plugin_name, None)
        if preferences_widget is not None and self._plugin_preferences_dialog is not None:
            index = self._plugin_preferences_dialog.tabs.indexOf(preferences_widget)
            if index != -1:
                self._plugin_preferences_dialog.tabs.removeTab(index)
            preferences_widget.deleteLater()

        # Top-down: removeTab() shifts every higher index down, so closing
        # from the highest index to the lowest never invalidates an index
        # still to be visited (a naive ascending pass would corrupt every
        # close after the first).
        for index in reversed(range(self._tab_widget.count())):
            page = self._tab_widget.widget(index)
            registration = self._tab_type_by_page.get(page)
            if registration is not None and registration.plugin_name == plugin_name:
                self._on_tab_close_requested(index)

    def _on_plugin_menu_action(self, registration: "MenuActionRegistration") -> None:
        if not registration.invoke():
            # log=False: MenuActionRegistration.invoke() already logs the
            # exception itself (#166).
            self.show_status(
                f"Plugin action '{registration.label}' failed — see log for detail.", 5000,
                log=False,
            )

    def _on_plugin_dialog_action(self, registration: "DockWidgetRegistration") -> None:
        """Show *registration*'s dialog, building it lazily on first open and
        reusing the same instance afterward — rebuilding on every open would
        silently discard whatever plugin-owned state the widget holds (#73)."""
        dialog = self._plugin_dialogs.get(registration)
        if dialog is None:
            widget = registration.build()
            if widget is None:
                return
            dialog = QDialog(self)
            dialog.setWindowTitle(registration.title)
            layout = QVBoxLayout(dialog)
            layout.addWidget(widget)
            self._plugin_dialogs[registration] = dialog
        dialog.exec()

    def _on_plugin_preferences(self, registry: "PluginRegistry") -> None:
        """Open the shared "Plugin Preferences…" dialog (#159).

        The dialog instance and each plugin's built tab widget are both
        cached across opens (REQ-PLUGIN-433) — only a plugin not yet
        represented in `self._plugin_preferences_tab_widgets` gets a fresh
        `.build()` call, mirroring `_on_plugin_dialog_action`'s lazy-build
        pattern. Safe to rely on nothing changing mid-dialog because
        `.exec()` below is modal — Rescan/Reload cannot run while this
        dialog is open, so `_teardown_plugin_ui` never has to fight a
        concurrent tab insertion here.
        """
        if self._plugin_preferences_dialog is None:
            self._plugin_preferences_dialog = _PluginPreferencesDialog(self)

        for page_reg in registry.preferences_pages:
            if page_reg.plugin_name in self._plugin_preferences_tab_widgets:
                continue
            widget = page_reg.build()
            if widget is None:
                continue
            self._plugin_preferences_dialog.tabs.addTab(widget, page_reg.title)
            self._plugin_preferences_tab_widgets[page_reg.plugin_name] = widget

        self._plugin_preferences_dialog.exec()

    def _wire_tab_view(
        self, plot_area: PlotStripesArea, active_signals_table: ActiveSignalsTable
    ) -> None:
        """Connect one tab's plot area + Active Signals Table to the controller.

        Called once per tab: from set_controller() for the first tab, and
        from _on_new_tab() for every tab created afterward (#99). The
        Signal Browser and Signal Info/Properties drawer are shared, single
        instances wired once in set_controller() instead — they aren't
        duplicated per tab.
        """
        controller = self._controller
        # Each tab gets its own ActiveSignalsTable instance, so a freshly
        # created one needs the current keymap pushed in explicitly (#111)
        # rather than inheriting whatever the last apply_keymap() call set —
        # there's no shared state between per-tab AST instances.
        active_signals_table.set_keymap(
            self._settings.keymap if self._settings else {},
            self._settings.keymap_preset_label if self._settings else "Custom",
        )
        # Same for the global Unit column setting (#196, REQ-PLOT-346).
        active_signals_table.set_unit_column_visible(
            self._settings.ast_unit_column_visible if self._settings else False
        )
        plot_area.signals_dropped_on_stripe.connect(self._on_add_signals_to_stripe)
        plot_area.active_signals_dropped_on_stripe.connect(
            self._on_active_signals_dropped_to_stripe
        )
        plot_area.file_dropped.connect(self._on_file_dropped)
        plot_area.delete_stripe_requested.connect(self._on_delete_stripe_requested)
        plot_area.synchronize_toggled.connect(self._on_sync_button_clicked)
        active_signals_table.signals_dropped_on_stripe.connect(self._on_add_signals_to_stripe)
        active_signals_table.remove_requested.connect(controller.remove_signals)
        active_signals_table.remove_all_requested.connect(controller.remove_all)
        active_signals_table.selection_changed.connect(
            controller.set_selected_signal
        )
        active_signals_table.multi_selection_active.connect(
            controller.on_multi_selection
        )
        active_signals_table.multi_selection_changed.connect(
            controller.set_multi_selected
        )
        active_signals_table.color_change_requested.connect(
            controller.recolor_signals
        )
        active_signals_table.step_mode_set_requested.connect(
            controller.set_step_modes
        )
        active_signals_table.visibility_toggle_requested.connect(
            controller.toggle_signal_visibility
        )
        active_signals_table.order_changed.connect(controller.reorder_signals)
        plot_area.y_grid_toggled.connect(controller.on_y_grid_toggled)
        plot_area.signal_clicked.connect(active_signals_table.select_signal)
        active_signals_table.configure_display_names_requested.connect(
            self._on_configure_display_names
        )
        active_signals_table.shorten_names_toggled.connect(
            self._on_shorten_names_toggled
        )
        active_signals_table.unit_column_toggled.connect(
            self._on_unit_column_toggled
        )
        active_signals_table.merge_y_axis_requested.connect(
            self._on_merge_y_axis_requested
        )
        active_signals_table.sync_y_axis_requested.connect(
            self._on_sync_y_axis_requested
        )
        active_signals_table.ungroup_y_axis_requested.connect(
            controller.on_ungroup_y_axis_requested
        )
        active_signals_table.y_autozoom_requested.connect(
            controller.on_y_autozoom_requested
        )
        active_signals_table.search_requested.connect(self._on_ast_search_requested)
        active_signals_table.names_copied.connect(self._on_names_copied)
        active_signals_table.move_to_stripe_requested.connect(
            controller.move_signals_to_stripe
        )
        active_signals_table.move_to_new_stripe_requested.connect(
            controller.move_signals_to_new_stripe
        )
        active_signals_table.promote_to_xaxis_tab_requested.connect(
            self._on_promote_to_xaxis_tab
        )
        active_signals_table.set_stripe_providers(
            controller.get_stripes, controller.get_stripe_for_signal
        )

        # Per-stripe Active Signals Table segments (#100): react to stripe
        # lifecycle, plus a bootstrap for the stripe(s) PlotStripesArea.
        # __init__ already created — and already fired stripe_created for —
        # before this connection existed.
        plot_area.stripe_created.connect(active_signals_table.add_stripe_segment)
        plot_area.stripe_deleted.connect(active_signals_table.remove_stripe_segment)
        for stripe in plot_area.get_stripes():
            active_signals_table.add_stripe_segment(stripe)
        # The bootstrapped segment(s) above start with whatever arbitrary
        # size Qt's QSplitter.addWidget() gave them — push the stripe(s)'
        # real sizes now so they match immediately (REQ-PLOT-274), the same
        # way stripe_sizes_changed keeps later-created segments matching.
        active_signals_table.set_segment_sizes(plot_area.get_stripe_sizes())

        # Bidirectional stripe/segment divider sync (REQ-PLOT-274): dragging
        # either splitter's handle resizes the other in lockstep.
        plot_area.stripe_sizes_changed.connect(active_signals_table.set_segment_sizes)
        active_signals_table.segment_sizes_changed.connect(plot_area.set_stripe_sizes)

        # Clicking inside a segment activates its stripe (REQ-PLOT-278),
        # mirroring PlotStripe's own "click anywhere inside it" rule.
        active_signals_table.segment_activated.connect(plot_area.set_active_stripe)

    def set_tab_factory(
        self, factory: Callable[[PlotStripesArea, ActiveSignalsTable], None]
    ) -> None:
        """Supply the callback that builds a new tab's controller-side stack (#99).

        app.py injects this — it calls controller.create_tab() and builds
        the tab's CursorController/ZoomController, mirroring what already
        happens once at startup for the first tab.
        """
        self._tab_factory = factory

    def set_xaxis_tab_factory(
        self,
        factory: Callable[[PlotStripesArea, ActiveSignalsTable, "ActiveSignal"], None],
    ) -> None:
        """Supply the callback that builds a new X-Axis Signal tab's
        controller-side stack (#86) — mirrors set_tab_factory(), calling
        controller.create_xaxis_tab() instead of create_tab().
        """
        self._xaxis_tab_factory = factory

    def show_status(self, message: str, timeout_ms: int = 3000, *, log: bool = True) -> None:
        """Show a transient status bar message, recording it into history.

        *log* controls whether the message is also written to the
        application log at INFO level (REQ-STATUS-014) — routine,
        high-frequency guard messages pass ``log=False`` to match
        `docs/requirements/logging.md`'s existing exclusion of those from
        the log file. Every message is recorded into the in-session
        history (REQ-STATUS-010) regardless of *log*.
        """
        self.statusBar().showMessage(message, timeout_ms)
        entry = self._status_history.record(message)
        if log:
            logger.info(message)
        if self._status_history_dialog is not None:
            # Appended regardless of the dialog's current visibility, not
            # only while it's shown (REQ-STATUS-023) — otherwise reopening
            # a dialog the user had merely closed (still cached, per
            # REQ-STATUS-022) would show stale content missing whatever was
            # recorded while it was hidden.
            self._status_history_dialog.append_entry(entry)

    def _on_names_copied(self, count: int) -> None:
        """SignalBrowser/ActiveSignalsTable both emit names_copied(count)
        after writing to the clipboard themselves (#163) — this only
        surfaces the status message."""
        noun = "name" if count == 1 else "names"
        self.show_status(f"{count} signal {noun} copied to clipboard.")

    def _build_status_history_button(self) -> None:
        """Always-visible left-side status bar button opening the Status
        Message History dialog (REQ-STATUS-020)."""
        button = QPushButton()
        button.setObjectName("status_history_button")
        button.setIcon(_load_icon("status_log"))
        button.setIconSize(QSize(16, 16))
        button.setFlat(True)
        button.setFixedSize(24, 20)
        button.setToolTip("Status Message History")
        button.clicked.connect(self._on_show_status_history)
        self.statusBar().addWidget(button)

    def _on_show_status_history(self) -> None:
        """Open the Status Message History dialog, or raise it to the front
        if it's already open (REQ-STATUS-021/022)."""
        if self._status_history_dialog is None:
            self._status_history_dialog = StatusHistoryDialog(self._status_history, parent=self)
        dialog = self._status_history_dialog
        if dialog.isVisible():
            dialog.raise_()
            dialog.activateWindow()
        else:
            dialog.show()

    def _ensure_search_dialog(self) -> SearchDialog:
        if self._search_dialog is None:
            self._search_dialog = SearchDialog(parent=self)
            self._search_dialog.search_clicked.connect(self._on_search_dialog_search_clicked)
        return self._search_dialog

    def _open_search_dialog(self, prefill: dict | None = None) -> None:
        """Open the Search dialog, or raise it if already open — but always
        rebuild its rows fresh (#110, REQ-SEARCH-010/013/014), unlike
        _on_show_status_history's raise-only shortcut above."""
        if self._controller is None:
            return
        dialog = self._ensure_search_dialog()
        self._controller.search_reset()
        dialog.set_rows(
            self._controller.active_signals,
            prefill,
            tab_name=self._current_tab_name(),
            name_for=self._controller.format_display_name,
        )
        if dialog.isVisible():
            dialog.raise_()
            dialog.activateWindow()
        else:
            dialog.show()

    def _current_tab_name(self) -> str:
        return self._tab_widget.tabText(self._tab_widget.currentIndex())

    def _refresh_search_dialog_for_tab_switch(self) -> None:
        """When the active tab changes while the Search dialog is open,
        rebuild its rows for the newly active tab (#110, REQ-SEARCH-017/018)
        — by manual switch, Ctrl+Tab, Qt's own reindexing after the tab it
        was searching in gets closed, or a tab-creation action (New Tab /
        Duplicate Tab / Copy Signals to New Tab) auto-focusing its new tab,
        all arrive here via _on_tab_changed. An earlier version excluded
        tab-creation's auto-focus specifically because Duplicate Tab copies
        the exact same signal names, silently retargeting an in-progress
        search onto the duplicate — but direct user feedback after
        live-testing that exclusion found the resulting silence itself
        confusing (the label not matching what's now on screen), and
        reversed the decision: every tab-focus change refreshes uniformly,
        with no special-casing by cause.

        Old rows are matched to the new tab's signals by raw channel name,
        carrying forward a match's operator/value; an unmatched old row is
        dropped, and each of the new tab's signals with no match gets a
        blank row — direct user feedback after live-testing found the
        original "stays pinned to the tab it was opened on" design
        confusing (a Search click would silently succeed off-screen)."""
        if self._controller is None or self._search_dialog is None:
            return
        if not self._search_dialog.isVisible():
            return
        old_by_name = self._search_dialog.current_criteria_by_name()
        new_signals = self._controller.active_signals
        prefill = {
            signal: old_by_name[signal.metadata.name]
            for signal in new_signals
            if signal.metadata.name in old_by_name
        }
        self._controller.search_reset()
        self._search_dialog.set_rows(
            new_signals,
            prefill,
            tab_name=self._current_tab_name(),
            name_for=self._controller.format_display_name,
        )

    def _on_show_search(self) -> None:
        """Edit → Search… (Ctrl+F): opens the Search dialog blank (REQ-SEARCH-010)."""
        self._open_search_dialog()

    def _on_ast_search_requested(self, selected: list) -> None:
        """AST context-menu "Search…": opens the Search dialog pre-filled
        with the selected signal(s)' current Cursor 1 value (REQ-SEARCH-013)."""
        if self._controller is None:
            return
        # An invalid (NaN) Cursor 1 value pre-fills nothing, like no value (#199).
        prefill = {
            signal: value
            for signal in selected
            if (value := self._controller.cursor1_value_for(signal)) is not None
            and not math.isnan(value)
        }
        self._open_search_dialog(prefill)

    def _on_search_dialog_search_clicked(self, rows: list) -> None:
        if self._controller is None:
            return
        match = self._controller.search_execute(rows)
        if match is None:
            self._search_dialog.show_no_match()

    def set_plugin_loader_hooks(
        self,
        rescan: Callable[[], "PluginLoadResult"],
        reload_plugin: Callable[[str], bool],
        active_plugin_names: Callable[[], list[str]],
        list_packages: Callable[[], list["PluginPackageInfo"]] | None = None,
        set_plugin_enabled: Callable[[str, bool], "PluginLoadResult"] | None = None,
        active_plugin_names_for: Callable[[str], list[str]] | None = None,
        *,
        collect_plugin_state: "Callable[[], tuple] | None" = None,
        restore_plugin_state: "Callable[[tuple], list[str]] | None" = None,
        plugin_state_present: Callable[[], bool] | None = None,
    ) -> None:
        """Supply the callables that drive Rescan/Reload against the real
        PluginLoader (#150) — app.py injects these, mirroring
        set_tab_factory()/set_recent_files_provider()'s callback-injection
        idiom. PluginLoader itself is never imported by view/.

        The three Plugin Overview hooks (#160) are optional/keyword-only so
        this stays backward compatible with any caller still using only the
        original three.
        """
        self._rescan_hook = rescan
        self._reload_plugin_hook = reload_plugin
        self._active_plugin_names_hook = active_plugin_names
        self._list_packages_hook = list_packages
        self._set_plugin_enabled_hook = set_plugin_enabled
        self._active_plugin_names_for_hook = active_plugin_names_for
        # #190 — plugin workspace state (PluginWorkspaceState).
        self._plugin_state_present_hook = plugin_state_present
        if collect_plugin_state is not None and restore_plugin_state is not None:
            self._session.set_plugin_state_hooks(collect_plugin_state, restore_plugin_state)
        self._sync_plugin_ui()

    def set_recent_files_provider(
        self, provider: Callable[[], list[Path]]
    ) -> None:
        """Supply a callable that returns the current recent files list."""
        self._recent_provider = provider

    def set_license(
        self, info: LicenseInfo | None, manager: LicenseManager | None = None
    ) -> None:
        """Apply license state to title bar and Help menu."""
        self._license_info = info
        self._license_manager = manager
        if info is not None:
            self.setWindowTitle("MDF-Viewer")
            self._license_action.setText("View/Change License Key…")
        else:
            self.setWindowTitle("MDF-Viewer — unregistered")
            self._license_action.setText("Enter License Key…")

    def set_settings(self, settings: Settings) -> None:
        """Store the Settings instance (needed by Preferences dialog)."""
        self._settings = settings

    def _rebindable_qt_objects(self) -> dict:
        """action_id -> QAction|QShortcut for the actions MainWindow owns
        directly (#111). The remaining keyPressEvent-based action ids
        (Active Signals Table, Signal Browser) are pushed via their own
        set_keymap() calls, wired alongside this one from app.py."""
        return {
            "open_file": self._load_action,
            "search": self._search_action,
            "zoom_to_fit": self._zoom_fit_action,
            "zoom_y_to_view": self._zoom_y_action,
            "swimlanes": self._swimlanes_action,
            "zoom_to_cursors": self._zoom_cursors_action,
            "cursor_toggle": self._cursor_action,
            "undo": self._undo_action,
            "redo": self._redo_action,
            "save_workspace": self._save_config_action,
            "save_workspace_as": self._save_config_as_action,
            "sync_measurements": self._sync_measurements_action,
            "exit": self._exit_action,
            "preferences": self._preferences_action,
            "cursor1_toggle": self._cursor1_shortcut,
            "cursor2_toggle": self._cursor2_shortcut,
            "cursor_step_left": self._cursor_left_shortcut,
            "cursor_step_right": self._cursor_right_shortcut,
            "new_tab": self._new_tab_action,
            "new_stripe": self._new_stripe_action,
            "next_tab": self._next_tab_shortcut,
            "prev_tab": self._prev_tab_shortcut,
        }

    def apply_keymap(self, mapping: dict, preset_label: str = "Custom") -> None:
        """Push a keymap (#111, REQ-KEYS-062) onto every QAction/QShortcut
        this window owns directly, and every tab's Active Signals Table's
        keyPressEvent-based bindings. *mapping* is the same plain
        `{action_id: {"primary": str, "secondary": str | None}}` shape
        `Settings.keymap` stores — need not cover every action id, a
        missing one falls back to `DEFAULT_PRESET`'s value. *preset_label*
        is `Settings.keymap_preset_label`; when it names a built-in preset,
        the live preset always wins over *mapping* (#167 —
        `keymap_presets.resolve_keymap()`), so a shipped default change
        reaches a user who never customized anything without requiring a
        manual Reset. The Signal Browser's Ctrl+C (like the AST's) is
        deliberately not rebindable — see `keymap_presets.py`'s module
        docstring."""
        resolved = resolve_keymap(mapping, preset_label)
        for action_id, obj in self._rebindable_qt_objects().items():
            seqs = _keybinding_to_list(resolved[action_id])
            if isinstance(obj, QShortcut):
                obj.setKeys(seqs)
            else:
                obj.setShortcuts(seqs)
        for table in self._all_active_signals_tables():
            table.set_keymap(mapping, preset_label)

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_actions(self) -> None:
        self._load_action = QAction(_load_icon("open_file"), "Open…", self)
        self._load_action.setShortcuts(_keybinding_to_list(DEFAULT_PRESET["open_file"]))
        self._load_action.setToolTip("Open File (Ctrl+O)")
        self._load_action.triggered.connect(self._on_load_file)

        self._apply_config_action = QAction("Apply Config…", self)
        self._apply_config_action.setToolTip(
            "Apply a saved workspace's tabs/stripes/signals onto the "
            "currently loaded measurement(s), without opening its file(s)"
        )
        self._apply_config_action.triggered.connect(self._on_apply_config)

        self._new_tab_action = QAction("New Tab", self)
        self._new_tab_action.setShortcuts(_keybinding_to_list(DEFAULT_PRESET["new_tab"]))
        self._new_tab_action.triggered.connect(self._on_new_tab_requested)

        self._new_stripe_action = QAction("New Stripe", self)
        self._new_stripe_action.setShortcuts(_keybinding_to_list(DEFAULT_PRESET["new_stripe"]))
        self._new_stripe_action.triggered.connect(self._on_new_stripe)

        self._zoom_fit_action = QAction(
            _load_icon("zoom_to_fit"), "Zoom to Fit", self
        )
        self._zoom_fit_action.setShortcuts(_keybinding_to_list(DEFAULT_PRESET["zoom_to_fit"]))
        self._zoom_fit_action.setToolTip(
            "Zoom to fit all active signals, every stripe (Ctrl+0 / F)"
        )
        self._zoom_fit_action.triggered.connect(self._on_zoom_to_fit)

        self._zoom_y_action = QAction(
            _load_icon("zoom_y_to_fit"), "Zoom Y to View", self
        )
        self._zoom_y_action.setShortcuts(_keybinding_to_list(DEFAULT_PRESET["zoom_y_to_view"]))
        self._zoom_y_action.setToolTip(
            "Zoom Y axes to current X span, selected stripe only (Y)"
        )
        self._zoom_y_action.triggered.connect(self._on_zoom_y_to_view)

        self._swimlanes_action = QAction(
            _load_icon("swimlanes"), "Swimlanes", self
        )
        self._swimlanes_action.setShortcuts(_keybinding_to_list(DEFAULT_PRESET["swimlanes"]))
        self._swimlanes_action.setToolTip("Arrange signals in swimlanes (B)")
        self._swimlanes_action.triggered.connect(self._on_swimlanes)

        self._zoom_cursors_action = QAction(
            _load_icon("zoom_to_cursors"), "Zoom to Cursors", self
        )
        self._zoom_cursors_action.setShortcuts(_keybinding_to_list(DEFAULT_PRESET["zoom_to_cursors"]))
        self._zoom_cursors_action.setToolTip("Zoom X to cursor range (C)")
        self._zoom_cursors_action.setEnabled(False)
        self._zoom_cursors_action.triggered.connect(self._on_zoom_to_cursors)

        self._cursor_action = QAction(_load_icon("cursors"), "Cursors", self)
        self._cursor_action.setShortcuts(_keybinding_to_list(DEFAULT_PRESET["cursor_toggle"]))
        self._cursor_action.setToolTip("Toggle cursors (off → 1 → 2 → off)")
        self._cursor_action.triggered.connect(self._on_cursor_toggle)

        self._cursor1_shortcut = QShortcut(self)
        self._cursor1_shortcut.setKeys(_keybinding_to_list(DEFAULT_PRESET["cursor1_toggle"]))
        self._cursor1_shortcut.activated.connect(self._on_cursor1)
        self._cursor2_shortcut = QShortcut(self)
        self._cursor2_shortcut.setKeys(_keybinding_to_list(DEFAULT_PRESET["cursor2_toggle"]))
        self._cursor2_shortcut.activated.connect(self._on_cursor2)

        self._cursor_left_shortcut = QShortcut(self)
        self._cursor_left_shortcut.setKeys(_keybinding_to_list(DEFAULT_PRESET["cursor_step_left"]))
        self._cursor_left_shortcut.setContext(Qt.ShortcutContext.ApplicationShortcut)
        self._cursor_left_shortcut.activated.connect(self._on_cursor_left)
        self._cursor_right_shortcut = QShortcut(self)
        self._cursor_right_shortcut.setKeys(_keybinding_to_list(DEFAULT_PRESET["cursor_step_right"]))
        self._cursor_right_shortcut.setContext(Qt.ShortcutContext.ApplicationShortcut)
        self._cursor_right_shortcut.activated.connect(self._on_cursor_right)

        self._next_tab_shortcut = QShortcut(self)
        self._next_tab_shortcut.setKeys(_keybinding_to_list(DEFAULT_PRESET["next_tab"]))
        self._next_tab_shortcut.setContext(Qt.ShortcutContext.ApplicationShortcut)
        self._next_tab_shortcut.activated.connect(lambda: self._cycle_tab(1))
        self._prev_tab_shortcut = QShortcut(self)
        self._prev_tab_shortcut.setKeys(_keybinding_to_list(DEFAULT_PRESET["prev_tab"]))
        self._prev_tab_shortcut.setContext(Qt.ShortcutContext.ApplicationShortcut)
        self._prev_tab_shortcut.activated.connect(lambda: self._cycle_tab(-1))

        self._undo_action = QAction("Undo", self)
        self._undo_action.setShortcuts(_keybinding_to_list(DEFAULT_PRESET["undo"]))
        self._undo_action.triggered.connect(self._on_undo)

        self._redo_action = QAction("Redo", self)
        self._redo_action.setShortcuts(_keybinding_to_list(DEFAULT_PRESET["redo"]))
        self._redo_action.triggered.connect(self._on_redo)

        self._search_action = QAction("Search…", self)
        self._search_action.setShortcuts(_keybinding_to_list(DEFAULT_PRESET["search"]))
        self._search_action.triggered.connect(self._on_show_search)

        self._sync_measurements_action = QAction("Sync Measurements", self)
        self._sync_measurements_action.setCheckable(True)
        self._sync_measurements_action.setEnabled(False)
        self._sync_measurements_action.setShortcuts(
            _keybinding_to_list(DEFAULT_PRESET["sync_measurements"])
        )
        self._sync_measurements_action.setToolTip(
            "Collapse every loaded measurement's own time axis into one shared ruler"
        )
        self._sync_measurements_action.toggled.connect(self._on_sync_action_toggled)

        self._save_config_action = QAction("Save Workspace", self)
        self._save_config_action.setShortcuts(_keybinding_to_list(DEFAULT_PRESET["save_workspace"]))
        self._save_config_action.triggered.connect(self._on_save_config)

        self._save_config_as_action = QAction("Save Workspace As…", self)
        self._save_config_as_action.setShortcuts(
            _keybinding_to_list(DEFAULT_PRESET["save_workspace_as"])
        )
        self._save_config_as_action.triggered.connect(self._on_save_config_as)

        self._import_labels_action = QAction("Import Labels…", self)
        self._import_labels_action.triggered.connect(self._on_import_labels)

        self._export_labels_action = QAction("Export Labels…", self)
        self._export_labels_action.triggered.connect(self._on_export_labels)

        self._preferences_action = QAction("Preferences…", self)
        self._preferences_action.setShortcuts(_keybinding_to_list(DEFAULT_PRESET["preferences"]))
        self._preferences_action.triggered.connect(self._on_preferences)

        self._about_action = QAction("About MDF-Viewer", self)
        self._about_action.triggered.connect(self._on_about)

        self._license_action = QAction("Enter License Key…", self)
        self._license_action.triggered.connect(self._on_license)

    def _build_menu(self) -> None:
        self._file_menu = self.menuBar().addMenu("&File")
        self._file_menu.addAction(self._load_action)
        self._file_menu.addAction(self._apply_config_action)
        self._file_menu.addAction(self._save_config_action)
        self._file_menu.addAction(self._save_config_as_action)
        self._file_menu.addSeparator()
        self._file_menu.addAction(self._import_labels_action)
        self._file_menu.addAction(self._export_labels_action)
        self._replace_measurement_menu = QMenu("Replace Measurement", self)
        self._file_menu.addMenu(self._replace_measurement_menu)
        self._close_measurement_menu = QMenu("Close Measurement", self)
        self._file_menu.addMenu(self._close_measurement_menu)
        self._file_menu.addSeparator()
        self._exit_action = QAction("Exit", self)
        self._exit_action.setShortcuts(_keybinding_to_list(DEFAULT_PRESET["exit"]))
        self._exit_action.triggered.connect(self.close)
        self._file_menu.addAction(self._preferences_action)
        self._file_menu.addSeparator()
        self._file_menu.addAction(self._exit_action)
        self._file_menu.aboutToShow.connect(self._rebuild_recent_files)
        self._file_menu.aboutToShow.connect(self._update_apply_config_enabled)
        self._file_menu.aboutToShow.connect(self._update_import_export_labels_enabled)
        self._file_menu.aboutToShow.connect(self._rebuild_replace_measurement_menu)
        self._file_menu.aboutToShow.connect(self._rebuild_close_measurement_menu)

        self._edit_menu = self.menuBar().addMenu("&Edit")
        self._edit_menu.addAction(self._new_tab_action)
        self._edit_menu.addAction(self._new_stripe_action)
        self._edit_menu.addSeparator()
        self._edit_menu.addAction(self._undo_action)
        self._edit_menu.addAction(self._redo_action)
        self._edit_menu.addSeparator()
        self._edit_menu.addAction(self._search_action)
        self._edit_menu.addSeparator()
        self._edit_menu.addAction(self._sync_measurements_action)

        self._help_menu = self.menuBar().addMenu("&Help")
        self._help_menu.addAction(self._license_action)
        self._help_menu.addSeparator()
        self._help_menu.addAction(self._about_action)

    def _build_toolbar(self) -> None:
        toolbar = self.addToolBar("Main")
        toolbar.setMovable(False)
        toolbar.addAction(self._load_action)
        toolbar.addSeparator()
        toolbar.addAction(self._zoom_fit_action)
        toolbar.addAction(self._zoom_y_action)
        toolbar.addSeparator()
        toolbar.addAction(self._swimlanes_action)
        toolbar.addAction(self._zoom_cursors_action)
        toolbar.addAction(self._cursor_action)

    def _build_layout(self) -> None:
        self.signal_browser = SignalBrowser()
        self.plot_area = PlotStripesArea()
        self.active_signals_table = ActiveSignalsTable()
        self.measurement_info_box = MeasurementInfoBox()
        self.signal_info_box = SignalInfoBox()

        # ── Left panel content (Signal Browser / Measurement Info) ───────
        self._left_splitter = make_splitter(Qt.Orientation.Vertical)
        left_splitter = self._left_splitter
        left_splitter.addWidget(self.signal_browser)
        left_splitter.addWidget(self.measurement_info_box)
        left_splitter.setStretchFactor(0, 3)
        left_splitter.setStretchFactor(1, 1)

        # ── Central container ─────────────────────────────────────────────
        # In pinned mode the outer splitter fills it. Unpinned DockablePanels
        # re-parent themselves here as floating overlays.
        self._central = QWidget()
        self.setCentralWidget(self._central)
        self._central.installEventFilter(self)

        # ── Tabs (#99) — each tab page is one plot area + Active Signals
        # Table pair; the Info/Properties drawer stays outside, shared ──
        self._tab_counter = 1
        self._parked_page: QSplitter | None = None
        # The bus-recording open flow (#199) runs nested event loops (read
        # progress, database dialog); while it runs, other opens are refused.
        self._bus_flow = None
        self._tab_widget = QTabWidget()
        self._tab_widget.setTabBar(_TabBar())
        self._tab_widget.setTabsClosable(True)
        self._tab_widget.setMovable(True)
        # The stock Qt/OS tab style barely distinguishes the selected tab
        # from its neighbors — add the same accent-underline treatment
        # already used elsewhere for "this is the selected thing" (AST rows,
        # Signal Browser rows, the active-stripe marker).
        self._tab_widget.setStyleSheet(
            "QTabBar::tab:selected {"
            f"border-bottom: 3px solid {theme.ACCENT};"
            "font-weight: bold;"
            "}"
        )
        self._tab_widget.addTab(
            self._make_tab_page(self.plot_area, self.active_signals_table), "Tab 1"
        )
        # A real "+" tab pinned to the end (browser-style), not a corner
        # widget — a corner widget sits at the far edge of the tab bar with
        # a visible gap after the last tab; this sits immediately next to
        # it and moves as tabs are added/removed.
        self._new_tab_placeholder_widget = QWidget()
        placeholder_index = self._tab_widget.addTab(self._new_tab_placeholder_widget, "+")
        tab_bar = self._tab_widget.tabBar()
        tab_bar.setTabButton(placeholder_index, tab_bar.ButtonPosition.RightSide, None)
        tab_bar.setTabButton(placeholder_index, tab_bar.ButtonPosition.LeftSide, None)
        self._tab_widget.tabCloseRequested.connect(self._on_tab_close_requested)
        self._tab_widget.currentChanged.connect(self._on_tab_changed)
        self._tab_widget.tabBarClicked.connect(self._on_tab_bar_clicked)
        self._tab_widget.tabBarDoubleClicked.connect(self._on_tab_bar_double_clicked)
        tab_bar.tabMoved.connect(self._on_tab_bar_tab_moved)
        tab_bar.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        tab_bar.customContextMenuRequested.connect(self._on_tab_context_menu)

        self._empty_tabs_placeholder = self._build_empty_tabs_placeholder()
        self._content_stack = QStackedWidget()
        self._content_stack.addWidget(self._tab_widget)
        self._content_stack.addWidget(self._empty_tabs_placeholder)

        # ── Content splitter (tabs | info drawer) ────────────────────────
        self._info_dock = DockablePanel(
            content=self.signal_info_box,
            edge=Qt.Edge.RightEdge,
            overlay_parent=self._central,
            dock_callback=self._dock_info_panel,
            default_width=_INFO_DRAWER_W,
        )
        self._content_splitter = make_splitter(Qt.Orientation.Horizontal)
        self._content_splitter.addWidget(self._content_stack)
        self._content_splitter.addWidget(self._info_dock)
        self._content_splitter.setStretchFactor(0, 1)
        self._content_splitter.setStretchFactor(1, 0)
        self._content_splitter.setSizes([500 + _PANEL_W, _INFO_DRAWER_W])

        # ── Outer splitter (pinned mode: left panel + content) ───────────
        self._left_dock = DockablePanel(
            content=self._left_splitter,
            edge=Qt.Edge.LeftEdge,
            overlay_parent=self._central,
            dock_callback=self._dock_left_panel,
            default_width=_PANEL_W,
        )
        self._outer_splitter = make_splitter(Qt.Orientation.Horizontal)
        self._outer_splitter.addWidget(self._left_dock)
        self._outer_splitter.addWidget(self._content_splitter)
        self._outer_splitter.setStretchFactor(0, 0)
        self._outer_splitter.setStretchFactor(1, 1)
        self._outer_splitter.setSizes([_PANEL_W, 760])
        self._outer_splitter.setParent(self._central)

        self._content_splitter.show()
        self._left_dock.show()
        self._info_dock.show()

    def _make_tab_page(
        self, plot_area: PlotStripesArea, active_signals_table: ActiveSignalsTable
    ) -> QSplitter:
        """Pair one tab's plot area and Active Signals Table side by side.

        Kept as a splitter (not a plain layout) so the divider between them
        stays user-draggable, matching today's single-workspace behavior.
        """
        page = make_splitter(Qt.Orientation.Horizontal)
        page.addWidget(plot_area)
        page.addWidget(active_signals_table)
        page.setStretchFactor(0, 1)
        page.setStretchFactor(1, 0)
        page.setSizes([500, _PANEL_W])
        page.plot_area = plot_area
        page.active_signals_table = active_signals_table
        return page

    def _build_empty_tabs_placeholder(self) -> QWidget:
        """Shown in place of the tab widget when the last tab has been closed."""
        placeholder = QWidget()
        layout = QVBoxLayout(placeholder)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label = QLabel("No tabs open")
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        new_tab_button = QPushButton("New Tab")
        new_tab_button.clicked.connect(self._on_new_tab_requested)
        layout.addWidget(label)
        layout.addWidget(new_tab_button)
        return placeholder

    def _placeholder_index(self) -> int:
        """Current position of the pinned "+" tab (usually last, but a drag
        reorder can transiently move it — _on_tab_bar_tab_moved corrects that)."""
        return self._tab_widget.indexOf(self._new_tab_placeholder_widget)

    def _is_placeholder(self, index: int) -> bool:
        return index == self._placeholder_index()

    def _real_tab_count(self) -> int:
        return self._tab_widget.count() - 1

    def _all_active_signals_tables(self) -> list[ActiveSignalsTable]:
        """Every real *plot* tab's Active Signals Table, for preferences
        that apply globally — a non-plot tab's page has no such attribute
        (#148)."""
        placeholder_index = self._placeholder_index()
        return [
            self._tab_widget.widget(i).active_signals_table
            for i in range(self._tab_widget.count())
            if i != placeholder_index and self._is_plot_page(self._tab_widget.widget(i))
        ]

    def _is_plot_page(self, page: QWidget) -> bool:
        """Whether *page* is a Plot tab's page (carries .plot_area/
        .active_signals_table) rather than a plugin-registered non-plot
        tab's widget (#148)."""
        return page not in self._tab_type_by_page

    def _plot_page_count(self) -> int:
        """Count of real Plot tab pages only, excluding the "+" placeholder
        and any non-plot tab (#148) — used for the tab-close parking
        decision, a different question from `_real_tab_count()`'s "any
        real tab at all," so kept as its own helper rather than reused."""
        placeholder_index = self._placeholder_index()
        return sum(
            1
            for i in range(self._tab_widget.count())
            if i != placeholder_index and self._is_plot_page(self._tab_widget.widget(i))
        )

    def _available_tab_types(self) -> list["TabTypeRegistration"]:
        return self._tab_types

    def _find_tab_type(self, type_id: str) -> "TabTypeRegistration | None":
        return next((t for t in self._tab_types if t.type_id == type_id), None)

    def _discard_non_plot_page(self, page: QWidget) -> None:
        self._tab_type_by_page.pop(page, None)

    def _register_xaxis_page(self, page: QWidget) -> None:
        """Tag *page* as an X-Axis Signal tab (#86) — called by whatever
        creates or restores one, so _capture_tab_specs() reports it
        correctly. *page* must already be a plot-shaped page."""
        self._xaxis_pages.add(page)

    def _capture_tab_specs(self) -> list[tuple[str, str, object | None]]:
        """One (name, view_type, plot_area) triple per real tab, in
        tab-bar order — what `AppController.capture_config()`'s
        *tab_specs* needs to capture a session containing non-plot tabs
        correctly (#148), and an X-Axis Signal tab (#86) correctly too."""
        placeholder_index = self._placeholder_index()
        specs: list[tuple[str, str, object | None]] = []
        for i in range(self._tab_widget.count()):
            if i == placeholder_index:
                continue
            page = self._tab_widget.widget(i)
            name = self._tab_widget.tabText(i)
            if self._is_plot_page(page):
                view_type = "xaxis" if page in self._xaxis_pages else "plot"
                specs.append((name, view_type, page.plot_area))
            else:
                registration = self._tab_type_by_page[page]
                specs.append((name, registration.type_id, None))
        return specs

    def _plot_tab_names(self) -> list[str]:
        """Every real *plot* tab's current title, in workspace order (#148)
        — the plugin-facing tab_name_provider (app.py) needs this instead
        of `_tab_names()`, since `PluginContext._tab_name(index)` is only
        ever called with a workspace index, never a raw tab-bar position
        that might include non-plot tabs."""
        placeholder_index = self._placeholder_index()
        return [
            self._tab_widget.tabText(i)
            for i in range(self._tab_widget.count())
            if i != placeholder_index and self._is_plot_page(self._tab_widget.widget(i))
        ]

    def _on_new_tab_requested(self) -> None:
        """Entry point for all three "New Tab" triggers — the Edit menu
        action, the empty-state placeholder button, and the pinned "+" tab
        (#148, #86/REQ-XAXIS-018). Always offers a popup choice between the
        two built-in types, Plot and X-Axis Signal, plus every
        plugin-registered type when any exist (REQ-PLUGIN-330/331);
        dismissing it creates nothing. X-Axis Signal routes through
        `_on_new_xaxis_tab_requested()`'s own signal-picker dialog rather
        than creating a tab directly — this chooser is the only entry
        point for creating an X-Axis Signal tab; there is no separate
        dedicated menu action for it.
        """
        types = self._available_tab_types()
        menu = QMenu(self)
        plot_action = menu.addAction("Plot")
        xaxis_action = menu.addAction("X-Axis Signal…")
        type_actions = {menu.addAction(reg.display_name): reg for reg in types}
        chosen = menu.exec(QCursor.pos())
        if chosen is None:
            return
        if chosen is plot_action:
            self._on_new_tab()
            return
        if chosen is xaxis_action:
            self._on_new_xaxis_tab_requested()
            return
        registration = type_actions.get(chosen)
        if registration is not None:
            self._create_non_plot_tab(registration)

    def _create_non_plot_tab(
        self, registration: "TabTypeRegistration", title: str | None = None
    ) -> int:
        """Build and insert one tab instance of a plugin-registered non-plot
        type (#148). *title* overrides the default `registration.display_name`
        — used when restoring a `.mvc` session, so a user's rename survives
        the round-trip. Returns the new tab's index, or -1 if the plugin's
        factory failed (already logged by `TabTypeRegistration.build()`,
        REQ-PLUGIN-332) — no tab is created in that case.
        """
        widget = registration.build()
        if widget is None:
            return -1
        self._tab_type_by_page[widget] = registration
        index = self._placeholder_index()  # insert right before the "+" tab
        self._tab_widget.insertTab(index, widget, title or registration.display_name)
        self._tab_widget.setCurrentIndex(index)
        if self._content_stack.currentWidget() is not self._tab_widget:
            self._content_stack.setCurrentWidget(self._tab_widget)
        return index

    def _on_new_tab(self) -> int:
        """Create a new tab: a fresh plot area + Active Signals Table pair (#99).

        If a page was parked by closing the previous last tab (#130), reuse
        it instead of building a fresh pair — AppController keeps that
        parked page's TabWorkspace alive rather than removing it (since
        current_workspace must never be empty), so building a fresh pair
        here would register a second, unrelated workspace and leave the
        parked one as a permanent, never-shown orphan.

        Returns the new tab's index in the tab bar (always inserted right
        before the "+" placeholder) — used by _on_duplicate_tab()/
        _on_copy_signals_to_new_tab() (#119) to reposition it afterward.
        """
        if self._parked_page is not None:
            page = self._parked_page
            self._parked_page = None
        else:
            plot_area = PlotStripesArea()
            active_signals_table = ActiveSignalsTable()
            if self._tab_factory is not None:
                self._tab_factory(plot_area, active_signals_table)
            page = self._make_tab_page(plot_area, active_signals_table)
            self._wire_tab_view(plot_area, active_signals_table)
        self._tab_counter += 1
        index = self._placeholder_index()  # insert right before the "+" tab
        self._tab_widget.insertTab(index, page, f"Tab {self._tab_counter}")
        self._tab_widget.setCurrentIndex(index)
        if self._content_stack.currentWidget() is not self._tab_widget:
            self._content_stack.setCurrentWidget(self._tab_widget)
        return index

    def _on_new_xaxis_tab(self, axis_signal: "ActiveSignal") -> int:
        """Create a new X-Axis Signal tab (#86): a fresh plot area (with
        a non-monotonic X, since the shared axis is axis_signal's own
        recorded value, not time) + Active Signals Table pair.

        Unlike _on_new_tab(), never reuses a parked page (#130) — a parked
        page's PlotStripesArea was always built monotonic_x=True (the
        ordinary default) and has no way to become non-monotonic after
        construction, so reusing one here would silently produce a
        structurally wrong (still-monotonic) plot area.

        Returns the new tab's index in the tab bar.
        """
        plot_area = PlotStripesArea(monotonic_x=False)
        active_signals_table = ActiveSignalsTable()
        if self._xaxis_tab_factory is not None:
            self._xaxis_tab_factory(plot_area, active_signals_table, axis_signal)
        page = self._make_tab_page(plot_area, active_signals_table)
        self._wire_tab_view(plot_area, active_signals_table)
        self._register_xaxis_page(page)
        self._tab_counter += 1
        index = self._placeholder_index()  # insert right before the "+" tab
        self._tab_widget.insertTab(index, page, f"Tab {self._tab_counter}")
        self._tab_widget.setCurrentIndex(index)
        if self._content_stack.currentWidget() is not self._tab_widget:
            self._content_stack.setCurrentWidget(self._tab_widget)
        return index

    def _on_new_stripe(self) -> None:
        """Create a new empty stripe in the currently active tab (REQ-PLOT-196, #112)."""
        if self._controller is not None:
            self._controller.create_stripe()

    def _on_new_xaxis_tab_requested(self) -> None:
        """New X-Axis Signal Tab (#86, REQ-XAXIS-012): pick a signal via
        XAxisSignalPickerDialog, load it, then build the tab.

        A candidate that fails to load (non-numeric, or — for a virtual
        signal specifically, REQ-XAXIS-016 — any other resolution failure)
        shows a clear error and leaves no tab created, rather than
        creating one and failing partway through.
        """
        if self._controller is None:
            return
        from mdf_viewer.view.xaxis_signal_picker_dialog import XAxisSignalPickerDialog

        candidates = self._controller.candidate_axis_signals()
        dlg = XAxisSignalPickerDialog(candidates, self)
        if not dlg.exec():
            return
        selection = dlg.selected()
        if selection is None:
            return
        measurement, meta = selection
        try:
            axis_signal = self._controller.load_axis_signal(measurement, meta)
        except MdfLoadError as exc:
            QMessageBox.critical(self, "Cannot Use Signal", str(exc))
            return
        self._on_new_xaxis_tab(axis_signal)

    def _on_promote_to_xaxis_tab(self, active) -> None:
        """"Promote to X-Axis Signal Tab…" AST context-menu action (#86,
        REQ-XAXIS-013/017) — a copy: AppController.promote_signal_to_xaxis_tab()
        clones *active*, leaving the original untouched in its current tab,
        and the clone becomes the new tab's axis signal via the same path
        _on_new_xaxis_tab_requested() uses for a freshly picked signal.
        """
        if self._controller is None:
            return
        axis_signal = self._controller.promote_signal_to_xaxis_tab(active)
        self._on_new_xaxis_tab(axis_signal)

    def _on_copy_signals_to_new_tab(self, source_index: int) -> None:
        """Copy every active signal from the tab at *source_index* into a
        fresh tab's single stripe — no stripe layout or view state carried
        over (REQ-PLOT-267/268, #119).

        The new tab is built via _on_new_tab() (always appended at the
        end) then repositioned immediately after the source tab with one
        moveTab() call, which re-triggers _on_tab_bar_tab_moved()'s
        existing drag-reorder resync (#99) — no separate "insert at index"
        path needed. moveTab() is a no-op (and doesn't fire tabMoved) when
        source_index is already the last real tab, since the new tab was
        already appended right after it; the controller resync is skipped
        in that case because nothing needs resyncing.
        """
        source_page = self._tab_widget.widget(source_index)
        source_name = self._tab_widget.tabText(source_index)
        new_index = self._on_new_tab()
        dest_index = source_index + 1
        if new_index != dest_index:
            self._tab_widget.tabBar().moveTab(new_index, dest_index)
        self._tab_widget.setTabText(dest_index, "Copy of " + source_name)
        if self._controller is not None:
            # Both indices translated to workspace space (#148) — raw
            # tab-bar positions, which is what source_index/dest_index are,
            # no longer line up with AppController._workspaces the moment a
            # non-plot tab sits anywhere at or before either position.
            dest_page = self._tab_widget.widget(dest_index)
            source_wi = self._controller.tab_index_for_plot(source_page.plot_area)
            dest_wi = self._controller.tab_index_for_plot(dest_page.plot_area)
            if source_wi is not None and dest_wi is not None:
                self._controller.copy_signals_to_new_tab(source_wi, dest_wi)
        # _on_new_tab()'s own setCurrentIndex() already fired one refresh
        # (#110) — but at that point the new tab was still nameless
        # ("Tab N", not yet renamed) and empty (signals not yet copied), so
        # that refresh showed the wrong label and zero rows. Refresh again
        # now that both are finalized.
        self._refresh_search_dialog_for_tab_switch()

    def _on_duplicate_tab(self, source_index: int) -> None:
        """Full copy of the tab at *source_index*: stripe layout, signals,
        cursor, zoom, and axis grouping — sharing only the underlying
        measurement(s), not any plot object (REQ-PLOT-265, #119).

        Positions/names the new tab exactly like
        _on_copy_signals_to_new_tab() (create at the end, reposition via
        moveTab()), then additionally builds its stripe skeleton from the
        source's *live* stripes — freshly constructed StripeConfigs, never
        touching JSON/disk — before handing off to the controller for
        signal cloning and zoom/grouping/cursor restore.
        """
        source_page = self._tab_widget.widget(source_index)
        source_name = self._tab_widget.tabText(source_index)
        new_index = self._on_new_tab()
        dest_index = source_index + 1
        if new_index != dest_index:
            self._tab_widget.tabBar().moveTab(new_index, dest_index)
        self._tab_widget.setTabText(dest_index, "Copy of " + source_name)

        dest_page = self._tab_widget.widget(dest_index)
        source_plot = source_page.plot_area
        source_stripes = source_plot.get_stripes()
        stripe_configs = [
            StripeConfig(name=stripe.name, size=size)
            for stripe, size in zip(source_stripes, source_plot.get_stripe_sizes())
        ]
        active_stripe_index = source_stripes.index(source_plot.get_active_stripe())
        self._build_stripe_skeleton(dest_page, stripe_configs, active_stripe_index)
        dest_page.setSizes(source_page.sizes())
        dest_page.active_signals_table.set_column_widths(
            source_page.active_signals_table.column_widths()
        )

        if self._controller is not None:
            # Both indices translated to workspace space — see the
            # identical comment in _on_copy_signals_to_new_tab() (#148).
            source_wi = self._controller.tab_index_for_plot(source_page.plot_area)
            dest_wi = self._controller.tab_index_for_plot(dest_page.plot_area)
            if source_wi is not None and dest_wi is not None:
                self._controller.duplicate_tab_signals(source_wi, dest_wi)
        # See the identical comment in _on_copy_signals_to_new_tab() (#110):
        # the refresh _on_new_tab() already fired was against a nameless,
        # still-empty tab.
        self._refresh_search_dialog_for_tab_switch()

    def _on_tab_changed(self, index: int) -> None:
        if self._controller is None or index < 0 or self._is_placeholder(index):
            return
        page = self._tab_widget.widget(index)
        if not self._is_plot_page(page):
            # No workspace to switch to — AppController's active-tab
            # concept is left exactly where it was (#148).
            return
        wi = self._controller.tab_index_for_plot(page.plot_area)
        if wi is not None:
            self._controller.switch_tab(wi)
            self._refresh_search_dialog_for_tab_switch()

    def _on_tab_bar_clicked(self, index: int) -> None:
        """Clicking the "+" tab creates a new tab instead of selecting it.

        Uses tabBarClicked (a real mouse click) rather than currentChanged,
        which also fires when Qt's own post-removal reindexing happens to
        land on the "+" tab (e.g. closing the last real tab) — that must
        NOT auto-create a replacement tab (REQ-PLOT-254).
        """
        if index >= 0 and self._is_placeholder(index):
            self._on_new_tab_requested()

    def _on_tab_bar_tab_moved(self, from_index: int, to_index: int) -> None:
        """Keep the "+" tab pinned last after a drag reorder, then resync the
        controller's tab order (REQ-PLOT-243) once the placeholder has settled.

        moveTab() below re-emits tabMoved, re-entering this handler — the
        resync only runs once the placeholder position is already correct,
        so it reads the final settled order rather than an intermediate one.
        """
        tab_bar = self._tab_widget.tabBar()
        last = tab_bar.count() - 1
        placeholder_index = self._placeholder_index()
        if placeholder_index != last:
            tab_bar.moveTab(placeholder_index, last)
            return
        if self._controller is not None:
            # Plot pages only (#148) — reorder_tabs() only cares about
            # plot tabs' relative order among themselves, and a non-plot
            # page has no .plot_area to read.
            pages = [
                self._tab_widget.widget(i)
                for i in range(self._tab_widget.count())
                if i != placeholder_index and self._is_plot_page(self._tab_widget.widget(i))
            ]
            self._controller.reorder_tabs([page.plot_area for page in pages])

    def _on_tab_close_requested(self, index: int) -> None:
        """Close the tab at *index* (REQ-PLOT-251/252/253).

        Warns before closing a *plot* tab that still has active signals,
        mirroring the stripe-deletion warning (_on_delete_stripe_requested,
        REQ-PLOT-194) — a non-plot tab has no such concept and never warns
        (#148, REQ-PLUGIN-342). Activates the tab immediately to the left
        afterward, or the next remaining tab if the closed one was first —
        QTabBar's default post-removal current index picks the opposite
        neighbor (SelectRightTab), so the new index is computed explicitly
        before removal rather than relied on.
        """
        if self._is_placeholder(index):
            return
        page = self._tab_widget.widget(index)
        new_index = max(0, index - 1)

        if not self._is_plot_page(page):
            # No workspace, no confirmation, no parking concept — just gone.
            self._tab_type_by_page.pop(page, None)
            self._tab_widget.removeTab(index)
            page.deleteLater()
        else:
            wi = self._controller.tab_index_for_plot(page.plot_area) if self._controller else None
            has_signals = (
                self._controller is not None and wi is not None
                and self._controller.tab_has_signals(wi)
            )
            if has_signals:
                reply = QMessageBox.question(
                    self,
                    "Close Tab",
                    "This tab still has signals in it. Close anyway?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.Cancel,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return

            # removeTab() only detaches the page from the tab bar — it does
            # not delete the widget (Qt's own docs say so explicitly).
            # Without an explicit deleteLater() here, the closed tab's
            # whole PlotStripesArea (every stripe, curve, ViewBox, axis)
            # and ActiveSignalsTable leak for the rest of the app session,
            # never destroyed (#120).
            #
            # Exception: closing the last *plot* tab (#148 — not "the last
            # real tab of any kind," which would park a plot page even
            # though a non-plot tab is still open, or worse, fail to park
            # one when it's actually needed). AppController.remove_tab()
            # deliberately keeps that one TabWorkspace alive
            # (current_workspace must never be empty) instead of dropping
            # it, so deleteLater()-ing its widgets here would leave the
            # controller holding a reference to already-destroyed Qt
            # objects — the next thing that touched it crashed with
            # "wrapped C/C++ object ... has been deleted" (#130). Park it
            # instead so _on_new_tab() can reuse the very same widgets.
            was_last_plot_tab = self._plot_page_count() == 1
            self._tab_widget.removeTab(index)
            if was_last_plot_tab:
                self._parked_page = page
            else:
                page.deleteLater()
            # A parked page is reused as an ordinary Plot tab next (#130);
            # a deleted one obviously needs no bookkeeping either way — so
            # forget its X-Axis Signal tab tag (#86) unconditionally.
            #
            # KNOWN GAP (#86, flagged for M6/M7 live-testing, not yet
            # fixed): if the parked page being discarded here was itself
            # an X-Axis Signal tab, this only clears MainWindow's own
            # _xaxis_pages tag — the underlying TabWorkspace.view_type/
            # axis_signal (AppController.remove_tab() deliberately leaves
            # the sole remaining workspace's fields untouched) and the
            # PlotStripesArea's own monotonic_x=False construction-time
            # flag (no setter exists to flip it back) both stay exactly as
            # they were. _on_new_tab() reusing this parked page next would
            # then silently produce a tab that *looks* like a fresh plot
            # tab but is still structurally non-monotonic underneath.
            # Narrow, real corner case (closing the *only* remaining tab
            # while it happens to be an xaxis tab) — needs a live repro to
            # confirm the actual failure mode before fixing, per this
            # project's #78/#120 postmortem lesson against fixing
            # untested theoretical edge cases blind.
            self._xaxis_pages.discard(page)
            if self._controller is not None and wi is not None:
                self._controller.remove_tab(wi)

        if self._real_tab_count() == 0:
            self._content_stack.setCurrentWidget(self._empty_tabs_placeholder)
            # No tab left to search in (REQ-SEARCH-060) — closing the last
            # tab lands _tab_widget's currentIndex on the "+" placeholder,
            # which _on_tab_changed() ignores outright (_is_placeholder()
            # early return), so the refresh path above never runs and the
            # dialog would otherwise sit open showing the closed tab's
            # stale name/rows forever.
            if self._search_dialog is not None and self._search_dialog.isVisible():
                self._search_dialog.close()
        else:
            self._tab_widget.setCurrentIndex(new_index)

    def _cycle_tab(self, delta: int) -> None:
        """Move to the next/previous real tab (Ctrl+Tab / Ctrl+Shift+Tab), wrapping around."""
        count = self._real_tab_count()
        if count == 0:
            return
        placeholder_index = self._placeholder_index()
        real_indices = [i for i in range(self._tab_widget.count()) if i != placeholder_index]
        current = self._tab_widget.currentIndex()
        pos = real_indices.index(current) if current in real_indices else 0
        self._tab_widget.setCurrentIndex(real_indices[(pos + delta) % count])

    def _on_tab_bar_double_clicked(self, index: int) -> None:
        if index >= 0 and not self._is_placeholder(index):
            self._rename_tab(index)

    def _rename_tab(self, index: int) -> None:
        from PyQt6.QtWidgets import QInputDialog
        current_name = self._tab_widget.tabText(index)
        name, ok = QInputDialog.getText(self, "Rename Tab", "Tab name:", text=current_name)
        if ok and name.strip():
            self._tab_widget.setTabText(index, name.strip())

    def _on_tab_context_menu(self, pos) -> None:
        from PyQt6.QtWidgets import QMenu
        tab_bar = self._tab_widget.tabBar()
        index = tab_bar.tabAt(pos)
        if index < 0 or self._is_placeholder(index):
            return
        page = self._tab_widget.widget(index)
        is_plot = self._is_plot_page(page)
        menu = QMenu(self)
        rename_action = menu.addAction("Rename")
        duplicate_action = menu.addAction("Duplicate Tab")
        # Neither action applies to a non-plot tab — no stripe/signal
        # state to duplicate or copy from (#148, REQ-PLUGIN-341).
        duplicate_action.setEnabled(is_plot)
        copy_signals_action = menu.addAction("Copy Signals to new Tab")
        if is_plot and self._controller is not None:
            wi = self._controller.tab_index_for_plot(page.plot_area)
            copy_signals_action.setEnabled(wi is not None and self._controller.tab_has_signals(wi))
        else:
            copy_signals_action.setEnabled(False)
        close_action = menu.addAction("Close")
        action = menu.exec(tab_bar.mapToGlobal(pos))
        if action is rename_action:
            self._rename_tab(index)
        elif action is duplicate_action:
            self._on_duplicate_tab(index)
        elif action is copy_signals_action:
            self._on_copy_signals_to_new_tab(index)
        elif action is close_action:
            self._on_tab_close_requested(index)

    def _dock_left_panel(self, panel: DockablePanel) -> None:
        """Re-insert the left DockablePanel into _outer_splitter on re-pin."""
        self._outer_splitter.insertWidget(0, panel)
        w = self._central.width()
        self._outer_splitter.setSizes([panel.width_px, max(0, w - panel.width_px)])

    def _dock_info_panel(self, panel: DockablePanel) -> None:
        """Re-append the info DockablePanel into _content_splitter on re-pin."""
        sizes_before = self._content_splitter.sizes()  # [content_w]
        content_w = sizes_before[0] if sizes_before else self._content_splitter.width()
        self._content_splitter.addWidget(panel)
        self._content_splitter.setSizes(
            [max(0, content_w - panel.width_px), panel.width_px]
        )

    # ------------------------------------------------------------------
    # Geometry management
    # ------------------------------------------------------------------

    def eventFilter(self, obj, event) -> bool:
        if obj is self._central and event.type() == QEvent.Type.Resize:
            self._update_child_geometries()
        return super().eventFilter(obj, event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, '_central'):
            self._update_child_geometries()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if hasattr(self, '_central'):
            self._update_child_geometries()

    def _update_child_geometries(self) -> None:
        w = self._central.width()
        h = self._central.height()
        if w == 0 or h == 0:
            return
        self._outer_splitter.setGeometry(0, 0, w, h)
        self._left_dock.update_geometry(w, h)
        self._info_dock.update_geometry(w, h)

    # ------------------------------------------------------------------
    # Layout persistence (.mvc window/splitter state)
    # ------------------------------------------------------------------

    def _capture_window_geometry(self) -> dict:
        geo = self.normalGeometry()
        return {
            "x": geo.x(),
            "y": geo.y(),
            "width": geo.width(),
            "height": geo.height(),
            "maximized": self.isMaximized(),
        }

    def _capture_splitter_sizes(self) -> dict:
        return {
            "left": self._left_splitter.sizes(),
            "content": self._content_splitter.sizes(),
            "outer": self._outer_splitter.sizes(),
            "left_panel": {
                "pinned": self._left_dock.pinned,
                "width": self._left_dock.width_px,
            },
            "info_drawer": {
                "pinned": self._info_dock.pinned,
                "width": self._info_dock.width_px,
                "inner": self.signal_info_box.splitter_sizes(),
            },
        }

    def _apply_window_geometry(self, geometry: dict | None) -> None:
        if not geometry:
            return
        # Normalize first (#107): resizing/moving an already-maximized window
        # forces Windows to drop the maximized state at the OS level, after
        # which showMaximized() below becomes a no-op against Qt's stale
        # cached window state — always start the restore from a clean,
        # non-maximized state regardless of the window's current state.
        if self.isMaximized():
            self.showNormal()
        w, h = geometry.get("width"), geometry.get("height")
        if isinstance(w, int) and isinstance(h, int) and w > 0 and h > 0:
            self.resize(w, h)
            x, y = geometry.get("x"), geometry.get("y")
            if isinstance(x, int) and isinstance(y, int):
                self.move(x, y)
        if geometry.get("maximized"):
            self.showMaximized()

    def _apply_splitter_sizes(self, sizes: dict | None) -> None:
        if not sizes:
            return
        for attr, key in (
            ("_left_splitter", "left"),
            ("_content_splitter", "content"),
            ("_outer_splitter", "outer"),
        ):
            values = sizes.get(key)
            if isinstance(values, list) and all(isinstance(v, int) for v in values):
                getattr(self, attr).setSizes(values)

        for dock, key in (
            (self._left_dock, "left_panel"),
            (self._info_dock, "info_drawer"),
        ):
            entry = sizes.get(key)
            if not isinstance(entry, dict):
                continue
            # Toggle first: unpinning captures the dock's *current* on-screen
            # width into width_px, which the width override below must win
            # over — reversing this order would let toggle_pin() clobber an
            # explicitly saved width with whatever the widget happened to be
            # rendered at.
            if entry.get("pinned") is False and dock.pinned:
                dock.toggle_pin()
            width = entry.get("width")
            if isinstance(width, int) and width > 0:
                dock.set_width(width)

        info_drawer = sizes.get("info_drawer")
        if isinstance(info_drawer, dict):
            inner = info_drawer.get("inner")
            if isinstance(inner, list) and all(isinstance(v, int) for v in inner):
                self.signal_info_box.set_splitter_sizes(inner)

    # ------------------------------------------------------------------
    # Slots
    # ------------------------------------------------------------------

    def _on_add_signals(self, locations: list) -> None:
        """A Signal Browser add-signal request — double-click or "Add Signal"
        button (#103, REQ-BROWSER-031). *locations* is a list of
        (measurement_index, group_index, channel_index) triples; a single
        request can span multiple measurements since the browser is now one
        unified cross-measurement list, so each item resolves its own
        measurement rather than sharing one for the whole batch.
        """
        if self._controller is None:
            return
        skipped = 0
        for mi, gi, ci in locations:
            measurement = self._controller.measurement_at(mi)
            try:
                if not self._controller.add_signal(gi, ci, measurement=measurement):
                    skipped += 1
            except MdfLoadError as exc:
                QMessageBox.critical(self, "Error Loading Signal", str(exc))
        if skipped:
            noun = "signal" if skipped == 1 else "signals"
            self.show_status(f"{skipped} {noun} already active, skipped.", log=False)

    def _on_add_signals_to_stripe(self, locations: list, stripe) -> None:
        """A drag-and-drop of one or more channels from the Signal Browser
        onto *stripe* (#103). *locations* is a list of (measurement_index,
        group_index, channel_index) triples — a single drag gesture can
        legally span rows from different measurements, so each item
        resolves its own measurement rather than sharing one for the whole
        drop.
        """
        if self._controller is None:
            return
        skipped = 0
        for mi, gi, ci in locations:
            measurement = self._controller.measurement_at(mi)
            try:
                if not self._controller.add_signal(gi, ci, stripe=stripe, measurement=measurement):
                    skipped += 1
            except MdfLoadError as exc:
                QMessageBox.critical(self, "Error Loading Signal", str(exc))
        if skipped:
            noun = "signal" if skipped == 1 else "signals"
            self.show_status(f"{skipped} {noun} already active, skipped.", log=False)

    def _on_active_signals_dropped_to_stripe(self, ids: set, stripe) -> None:
        """An already-active signal was dragged from the Active Signals Table
        and dropped onto *stripe*'s plot area (#116). Resolves the dragged
        id(ActiveSignal) set back to actual ActiveSignal objects — PlotStripe
        only knows the ids, not the full active-signal list — then moves them
        the same way the AST's own cross-segment drag and "Move to Stripe"
        context menu action already do.
        """
        if self._controller is None:
            return
        signals = [a for a in self._controller.active_signals if id(a) in ids]
        if signals:
            self._controller.move_signals_to_stripe(signals, stripe)

    def _on_delete_stripe_requested(self, stripe) -> None:
        if self._controller is None:
            return
        if not self._controller.get_signals_in_stripe(stripe):
            if not self._controller.delete_stripe(stripe):
                self.show_status("Cannot delete the last remaining stripe.", log=False)
            return
        reply = QMessageBox.question(
            self,
            "Delete Stripe",
            "This stripe still has signals in it. Delete anyway?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self._controller.delete_stripe(stripe, force=True)

    def _on_sync_button_clicked(self) -> None:
        """A bottom stripe's Synchronize/Un-sync button was clicked (#102),
        in any tab. Flips the controller's global synchronized flag and
        pushes the new state into the Edit-menu checkbox, which mirrors it
        (blocked from re-triggering the controller by
        _on_sync_action_toggled's own equality guard below)."""
        if self._controller is None:
            return
        self._controller.toggle_measurements_synchronized()
        self._sync_measurements_action.setChecked(self._controller.is_measurements_synchronized)

    def _on_sync_action_toggled(self, checked: bool) -> None:
        """The Edit-menu action's checked state changed — either a real user
        click, or _on_sync_button_clicked mirroring the button's own click
        back into this checkbox. Only the former should ask the controller
        to toggle; the latter already reflects the controller's current
        state, so re-toggling would immediately revert it."""
        if self._controller is None:
            return
        if checked == self._controller.is_measurements_synchronized:
            return
        self._controller.toggle_measurements_synchronized()

    def _on_file_dropped(self, path) -> None:
        # Deferred: the open may show dialogs and a read progress loop, which
        # must not run inside the drop event handler itself (#199).
        QTimer.singleShot(0, lambda: self.open_paths([path]))

    def _on_load_file(self) -> None:
        if self._controller is None or self._refuse_while_bus_flow():
            return
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Open File", "", _ALL_FILE_FILTER
        )
        if paths:
            self.open_paths(paths)

    def open_paths(self, paths: list[str | Path]) -> None:
        """Open *paths* the way every entry point does (File ▸ Open, recent
        files, drag-and-drop, command line): a single `.mvc` is a workspace
        load (REQ-FILE-013), anything else a measurement load, with `.blf`
        files going through the bus-recording flow (REQ-FILE-014)."""
        if self._controller is None or not paths or self._refuse_while_bus_flow():
            return
        if len(paths) == 1 and Path(paths[0]).suffix.lower() == ".mvc":
            self._load_config(Path(paths[0]))
        else:
            # Replace-vs-Add prompting (when applicable) happens inside
            # _load_files() itself, so every entry point gets the same
            # choice once >=1 measurement is already loaded (REQ-FILE-020).
            self._load_files(paths)

    def _refuse_while_bus_flow(self) -> bool:
        """True (with a status message) while a bus recording is being opened."""
        if self._bus_flow is None:
            return False
        self.show_status("Please finish opening the bus recording first.", log=False)
        return True

    def _run_bus_flow(self, paths, **kwargs):
        """Prepare *paths* through a BusOpenFlow; None if the user cancelled."""
        return self._with_bus_flow(lambda flow: flow.prepare(paths, **kwargs))

    def _prepare_saved_bus_recordings(self, items):
        """BusOpenFlow.prepare_saved() for a session restore (REQ-FILE-062);
        handed to WorkspaceSessionController."""
        return self._with_bus_flow(lambda flow: flow.prepare_saved(items))

    def _with_bus_flow(self, action):
        """Run *action* with a fresh BusOpenFlow, which blocks other opens
        and is cancelled by closing the window while it runs."""
        from mdf_viewer.view.bus_open_flow import BusOpenFlow

        self._bus_flow = BusOpenFlow(self._settings, self)
        try:
            return action(self._bus_flow)
        finally:
            self._bus_flow = None

    def _ask_replace_or_add(self) -> str | None:
        """Prompt Replace vs. Add when >=1 measurement is already loaded (REQ-FILE-020).

        Returns "replace", "add", or None if the user canceled.
        """
        msg = QMessageBox(self)
        msg.setWindowTitle("Load Measurement")
        msg.setIcon(QMessageBox.Icon.Question)
        msg.setText("A measurement is already loaded.")
        msg.setInformativeText(
            "Replace it with the newly selected file(s), or add them alongside it?"
        )
        replace_btn = msg.addButton("Replace", QMessageBox.ButtonRole.AcceptRole)
        add_btn = msg.addButton("Add", QMessageBox.ButtonRole.YesRole)
        msg.addButton(QMessageBox.StandardButton.Cancel)
        msg.exec()
        clicked = msg.clickedButton()
        if clicked is replace_btn:
            return "replace"
        if clicked is add_btn:
            return "add"
        return None

    def _load_file(self, path: str | Path) -> None:
        """Back-compat single-file entry point — see _load_files()."""
        self._load_files([path])

    def _load_files(self, paths: list[str | Path]) -> None:
        """Load *paths* via the controller, showing busy feedback meanwhile.

        Prompts Replace vs. Add whenever at least one measurement is
        already loaded (REQ-FILE-020); with none loaded, loads directly
        with no prompt (REQ-FILE-012). Builds one error dialog naming
        every file that failed to open, rather than surfacing only the
        first failure (REQ-FILE-023).
        """
        if self._controller is None:
            return
        from mdf_viewer.view.bus_open_flow import is_dbc

        if all(is_dbc(p) for p in paths):
            # REQ-FILE-016: DBC files only decode a bus recording.
            QMessageBox.information(
                self, "Open File",
                "DBC files are not opened on their own. Choose them together "
                "with a .blf bus recording, or add them in the database "
                "dialog when opening the recording.",
            )
            return

        mode = "replace"
        if self._controller.measurement_count > 0:
            mode = self._ask_replace_or_add()
            if mode is None:
                return

        # Bus recordings are read and decoded before anything changes, so a
        # cancel leaves the app untouched (REQ-BUS-022, 033). Keep-signals
        # is asked only afterwards, for the same reason.
        requests = self._run_bus_flow(paths)
        if requests is None:
            self.show_status("Open cancelled.", log=False)
            return
        if not requests:
            return

        snapshots = self._collect_snapshots_if_keeping() if mode == "replace" else {}

        names = ", ".join(Path(p).name for p in paths)
        with busy_cursor(
            f"Loading {names}…", show_status=self.show_status,
            clear_status=lambda: self.statusBar().clearMessage(),
        ):
            if mode == "replace":
                result = self._controller.replace_measurements(requests)
            else:
                result = self._controller.add_measurements(requests)

        self._sync_measurements_action.setEnabled(self._controller.measurement_count >= 2)

        for notice in result.notices:
            self.show_status(notice, 10000)  # REQ-BUS-112

        if result.failed:
            lines = "\n".join(f"{Path(p).name}: {err}" for p, err in result.failed)
            QMessageBox.critical(self, "Load Error", lines)

        if mode == "replace" and result.succeeded and snapshots:
            self._restore_snapshots(snapshots)

    def _classify_signal_name(
        self, name: str, group_name: str = "", *,
        measurement_aware: bool = False,
        measurement: "object | None" = None,
    ) -> tuple[str, list]:
        """Classify *name* against the loaded file(s) for signal-restore purposes.

        Tries an exact match first, falling back to a near match
        (REQ-FILE-032/033) only when there's no exact match at all — a
        near match is never preferred over an exact one. Returns
        (status, candidates) where status is one of "exact_single",
        "exact_multiple", "near_single", "near_multiple", or "not_found".

        *measurement*, if given, scopes the search to that one
        `LoadedMeasurement`'s own channel tree only (#106 M6, REQ-FILE-093
        — a saved session's signal resolves against the same measurement
        it was captured from, not an arbitrary one), regardless of
        *measurement_aware*'s value; candidates are still returned as
        (LoadedMeasurement, SignalMetadata) tuples (always this fixed
        *measurement*), matching the measurement_aware=True shape.

        Otherwise, *measurement_aware* selects between two candidate
        shapes: False (default) returns plain SignalMetadata, searching
        only against `.mvc` restore's pre-M6 single-measurement scope.
        True returns (LoadedMeasurement, SignalMetadata) tuples, searched
        across every loaded measurement — used by the multi-file Replace
        carry-over flow (#101) to disambiguate a name matching in more
        than one loaded measurement, which a bare SignalMetadata result
        can't express.
        """
        if measurement is not None:
            candidates = [
                (measurement, meta) for meta in measurement.loader.find_signal_by_name(name)
            ]
            is_near = False
            if not candidates:
                candidates = [
                    (measurement, meta)
                    for meta in measurement.loader.find_similar_signal_by_name(name)
                ]
                is_near = True
            if group_name and candidates:
                narrowed = [c for c in candidates if c[1].group_name == group_name]
                if narrowed:
                    candidates = narrowed
        elif measurement_aware:
            candidates = self._controller.find_signal_locations_by_name(name)
            is_near = False
            if not candidates:
                candidates = self._controller.find_similar_signal_locations_by_name(name)
                is_near = True
            if group_name and candidates:
                narrowed = [c for c in candidates if c[1].group_name == group_name]
                if narrowed:
                    candidates = narrowed
        else:
            candidates = self._controller.find_signal_by_name(name)
            is_near = False
            if not candidates:
                candidates = self._controller.find_similar_signal_by_name(name)
                is_near = True
            if group_name and candidates:
                narrowed = [c for c in candidates if c.group_name == group_name]
                if narrowed:
                    candidates = narrowed
        if not candidates:
            return "not_found", []
        prefix = "near" if is_near else "exact"
        suffix = "single" if len(candidates) == 1 else "multiple"
        return f"{prefix}_{suffix}", candidates

    def _collect_snapshots_if_keeping(self) -> dict[int, list]:
        """Return {tab_index: snapshots} for every tab with active signals,
        if the user wants to keep them, else {} (REQ-PLOT-260 — all tabs,
        not just the active one)."""
        if self._controller is None or self._settings is None:
            return {}
        setting = self._settings.keep_signals_on_load
        if setting == "never":
            return {}
        tabs_with_signals = [
            i for i in range(self._controller.tab_count)
            if self._controller.tab_has_signals(i)
        ]
        if not tabs_with_signals:
            return {}
        if setting == "ask":
            reply = QMessageBox.question(
                self,
                "Keep Active Signals?",
                "Keep the currently active signals in the new measurement?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return {}
        return {i: self._controller.snapshot_tab_signals(i) for i in tabs_with_signals}

    def _collect_measurement_snapshots_if_keeping(self, measurement) -> dict[int, list]:
        """Same three keep_signals_on_load branches as _collect_snapshots_if_keeping()
        above, scoped to one measurement's own active signals (REQ-FILE-104)
        rather than every tab's — used by single-measurement Replace, not the
        whole-pool Replace flow that method serves."""
        if self._controller is None or self._settings is None:
            return {}
        setting = self._settings.keep_signals_on_load
        if setting == "never":
            return {}
        if not self._controller.measurement_has_signals(measurement):
            return {}
        if setting == "ask":
            reply = QMessageBox.question(
                self,
                "Keep Active Signals?",
                "Keep the currently active signals in the new measurement?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return {}
        return self._controller.snapshot_measurement_signals(measurement)

    def _resolve_and_confirm_snapshots(
        self,
        snapshots_by_tab: dict[int, list],
        *,
        use_group_name: bool,
    ) -> tuple[dict[int, list], list[str]]:
        """Classify every tab's snapshots by name (REQ-FILE-032/033),
        batching every near-match across every tab into ONE
        NearMatchDialog at the end rather than one per tab (REQ-FILE-036)
        — the shared logic behind both `_restore_snapshots()` (file-reload's
        "keep signals", already multi-tab, #99 M8) and
        `_resolve_config_signals()` (session restore, #106); extracted
        since the two were structurally near-identical (#106 M5).

        Always resolves with `_classify_signal_name(measurement_aware=True)`
        — resolved tuples gain a trailing `measurement` element (both real
        callers need this shape; #136 dropped the `measurement_aware`
        parameter after confirming it was always `True` in practice).
        *use_group_name* controls whether each snapshot's `group_name`
        narrows ambiguous matches — a genuine behavioral difference between
        the two callers, not accidental: session-restore's saved
        `SignalConfig.group_name` should narrow matches (`use_group_name=True`),
        while reload's live snapshot resolution never narrows by group
        (`use_group_name=False`).

        Returns (resolved_by_tab, not_found) — resolved_by_tab maps
        tab_index to a list of (snapshot, group_index, channel_index,
        measurement) tuples; not_found is every signal name that
        couldn't be resolved at all (including a declined picker/near-match).
        Showing `SignalsNotFoundDialog` is each caller's own job, since
        the two existing callers do it slightly differently (one
        dedupes/sorts first, one doesn't).
        """
        from mdf_viewer.view.near_match_dialog import NearMatchDialog
        from mdf_viewer.view.signal_group_picker_dialog import SignalGroupPickerDialog

        not_found: list[str] = []
        resolved_by_tab: dict[int, list] = {}
        pending_near_matches: list[tuple[int, object, object, bool]] = []

        for tab_index, snapshots in snapshots_by_tab.items():
            for snap in snapshots:
                group_name = snap.group_name if use_group_name else ""
                snap_measurement = getattr(snap, "measurement", None)
                status, candidates = self._classify_signal_name(
                    snap.name, group_name,
                    measurement_aware=True, measurement=snap_measurement,
                )
                if status == "exact_single":
                    resolved_by_tab.setdefault(tab_index, []).append(
                        (snap, *_candidate_indices(candidates[0], True))
                    )
                elif status == "exact_multiple":
                    dlg = SignalGroupPickerDialog(snap.name, candidates, self)
                    if dlg.exec():
                        resolved_by_tab.setdefault(tab_index, []).append(
                            (snap, *_candidate_indices(dlg.selected(), True))
                        )
                    else:
                        not_found.append(snap.name)
                elif status == "near_single":
                    pending_near_matches.append((tab_index, snap, candidates[0], True))
                elif status == "near_multiple":
                    dlg = SignalGroupPickerDialog(snap.name, candidates, self)
                    if dlg.exec():
                        pending_near_matches.append((tab_index, snap, dlg.selected(), True))
                    else:
                        not_found.append(snap.name)
                else:  # not_found
                    not_found.append(snap.name)

        if pending_near_matches:
            dlg = NearMatchDialog(
                [(snap.name, candidate) for _, snap, candidate, _ in pending_near_matches], self
            )
            checked = dlg.checked_mask() if dlg.exec() else [False] * len(pending_near_matches)
            for (tab_index, snap, candidate, item_aware), accepted in zip(pending_near_matches, checked):
                if accepted:
                    resolved_by_tab.setdefault(tab_index, []).append(
                        (snap, *_candidate_indices(candidate, item_aware))
                    )
                else:
                    not_found.append(snap.name)

        return resolved_by_tab, not_found

    def _restore_snapshots(self, snapshots_by_tab: dict[int, list]) -> None:
        """Resolve each tab's snapshots against the new file and re-add matched signals.

        Near-matches (REQ-FILE-032/033) across every tab are confirmed in
        one NearMatchDialog after all tabs have been classified, rather
        than resolving them inline per tab — see REQ-FILE-036 and
        docs/architecture.md "Near-Match Signal Resolution (#109)".
        """
        from mdf_viewer.view.signals_not_found_dialog import SignalsNotFoundDialog

        # measurement_aware=True: a multi-file Replace (#101) can load more
        # than one measurement at once, so candidates must say which
        # measurement each came from to disambiguate a name matching in
        # more than one. use_group_name=False preserves this call site's
        # long-standing behavior unchanged (see _resolve_and_confirm_snapshots'
        # own docstring for why this is an explicit switch, not a silent
        # improvement bundled into the #106 M5 refactor that extracted this).
        resolved_by_tab, not_found = self._resolve_and_confirm_snapshots(
            snapshots_by_tab, use_group_name=False,
        )

        for tab_index, resolved in resolved_by_tab.items():
            self._controller.restore_tab_signals(tab_index, resolved)

        if not_found:
            dlg = SignalsNotFoundDialog(sorted(set(not_found)), self)
            dlg.exec()

    def _replace_single_measurement(self, measurement) -> None:
        """Replace *measurement*'s underlying file only, leaving every other
        loaded measurement untouched (REQ-FILE-100..107).

        Entry point for both the File ▸ Replace Measurement submenu and the
        Measurement Info Box's "Replace…" button.
        """
        if self._controller is None or self._refuse_while_bus_flow():
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "Replace Measurement", "", _MEASUREMENT_FILE_FILTER
        )
        if not path:
            return

        from mdf_viewer.view.bus_open_flow import is_blf

        request = path
        if is_blf(path):
            # REQ-FILE-109: the bus flow runs before anything changes.
            # Replacing a BLF with itself pre-fills the databases it is
            # decoded with now (REQ-BUS-140).
            databases = getattr(measurement.loader, "databases", None)
            current = {str(measurement.loader.path): databases} if databases else None
            requests = self._run_bus_flow([path], current=current)
            if not requests:
                self.show_status("Replace cancelled.", log=False)
                return
            request = requests[0]

        snapshots = self._collect_measurement_snapshots_if_keeping(measurement)

        with busy_cursor(
            f"Loading {Path(path).name}…", show_status=self.show_status,
            clear_status=lambda: self.statusBar().clearMessage(),
        ):
            result = self._controller.replace_single_measurement(measurement, request)

        if result.failed:
            lines = "\n".join(f"{Path(p).name}: {err}" for p, err in result.failed)
            QMessageBox.critical(self, "Load Error", lines)
            return
        for notice in result.notices:
            self.show_status(notice, 10000)

        if snapshots:
            self._restore_snapshots(snapshots)

    def _on_zoom_to_fit(self) -> None:
        if self._controller is not None:
            self._controller.zoom_to_fit()

    def _on_zoom_y_to_view(self) -> None:
        if self._controller is None:
            return
        if not self._controller.zoom_y_to_view():
            self.show_status("No active signals to zoom.", log=False)

    def _on_swimlanes(self) -> None:
        if self._controller is None:
            return
        if not self._controller.swimlanes():
            self.show_status("No active signals to arrange.", log=False)

    def _on_zoom_to_cursors(self) -> None:
        if self._controller is not None:
            self._controller.zoom_to_cursors()

    def _on_undo(self) -> None:
        if self._controller is not None and not self._controller.undo():
            self.show_status("Nothing to undo.", log=False)

    def _on_redo(self) -> None:
        if self._controller is not None and not self._controller.redo():
            self.show_status("Nothing to redo.", log=False)

    def _on_cursor_mode_changed(self, mode) -> None:
        from mdf_viewer.enums import CursorMode
        self._zoom_cursors_action.setEnabled(mode == CursorMode.TWO)

    def _on_cursor_toggle(self) -> None:
        if self._controller is not None:
            self._controller.toggle_cursor()

    def _on_cursor1(self) -> None:
        if self._controller is not None:
            self._controller.press_cursor1()

    def _on_cursor2(self) -> None:
        if self._controller is not None:
            self._controller.press_cursor2()

    def _on_cursor_left(self) -> None:
        if self._controller is not None and not self._focus_in_text_widget():
            self._controller.press_left()

    def _on_cursor_right(self) -> None:
        if self._controller is not None and not self._focus_in_text_widget():
            self._controller.press_right()

    @staticmethod
    def _focus_in_text_widget() -> bool:
        from PyQt6.QtWidgets import QAbstractSpinBox, QLineEdit
        w = QApplication.focusWidget()
        return isinstance(w, (QLineEdit, QAbstractSpinBox))

    def _on_preferences(self) -> None:
        if self._settings is None:
            return
        from mdf_viewer.view.preferences_dialog import PreferencesDialog
        preview = None
        if self._controller is not None and self._controller.selected_signal is not None:
            preview = self._controller.selected_signal.metadata.name
        dlg = PreferencesDialog(
            self._settings,
            self,
            preview_name=preview,
            initial_tab_index=self._preferences_last_tab_index,
        )
        accepted = dlg.exec()
        self._preferences_last_tab_index = dlg.current_tab_index
        if accepted:
            from mdf_viewer.logging_config import configure_logging
            configure_logging(self._settings)
            if self._controller is not None:
                self._controller.refresh_cursors()
                self._controller.refresh_z_order()
                self._controller.refresh_display_names()
                self._controller.refresh_plot_background()
                self._controller.refresh_signal_browser_view_mode()
                for table in self._all_active_signals_tables():
                    table.set_shorten_names_enabled(self._settings.display_name_rule_enabled)
                    table.set_unit_column_visible(self._settings.ast_unit_column_visible)
            self.apply_keymap(self._settings.keymap, self._settings.keymap_preset_label)

    def _on_configure_display_names(self, preview_name: str) -> None:
        if self._settings is None or self._controller is None:
            return
        from mdf_viewer.view.signal_display_name_dialog import SignalDisplayNameDialog
        dlg = SignalDisplayNameDialog(self._settings, preview_name, self)
        if dlg.exec():
            self._controller.refresh_display_names()
            for table in self._all_active_signals_tables():
                table.set_shorten_names_enabled(self._settings.display_name_rule_enabled)

    def _on_shorten_names_toggled(self, enabled: bool) -> None:
        if self._settings is None or self._controller is None:
            return
        self._settings.display_name_rule_enabled = enabled
        self._controller.refresh_display_names()
        for table in self._all_active_signals_tables():
            table.set_shorten_names_enabled(enabled)

    def _on_unit_column_toggled(self, visible: bool) -> None:
        """Context-menu "Show Unit Column" (#196): one global setting,
        applied to every open tab's table (REQ-PLOT-345)."""
        if self._settings is not None:
            self._settings.ast_unit_column_visible = visible
        for table in self._all_active_signals_tables():
            table.set_unit_column_visible(visible)

    def _on_merge_y_axis_requested(self, signals: list) -> None:
        if self._controller is None:
            return
        self._controller.on_merge_y_axis_requested(signals)

    def _on_sync_y_axis_requested(self, signals: list) -> None:
        if self._controller is None:
            return
        self._controller.on_sync_y_axis_requested(signals)

    def _on_about(self) -> None:
        info = self._license_info
        if info is not None:
            expired_note = (
                f"<br><i>Update coverage expired {info.updates_until.isoformat()}</i>"
                if info.updates_expired
                else ""
            )
            license_line = (
                f"<p><b>Licensed to:</b> {info.licensee_name} "
                f"({info.tier_display}){expired_note}</p>"
            )
        else:
            license_line = "<p><i>Unregistered</i></p>"

        QMessageBox.about(
            self,
            "About MDF-Viewer",
            f"<h3>MDF-Viewer {__version__}</h3>"
            "<p>A free, open-source viewer for ASAM MDF "
            "(MDF3/MDF4) measurement data files.</p>"
            "<p>By Andreas Maus</p>"
            f'<p><a href="{_GITHUB_URL}">{_GITHUB_URL}</a></p>'
            f"{license_line}",
        )

    def _on_license(self) -> None:
        if self._license_manager is None:
            return
        dlg = LicenseDialog(self._license_manager, self._license_info, self)
        dlg.exec()  # dialog shows "restart required" on success; no state update needed here

    def closeEvent(self, event) -> None:
        if self._bus_flow is not None:
            # Closing mid-open cancels the open; the window stays (#199).
            self._bus_flow.cancel()
            event.ignore()
            return
        if self._should_prompt_save_on_close():
            path = self._controller.current_config_path if self._controller else None
            if path is not None:
                msg = f"Save updated workspace '{path.name}'?"
            else:
                msg = "Save current view as a workspace file?"
            reply = QMessageBox.question(
                self,
                "Save Workspace?",
                msg,
                QMessageBox.StandardButton.Save
                | QMessageBox.StandardButton.Discard
                | QMessageBox.StandardButton.Cancel,
            )
            if reply == QMessageBox.StandardButton.Cancel:
                event.ignore()
                return
            if reply == QMessageBox.StandardButton.Save:
                if path is not None:
                    self._save_config_to(path)
                else:
                    self._on_save_config_as()
        # A parked page (#130) left over from closing the last tab without a
        # following "New Tab" is unparented and was never deleteLater()'d —
        # left alone it's exactly the orphaned-but-alive Qt object #120
        # warns about, still wired into whatever signal/slot connections it
        # had, surviving past this window's own teardown.
        if self._parked_page is not None:
            self._parked_page.deleteLater()
            self._parked_page = None
        # The Status Message History dialog (#125) is non-modal and can be
        # left open indefinitely; QApplication's default
        # quitOnLastWindowClosed only quits once the last VISIBLE top-level
        # window closes, so leaving it open here would silently prevent the
        # app from exiting once this window closes.
        if self._status_history_dialog is not None:
            self._status_history_dialog.close()
        if self._search_dialog is not None:
            self._search_dialog.close()
        event.accept()

    def _should_prompt_save_on_close(self) -> bool:
        if not (
            self._settings is not None
            and self._settings.prompt_save_config_on_close
            and self._controller is not None
        ):
            return False
        if self._controller.active_signals:
            return True
        # An active plugin with workspace state also counts as work worth
        # saving (#190, REQ-PLUGIN-650); the hook never raises.
        hook = self._plugin_state_present_hook
        return hook is not None and hook()

    def _on_save_config(self) -> None:
        if self._controller is None:
            return
        path = self._controller.current_config_path
        if path is None:
            self._on_save_config_as()
        else:
            self._save_config_to(path)

    def _on_save_config_as(self) -> None:
        if self._controller is None:
            return
        path_str, _ = QFileDialog.getSaveFileName(
            self, "Save Workspace As", "", _MVC_FILE_FILTER
        )
        if not path_str:
            return
        self._save_config_to(Path(path_str))

    def _tab_names(self) -> list[str]:
        """Every real tab's current title, in workspace order (#106) —
        excludes the pinned "+" placeholder tab."""
        placeholder_index = self._placeholder_index()
        return [
            self._tab_widget.tabText(i)
            for i in range(self._tab_widget.count())
            if i != placeholder_index
        ]

    def _tab_page_splitter_sizes(self) -> list[tuple[int, int]]:
        """Every real *plot* tab's plot|AST divider widths, in workspace
        order (#106) — `AppController` has no access to these QSplitters
        (`MainWindow` owns the tab pages), same reasoning as
        `_plot_tab_names()`. Plot-only (#148) — a non-plot page has no
        `.sizes()` (it isn't a QSplitter), and `capture_config()` consumes
        this list in plot-only order to match, never raw tab-bar order."""
        placeholder_index = self._placeholder_index()
        return [
            tuple(self._tab_widget.widget(i).sizes())
            for i in range(self._tab_widget.count())
            if i != placeholder_index and self._is_plot_page(self._tab_widget.widget(i))
        ]

    def _save_config_to(self, path: Path) -> None:
        self._session.save_config_to(path)

    def _reset_to_single_tab(self) -> None:
        self._session.reset_to_single_tab()

    def _build_tab_skeletons(self, tab_configs: list) -> None:
        self._session.build_tab_skeletons(tab_configs)

    def _build_stripe_skeleton(self, page, stripes: list, active_stripe_index: int) -> None:
        self._session.build_stripe_skeleton(page, stripes, active_stripe_index)

    def _resolve_saved_measurements(
        self, measurement_configs: list, config_path: Path
    ) -> tuple[list, list[str]]:
        return self._session.resolve_saved_measurements(measurement_configs, config_path)

    def _confirm_missing_measurements(self, missing_paths: list[str]) -> bool:
        return self._session.confirm_missing_measurements(missing_paths)

    def open_config(self, path: Path) -> None:
        """Public entry point for opening a .mvc config file (e.g. from app.py)."""
        self._load_config(path)

    def _load_config(self, path: Path) -> None:
        self._session.load_config(path)

    def _signal_config_to_snapshot(
        self, sig, stripe_name: str = "", measurement: "object | None" = None,
    ) -> "ActiveSignalSnapshot":
        return self._session.signal_config_to_snapshot(sig, stripe_name, measurement)

    def _resolve_config_signals_for_tabs(
        self, tab_configs: list, measurements: list,
    ) -> tuple[dict[int, list], list[str]]:
        return self._session.resolve_config_signals_for_tabs(tab_configs, measurements)

    def _rebuild_recent_files(self) -> None:
        for action in self._recent_actions:
            self._file_menu.removeAction(action)
        if self._recent_sep is not None:
            self._file_menu.removeAction(self._recent_sep)
        self._recent_actions = []
        self._recent_sep = None

        if self._recent_provider is None:
            return
        paths = self._recent_provider()
        if not paths:
            return

        for path in paths:
            action = QAction(Path(path).name, self)
            action.setToolTip(str(path))
            action.triggered.connect(lambda checked, p=path: self._on_open_recent(p))
            self._file_menu.insertAction(self._preferences_action, action)
            self._recent_actions.append(action)
        self._recent_sep = self._file_menu.insertSeparator(self._preferences_action)

    def _rebuild_replace_measurement_menu(self) -> None:
        """Rebuild the File ▸ Replace Measurement submenu (REQ-FILE-100).

        Rebuilt every time the File menu opens, the same way
        _rebuild_close_measurement_menu() is, so a rename (#103) is always
        reflected and a just-closed measurement never lingers as a stale
        entry.
        """
        self._replace_measurement_menu.clear()
        measurements = [] if self._controller is None else self._controller.measurements
        # A virtual measurement has no file to browse to (#147, REQ-VMEAS-440)
        # — left off the menu entirely, same as the Measurement Info Box's
        # Replace button being disabled for it, rather than offering an
        # action that always fails after a pointless file-picker round trip.
        replaceable = [m for m in measurements if m.owner_plugin is None]
        self._replace_measurement_menu.setEnabled(bool(replaceable))
        for measurement in replaceable:
            action = self._replace_measurement_menu.addAction(measurement.label)
            action.triggered.connect(
                lambda checked=False, m=measurement: self._replace_single_measurement(m)
            )

    def _rebuild_close_measurement_menu(self) -> None:
        """Rebuild the File ▸ Close Measurement submenu (REQ-FILE-029).

        Rebuilt every time the File menu opens, the same way
        _rebuild_recent_files() is, so a rename (#103) is always reflected
        and a just-closed measurement never lingers as a stale entry.
        """
        self._close_measurement_menu.clear()
        measurements = [] if self._controller is None else self._controller.measurements
        self._close_measurement_menu.setEnabled(bool(measurements))
        for measurement in measurements:
            action = self._close_measurement_menu.addAction(measurement.label)
            action.triggered.connect(
                lambda checked=False, m=measurement: self._on_close_measurement_requested(m)
            )

    def _on_close_measurement_requested(self, measurement) -> None:
        """Close *measurement*, warning first if it still has active signals
        (REQ-FILE-028), mirroring the tab/stripe-close confirmation pattern."""
        if self._controller is None:
            return
        if self._controller.measurement_has_signals(measurement):
            reply = QMessageBox.question(
                self,
                "Close Measurement",
                f'"{measurement.label}" still has signals in it. Close anyway?',
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        label = measurement.label
        self._controller.close_measurement(measurement)
        # Already logged directly by AppController.close_measurement()
        # (REQ-FILE-120) — log=False avoids a duplicate log line.
        self.show_status(f"Closed measurement '{label}'.", log=False)

    def _update_apply_config_enabled(self) -> None:
        """Enable File ▸ Apply Config… only once at least one measurement
        is loaded (REQ-FILE-110) — recomputed lazily on the File menu's
        aboutToShow, the same lazy-refresh pattern (and the same
        controller.measurements read) used for the Replace/Close
        Measurement submenus above, rather than threading an enabled-state
        update through every measurement-pool-mutating call site."""
        measurements = [] if self._controller is None else self._controller.measurements
        self._apply_config_action.setEnabled(bool(measurements))

    def _update_import_export_labels_enabled(self) -> None:
        """Import Labels… needs a measurement to match against
        (REQ-LABEL-072); Export Labels… needs something to export
        (REQ-LABEL-073) — recomputed lazily on the File menu's aboutToShow,
        the same pattern as _update_apply_config_enabled above."""
        if self._controller is None:
            self._import_labels_action.setEnabled(False)
            self._export_labels_action.setEnabled(False)
            return
        self._import_labels_action.setEnabled(bool(self._controller.measurement_count))
        self._export_labels_action.setEnabled(bool(self._controller.active_signals))

    def _on_import_labels(self) -> None:
        if self._controller is None:
            return
        path_str, _ = QFileDialog.getOpenFileName(self, "Import Labels", "", _LAB_FILE_FILTER)
        if not path_str:
            return
        try:
            data = Path(path_str).read_bytes()
        except OSError as exc:
            QMessageBox.critical(self, "Import Labels", f"Could not read '{path_str}':\n{exc}")
            return
        try:
            result = self._controller.import_label_list(data)
        except LabelListParseError as exc:
            QMessageBox.critical(self, "Import Labels", str(exc))
            return
        if result.not_found or result.already_active:  # REQ-LABEL-051
            dialog = LabelImportResultDialog(result.not_found, result.already_active, parent=self)
            dialog.exec()
        noun = "signal" if result.added == 1 else "signals"
        self.show_status(f"{result.added} {noun} imported.")

    def _on_export_labels(self) -> None:
        if self._controller is None:
            return
        default_name = f"{self._tab_widget.tabText(self._tab_widget.currentIndex())}.lab"
        path_str, _ = QFileDialog.getSaveFileName(
            self, "Export Labels", default_name, _LAB_FILE_FILTER
        )
        if not path_str:
            return
        data = self._controller.export_label_list()
        try:
            Path(path_str).write_bytes(data)
        except OSError as exc:
            QMessageBox.critical(self, "Export Labels", f"Could not write '{path_str}':\n{exc}")
            return
        self.show_status(f"Labels exported to {Path(path_str).name}.")

    def _on_apply_config(self) -> None:
        self._session.apply_config()

    def _on_open_recent(self, path: Path) -> None:
        self.open_paths([path])
