"""Application bootstrap: creates the QApplication and wires Model, View, Controller.

This module is the only place where the three MVC layers are assembled. Keeping
the wiring here means no layer needs to import the others' construction logic.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from mdf_viewer.controller.app_controller import AppController, TabWorkspace
    from mdf_viewer.controller.interfaces import PlotAreaProtocol, SignalTableProtocol
    from mdf_viewer.settings import Settings


def _xaxis_cursor_kwargs(workspace: "TabWorkspace") -> dict:
    """CursorController's coordinate-space translation seam kwargs for an
    X-Axis Signal tab (#86) — empty (identity, matching an ordinary Plot
    tab exactly) unless *workspace* is one and has its axis signal set.
    """
    if workspace.view_type != "xaxis" or workspace.axis_signal is None:
        return {}

    from mdf_viewer.model.axis_cursor import (
        nearest_instant_by_value,
        step_by_axis_value,
        time_to_axis_render_x,
    )

    axis_signal = workspace.axis_signal

    return {
        "pin_reference_signal": lambda: axis_signal,
        "to_render_x": lambda time: time_to_axis_render_x(axis_signal, time),
        "resolve_time_at_render_x": lambda render_x, current_time: nearest_instant_by_value(
            axis_signal, render_x, current_time
        ),
        "step_value": lambda current_time, direction, amount: step_by_axis_value(
            axis_signal, current_time, direction, amount
        ),
    }


def _wire_tab(
    controller: "AppController",
    workspace: "TabWorkspace",
    settings: "Settings",
) -> None:
    """Build and attach one tab's CursorStripesView + CursorController + ZoomController.

    *workspace* must already be registered with *controller* and be the
    currently active tab — for the first tab that's the workspace
    AppController's constructor creates automatically; for every tab
    created afterward at runtime (#99), the caller registers it first via
    `controller.create_tab(plot_area, active_signals_table)` (which also
    makes it active) and passes the result here. set_cursor_controller()/
    set_zoom_controller() below both attach to controller.current_workspace,
    so this function relies on nothing else changing the active tab in
    between. Every get_active_signals/get_selected_signals callback binds to
    *workspace* specifically rather than delegating through
    controller.active_signals/selected_signals, so a background tab's
    controller keeps reading its own tab's state even while another tab is
    active — see docs/architecture.md "Main Widget Tabs (#99)".
    """
    from mdf_viewer.controller.cursor_controller import CursorController
    from mdf_viewer.controller.zoom_controller import ZoomController
    from mdf_viewer.view.cursors import CursorStripesView

    plot_area = workspace.plot
    active_signals_table = workspace.table

    # Applied explicitly rather than left to construction-time defaults: the
    # very first tab's PlotStripesArea is built in MainWindow.__init__(),
    # which itself runs before this function does, so its stripe(s) always
    # start black regardless of the persisted preference until this runs
    # (#117; Settings() itself is now constructed even earlier, at the top
    # of run(), for #126's logging setup — MainWindow just doesn't receive
    # it until later).
    plot_area.set_background(settings.plot_background_color)

    xaxis_kwargs = _xaxis_cursor_kwargs(workspace)
    cursor_view = CursorStripesView(
        to_render_x=xaxis_kwargs.get("to_render_x"),
        resolve_time_at_render_x=xaxis_kwargs.get("resolve_time_at_render_x"),
    )
    for stripe in plot_area.get_stripes():
        cursor_view.add_stripe(stripe)
    plot_area.stripe_created.connect(cursor_view.add_stripe)
    plot_area.stripe_deleted.connect(cursor_view.remove_stripe)
    workspace.cursor_stripes_view = cursor_view

    # Dragging a measurement's own X-axis row (#101) only touches that one
    # tab's PlotStripesArea view state directly; refreshing the affected
    # curves' data is cross-tab (the pool is global), so it's routed
    # through AppController rather than handled here.
    plot_area.measurement_offset_changed.connect(controller.on_measurement_offset_changed)
    # Start/end of each such drag, so AppController can announce a settled
    # offset to plugins exactly once (#189, REQ-PLUGIN-600/601).
    plot_area.measurement_offset_drag_started.connect(controller.on_measurement_offset_drag_started)
    plot_area.measurement_offset_settled.connect(controller.on_measurement_offset_settled)

    cursor_ctrl = CursorController(
        cursor_view=cursor_view,
        get_x_range=lambda: tuple(plot_area.plot_item.vb.viewRange()[0]),
        active_signals_table=active_signals_table,
        get_active_signals=lambda: workspace.active,
        get_cursor_persistent=lambda: settings.cursor_persistent,
        get_cursor_mode=lambda: settings.cursor_mode,
        get_cursor_colors=lambda: (
            settings.cursor_color_c1,
            settings.cursor_color_c2,
            settings.cursor_color_cl,
            settings.cursor_color_cr,
        ),
        get_y_range=lambda: tuple(plot_area.get_active_stripe().plot_item.vb.viewRange()[1]),
        get_show_delta_time=lambda: settings.show_delta_time_in_plot,
        get_delta_time_color=lambda: settings.delta_time_color,
        get_selected_signals=lambda: workspace.selected_signals,
        get_cursor_step_unit=lambda: settings.cursor_step_unit,
        get_cursor_value_display=lambda: settings.cursor_value_display,
        get_cursor_step_samples=lambda: settings.cursor_step_samples,
        get_cursor_step_pixels=lambda: settings.cursor_step_pixels,
        get_cursor_step_time_ms=lambda: settings.cursor_step_time_ms,
        get_x_per_pixel=lambda: plot_area.get_active_stripe().plot_item.vb.viewPixelSize()[0],
        get_active_stripe=lambda: plot_area.get_active_stripe(),
        get_axis_signal=lambda: workspace.axis_signal,
        **xaxis_kwargs,
    )
    controller.set_cursor_controller(cursor_ctrl)
    # Order matters: the view's own active-stripe bookkeeping must update
    # before CursorController re-triggers update_delta_time() off of it.
    plot_area.active_stripe_changed.connect(cursor_view.set_active_stripe)
    plot_area.active_stripe_changed.connect(cursor_ctrl.on_active_stripe_changed)

    zoom_ctrl = ZoomController(
        plot_area=plot_area,
        get_active_signals=lambda: workspace.active,
        get_max_steps=lambda: settings.max_undo_steps,
    )
    controller.set_zoom_controller(zoom_ctrl)


def _add_new_tab(
    controller: "AppController",
    plot_area: "PlotAreaProtocol",
    active_signals_table: "SignalTableProtocol",
    settings: "Settings",
) -> None:
    """Register and wire a tab created at runtime via MainWindow's "+"/New Tab (#99).

    Injected into MainWindow as its tab factory (window.set_tab_factory) —
    MainWindow builds the view widgets and calls this to do the
    controller-side half, mirroring _wire_tab's use for the first tab.
    """
    workspace = controller.create_tab(plot_area, active_signals_table)
    _wire_tab(controller, workspace, settings)


def _add_new_xaxis_tab(
    controller: "AppController",
    plot_area: "PlotAreaProtocol",
    active_signals_table: "SignalTableProtocol",
    axis_signal,
    settings: "Settings",
) -> None:
    """Register and wire a new X-Axis Signal tab (#86) — mirrors
    _add_new_tab(), injected as MainWindow's xaxis tab factory
    (window.set_xaxis_tab_factory) for both runtime creation and
    `.mvc` restore (WorkspaceSessionController.build_tab_skeletons()).
    """
    workspace = controller.create_xaxis_tab(plot_area, active_signals_table, axis_signal)
    _wire_tab(controller, workspace, settings)


def run(argv: list[str]) -> int:
    """Create the QApplication, build the MVC graph, and start the event loop.

    Returns the application's exit code.
    """
    import logging
    import sys
    from pathlib import Path

    from PyQt6.QtCore import QSize, Qt
    from PyQt6.QtGui import QFont, QIcon, QPainter, QPixmap
    from PyQt6.QtWidgets import QApplication, QMessageBox, QSplashScreen

    from mdf_viewer import __version__
    from mdf_viewer.controller.app_controller import AppController
    from mdf_viewer.errors import MdfLoadError
    from mdf_viewer.license.license_manager import LicenseManager
    from mdf_viewer.logging_config import configure_logging, install_excepthook
    from mdf_viewer.model.mdf_loader import MdfLoader
    from mdf_viewer.plugin_api.loader import PluginLoader, resolve_plugins_dir
    from mdf_viewer.plugin_api.workspace_state import (
        PluginWorkspaceState, recording_deactivation_hooks,
    )
    from mdf_viewer.settings import Settings
    from mdf_viewer.view.main_window import MainWindow

    # Constructed first, and logging configured immediately after, so as
    # much of startup as possible (MainWindow/AppController construction,
    # plugin loading) runs under logging/crash capture (#126).
    settings = Settings()
    configure_logging(settings)
    install_excepthook()
    logger = logging.getLogger("mdf_viewer.app")
    logger.info("MDF-Viewer %s starting", __version__)

    if sys.platform == "win32":
        # Without an explicit AppUserModelID, Windows shows python.exe's icon
        # in the taskbar (instead of the window icon) when run unfrozen.
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "mdf-viewer.mdf-viewer"
        )

    def _build_splash_pixmap() -> QPixmap:
        # QPixmap(path) on a multi-resolution .ico picks the *smallest* embedded
        # frame (16x16 here) with no way to request a bigger one; scaling that up
        # to 96x96 is what made the splash icon blurry (#85). QIcon lets us ask
        # for the icon at its largest embedded size (256x256) and downscale from
        # there instead. The whole pixmap is also built at the screen's actual
        # device pixel ratio so it renders crisply on HiDPI displays too.
        icons_dir = Path(__file__).parent / "resources" / "icons"
        dpr = QApplication.primaryScreen().devicePixelRatio()

        icon_logical = 96
        icon_physical = round(icon_logical * dpr)
        icon = (
            QIcon(str(icons_dir / "app_icon.ico"))
            .pixmap(QSize(256, 256))
            .scaled(
                icon_physical,
                icon_physical,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )
        icon.setDevicePixelRatio(dpr)

        logical_w, logical_h = 360, 140
        pixmap = QPixmap(round(logical_w * dpr), round(logical_h * dpr))
        pixmap.setDevicePixelRatio(dpr)
        pixmap.fill(Qt.GlobalColor.white)

        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawPixmap(22, 22, icon)

        text_x = 22 + round(icon.width() / dpr) + 20
        painter.setFont(QFont(painter.font().family(), 16, QFont.Weight.Bold))
        painter.drawText(text_x, 60, "MDF-Viewer")
        painter.setFont(QFont(painter.font().family(), 10))
        painter.drawText(text_x, 82, f"Version {__version__}")
        painter.end()

        return pixmap

    app = QApplication(argv)

    splash = QSplashScreen(_build_splash_pixmap())
    splash.show()
    app.processEvents()

    window = MainWindow()

    license_manager = LicenseManager()
    license_info = license_manager.load_stored()
    window.set_license(license_info, license_manager)

    loader = MdfLoader()
    controller = AppController(
        loader=loader,
        signal_browser=window.signal_browser,
        plot_area=window.plot_area,
        active_signals_table=window.active_signals_table,
        measurement_info_box=window.measurement_info_box,
        signal_info_box=window.signal_info_box,
        settings=settings,
    )
    window.set_recent_files_provider(settings.get_and_prune)

    _wire_tab(controller, controller.current_workspace, settings)
    window.set_tab_factory(
        lambda plot_area, table: _add_new_tab(controller, plot_area, table, settings)
    )
    window.set_xaxis_tab_factory(
        lambda plot_area, table, axis_signal: _add_new_xaxis_tab(
            controller, plot_area, table, axis_signal, settings
        )
    )

    plugin_loader = PluginLoader(
        app=controller,
        plugins_dir=resolve_plugins_dir(settings),
        main_window=window,
        app_version=__version__,
        # PluginContext._tab_name(index) is only ever called with a
        # workspace index (all_workspaces() enumeration) — _plot_tab_names()
        # filters out non-plot tabs to match that index space, unlike
        # _tab_names() (all tab-bar positions), which .mvc capture uses
        # separately (#148).
        tab_name_provider=lambda i: window._plot_tab_names()[i],
        settings=settings,
    )
    plugin_loader.load_all()
    # Rescan/Reload (#150) let a plugin activated after this point actually
    # appear/update without restarting — set_controller() below still takes
    # the first snapshot of controller.plugin_registry, but MainWindow
    # refreshes it again itself after every Rescan/Reload from here on.
    # Plugin workspace state in .mvc files (#190) — queried live, so it
    # follows Rescan/Reload/enable/disable without re-wiring.
    plugin_workspace_state = PluginWorkspaceState(plugin_loader.active_plugins)
    # Reload and Disable record a plugin's state just before deactivating
    # it, so its work isn't dropped from the next save (REQ-PLUGIN-646).
    reload_plugin, set_plugin_enabled = recording_deactivation_hooks(
        plugin_workspace_state,
        plugin_loader.reload_one,
        plugin_loader.set_enabled,
        plugin_loader.active_plugin_names_for,
    )
    window.set_plugin_loader_hooks(
        rescan=plugin_loader.rescan,
        reload_plugin=reload_plugin,
        active_plugin_names=plugin_loader.active_plugin_names,
        list_packages=plugin_loader.list_packages,
        set_plugin_enabled=set_plugin_enabled,
        active_plugin_names_for=plugin_loader.active_plugin_names_for,
        collect_plugin_state=plugin_workspace_state.collect,
        restore_plugin_state=plugin_workspace_state.restore,
        plugin_state_present=plugin_workspace_state.has_state,
    )

    window.set_settings(settings)
    window.set_controller(controller)

    # Apply the persisted display-name-shortening setting — set_settings()/
    # set_controller() only store references, they don't sync it in (#89).
    controller.refresh_display_names()
    window.active_signals_table.set_shorten_names_enabled(settings.display_name_rule_enabled)
    window.apply_keymap(settings.keymap, settings.keymap_preset_label)

    window.show()
    splash.finish(window)

    # Load a file passed on the command line (e.g. via file association).
    if len(argv) > 1:
        path = Path(argv[1])
        if path.is_file():
            if path.suffix.lower() == ".mvc":
                window.open_config(path)
            else:
                try:
                    controller.load_file(path)
                except MdfLoadError as exc:
                    QMessageBox.critical(window, "Load Error", str(exc))

    exit_code = app.exec()
    logger.info("MDF-Viewer shutting down")
    plugin_loader.deactivate_all()
    return exit_code
