"""Plugin — the base class a plugin author implements against (#72).

``PluginContext`` (``plugin_api.context``) is what a plugin *receives*;
``Plugin`` is what a plugin author *writes*. ``activate(context)`` is the
only place a plugin can ever register anything (menu actions, dock
widgets, event subscriptions), so it is mandatory; ``deactivate()`` and
the five event handler methods are optional, since the base class's own
``start()``/``stop()`` lifecycle entry points (called by the future
plugin loader, #74) already handle auto-wiring and teardown regardless
of what a plugin overrides.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from mdf_viewer.plugin_api.context import PluginContext

logger = logging.getLogger("mdf_viewer.plugin_api")

# EventBus signal name -> Plugin handler method name (#70's five events,
# plus #147's measurement_closed, #162's measurement_updated, and #189's
# measurement_added/measurement_offset_changed).
_EVENT_HANDLER_NAMES = {
    "file_loaded": "on_file_loaded",
    "signal_added": "on_signal_added",
    "signal_removed": "on_signal_removed",
    "selection_changed": "on_selection_changed",
    "cursor_moved": "on_cursor_moved",
    "measurement_closed": "on_measurement_closed",
    "measurement_updated": "on_measurement_updated",
    "measurement_added": "on_measurement_added",
    "measurement_offset_changed": "on_measurement_offset_changed",
}


class Plugin:
    """Base class for a plugin (REQ-PLUGIN-160-190).

    Metadata (``name``/``version``/``description``/``author``) is declared
    as plain class attributes on a subclass. ``context``/``_active`` are
    likewise class-level defaults rather than instance attributes set in
    ``__init__`` — a subclass needs no constructor of its own, and one that
    defines ``__init__`` doesn't have to remember to call
    ``super().__init__()`` for lifecycle state to exist.
    """

    name: str = ""
    version: str = ""
    description: str = ""
    author: str = ""

    context: "PluginContext | None" = None
    _active: bool = False

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if not cls.name:
            raise ValueError(f"{cls.__name__} must set a non-empty 'name'")

    # ------------------------------------------------------------------
    # Plugin-author-facing hooks
    # ------------------------------------------------------------------

    def activate(self, context: "PluginContext") -> None:
        """Called once, when the plugin is loaded (REQ-PLUGIN-170).

        Mandatory — the only place a plugin can ever register a menu
        action, a dock widget, or an event subscription.
        """
        raise NotImplementedError(f"{type(self).__name__} must implement activate()")

    def deactivate(self) -> None:
        """Called once, when the plugin is unloaded (REQ-PLUGIN-171). Optional."""

    def on_file_loaded(self, event: Any) -> None:
        """Override to receive `file_loaded` events (REQ-PLUGIN-180/181)."""

    def on_signal_added(self, event: Any) -> None:
        """Override to receive `signal_added` events (REQ-PLUGIN-180/181)."""

    def on_signal_removed(self, event: Any) -> None:
        """Override to receive `signal_removed` events (REQ-PLUGIN-180/181)."""

    def on_selection_changed(self, event: Any) -> None:
        """Override to receive `selection_changed` events (REQ-PLUGIN-180/181)."""

    def on_cursor_moved(self, event: Any) -> None:
        """Override to receive `cursor_moved` events (REQ-PLUGIN-180/181)."""

    def on_measurement_closed(self, event: Any) -> None:
        """Override to receive `measurement_closed` events (#147, REQ-PLUGIN-302).

        Fires for any measurement close, real or virtual — broadcast, not
        targeted; check `event.is_virtual` and your own bookkeeping to tell
        whether this was a measurement your plugin contributed.
        """

    def on_measurement_updated(self, event: Any) -> None:
        """Override to receive `measurement_updated` events (#162, REQ-PLUGIN-531).

        Fires whenever a virtual measurement's channel tree gains or loses
        a signal after registration (`event.signal_name`, `event.change`)
        — broadcast, not targeted, the same as `on_measurement_closed`.
        """

    def on_measurement_added(self, event: Any) -> None:
        """Override to receive `measurement_added` events (#189, REQ-PLUGIN-590).

        Fires whenever a measurement enters the pool, with its view
        (`event.measurement`, including its `key`). Not replayed for
        measurements already loaded when the plugin activates — read
        `context.measurements` in `activate()` for those.
        """

    def on_measurement_offset_changed(self, event: Any) -> None:
        """Override to receive `measurement_offset_changed` events (#189, REQ-PLUGIN-600).

        Fires once when a measurement's time offset settles at a new value
        (at the end of an axis-row drag), with a fresh view carrying it.
        """

    # ------------------------------------------------------------------
    # Workspace state (#190) — called directly by the application, not
    # event handlers (deliberately absent from _EVENT_HANDLER_NAMES).
    # ------------------------------------------------------------------

    def save_workspace_state(self) -> "dict | None":
        """Override to store state in a saved workspace (REQ-PLUGIN-610).

        Return a JSON-serializable dict (str keys throughout, no NaN or
        Infinity), or None to contribute nothing. Called on every save of a
        workspace, and by the save-on-close prompt to decide whether there
        is unsaved work (REQ-PLUGIN-650). A raise or an invalid value drops
        this plugin's state from that save with a warning (REQ-PLUGIN-622).
        """
        return None

    def restore_workspace_state(self, state: "dict | None") -> None:
        """Override to restore state from a loaded workspace (REQ-PLUGIN-612).

        Called exactly once per Load Workspace / Apply Config, with the dict
        saved under this plugin's name, or None when the workspace holds
        nothing for it — None means "reset". Runs after the workspace's real
        measurements are loaded and before any tab is rebuilt or signal
        placed (REQ-PLUGIN-613): read channels and re-register virtual
        measurements here, but don't place signals.
        """

    @property
    def is_active(self) -> bool:
        return self._active

    # ------------------------------------------------------------------
    # Framework-facing lifecycle entry points — called by the future
    # plugin loader (#74), never by a plugin itself.
    # ------------------------------------------------------------------

    def start(self, context: "PluginContext") -> bool:
        """Activate this plugin. Idempotent. Returns True on success.

        On failure, tears down whatever *context* had already recorded
        before ``activate()`` raised (REQ-PLUGIN-172) — otherwise a
        partial registration/subscription from a failed activation would
        leak forever, since a plugin that never became active is never
        later passed to stop().
        """
        if self._active:
            return True
        self.context = context
        try:
            self.activate(context)
        except Exception:
            logger.exception("Plugin '%s' failed to activate", self.name)
            context._teardown()
            self.context = None
            return False
        self._auto_wire_events(context)
        self._active = True
        return True

    def stop(self) -> None:
        """Deactivate this plugin. Idempotent — no-op if not active.

        Always tears down and resets lifecycle state, even if
        deactivate() or teardown itself raises, so bookkeeping never
        desyncs from reality (REQ-PLUGIN-171/172's "exactly once").
        """
        if not self._active:
            return
        context = self.context
        assert context is not None
        try:
            self.deactivate()
        except Exception:
            logger.exception("Plugin '%s' failed to deactivate", self.name)
        finally:
            try:
                context._teardown()
            except Exception:
                logger.exception("Plugin '%s' failed to tear down", self.name)
            finally:
                self.context = None
                self._active = False

    def _auto_wire_events(self, context: "PluginContext") -> None:
        for event_name, handler_name in _EVENT_HANDLER_NAMES.items():
            if getattr(type(self), handler_name) is not getattr(Plugin, handler_name):
                context.subscribe(event_name, getattr(self, handler_name))
