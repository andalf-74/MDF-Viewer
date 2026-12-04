"""PluginWorkspaceState — saving and restoring plugins' workspace state (#190).

Qt-free orchestration between the active plugins' ``save_workspace_state()``
/ ``restore_workspace_state()`` hooks and the ``plugin_state`` section of a
``.mvc`` workspace. It never lets a plugin hook's exception escape: a save, a
restore and the close prompt always complete (REQ-PLUGIN-624).

One map, ``_kept``, covers every case where saved state is written back
without asking the plugin, until the next ``restore()`` clears it:
- a plugin that wasn't active when the workspace was restored (REQ-PLUGIN-620);
- a plugin whose ``restore_workspace_state()`` raised: its loaded state is
  written back unchanged (REQ-PLUGIN-623);
- a plugin disabled mid-session: its state recorded just before
  (REQ-PLUGIN-646).

A plugin reloaded mid-session instead gets its state straight back: it is
taken just before the reload and handed to the fresh copy's
``restore_workspace_state()`` (REQ-PLUGIN-647).

State is deep-copied whenever it crosses into or out of a plugin, so a
plugin that mutates its dict and then raises can't corrupt what is kept.
"""

from __future__ import annotations

import copy
import logging
from typing import TYPE_CHECKING, Callable

from mdf_viewer.json_safe import is_json_safe
from mdf_viewer.model.viewer_config import PluginStateConfig

if TYPE_CHECKING:
    from mdf_viewer.plugin_api.plugin import Plugin

logger = logging.getLogger("mdf_viewer.plugin_api")


class PluginWorkspaceState:
    def __init__(self, active_plugins: Callable[[], "list[tuple[Plugin, str]]"]) -> None:
        """*active_plugins* returns ``(instance, folder)`` for every active
        plugin, queried live (PluginLoader.active_plugins)."""
        self._active_plugins = active_plugins
        self._kept: dict[str, PluginStateConfig] = {}
        # Names whose kept entry was recorded at a mid-session disable
        # (REQ-PLUGIN-646) — not yet in any file, so they count for the
        # close prompt (REQ-PLUGIN-650).
        self._recorded: set[str] = set()

    # -- save --------------------------------------------------------------

    def collect(self) -> tuple[tuple[PluginStateConfig, ...], list[str]]:
        """State for a workspace save: ``(entries, warnings)``.

        Active plugins not in the kept map are asked; kept entries are
        written as they are (REQ-PLUGIN-611/620/623/646). A plugin whose hook
        raises or returns an invalid value is left out, logged, and named in
        a warning (REQ-PLUGIN-622).
        """
        entries: list[PluginStateConfig] = []
        warnings: list[str] = []
        for plugin, folder in self._active_plugins():
            if plugin.name in self._kept:
                continue
            state, error = self._ask(plugin)
            if error:
                warnings.append(f"Plugin '{plugin.name}': its data could not be saved ({error}).")
            elif state is not None:
                entries.append(PluginStateConfig(plugin=plugin.name, folder=folder, state=state))
        entries.extend(
            PluginStateConfig(plugin=k.plugin, folder=k.folder, state=copy.deepcopy(k.state))
            for k in self._kept.values()
        )
        return tuple(entries), warnings

    def has_state(self) -> bool:
        """True when an active plugin not in the kept map has state to save,
        or a plugin disabled this session had state recorded (REQ-PLUGIN-650).
        State kept from a loaded workspace is already in its file, so it
        doesn't count; a hook that raises counts as no state."""
        if any(name in self._kept for name in self._recorded):
            return True
        for plugin, _folder in self._active_plugins():
            if plugin.name in self._kept:
                continue
            state, _error = self._ask(plugin)
            if state is not None:
                return True
        return False

    # -- restore -----------------------------------------------------------

    def restore(self, states: "tuple[PluginStateConfig, ...]") -> list[str]:
        """Hand a loaded workspace's state to the active plugins.

        Every active plugin's ``restore_workspace_state()`` is called exactly
        once, with its saved dict or None (REQ-PLUGIN-612). Entries for
        plugins that aren't active, and the loaded state of plugins whose
        restore raised, are kept for later saves. Returns report lines for
        the user (REQ-PLUGIN-621/623).
        """
        self._kept = {}
        self._recorded = set()
        by_name: dict[str, PluginStateConfig] = {}
        for entry in states:
            by_name.setdefault(entry.plugin, entry)
        report: list[str] = []

        for plugin, _folder in self._active_plugins():
            entry = by_name.pop(plugin.name, None)
            state = copy.deepcopy(entry.state) if entry is not None else None
            try:
                plugin.restore_workspace_state(state)
            except Exception:
                logger.exception("Plugin '%s' failed to restore its workspace state", plugin.name)
                report.append(f"Plugin '{plugin.name}' failed to restore its data.")
                if entry is not None:
                    self._kept[plugin.name] = entry

        for entry in by_name.values():
            self._kept[entry.plugin] = entry
            folder = f" (folder '{entry.folder}')" if entry.folder else ""
            report.append(
                f"Data for plugin '{entry.plugin}'{folder} was kept but not restored: "
                "the plugin is not active."
            )
        return report

    # -- mid-session disable / reload ---------------------------------------

    def state_before_reload(self, name: str) -> "PluginStateConfig | None":
        """The state to hand back to *name* after a reload (REQ-PLUGIN-647):
        a kept entry if there is one (e.g. its last restore failed), else
        what the plugin returns now; None when it has nothing."""
        if name in self._kept:
            return self._kept[name]
        for plugin, folder in self._active_plugins():
            if plugin.name == name:
                state, _error = self._ask(plugin)
                if state is not None:
                    return PluginStateConfig(plugin=name, folder=folder, state=state)
                return None
        return None

    def restore_after_reload(self, name: str, entry: "PluginStateConfig | None") -> None:
        """Hand *entry* to the freshly reloaded *name* (REQ-PLUGIN-647).

        On success the plugin is asked normally from then on. When the
        plugin isn't active after the reload (it failed to come back), or
        its restore raises, *entry* is kept for later saves instead, exactly
        like a disabled plugin's or a failed restore's state
        (REQ-PLUGIN-623/646)."""
        if entry is None:
            self._kept.pop(name, None)
            return
        plugin = next((p for p, _f in self._active_plugins() if p.name == name), None)
        if plugin is None:
            self._kept[name] = entry
            return
        try:
            plugin.restore_workspace_state(copy.deepcopy(entry.state))
        except Exception:
            logger.exception("Plugin '%s' failed to restore its workspace state after reload", name)
            self._kept[name] = entry
            return
        self._kept.pop(name, None)

    def record_before_deactivate(self, name: str) -> None:
        """Record *name*'s state just before it is disabled
        (REQ-PLUGIN-646). An entry already kept for it stays as it is; a
        plugin with no state, or whose hook fails, records nothing."""
        if name in self._kept:
            return
        for plugin, folder in self._active_plugins():
            if plugin.name != name:
                continue
            state, _error = self._ask(plugin)
            if state is not None:
                self._kept[name] = PluginStateConfig(plugin=name, folder=folder, state=state)
                self._recorded.add(name)
            return

    # -- helpers -----------------------------------------------------------

    @staticmethod
    def _ask(plugin: "Plugin") -> "tuple[dict | None, str | None]":
        """``(state, error)`` from *plugin*.save_workspace_state(): a deep
        copy of a valid dict, None for "nothing to save", or an error text."""
        try:
            state = plugin.save_workspace_state()
        except Exception:
            logger.exception("Plugin '%s' failed to save its workspace state", plugin.name)
            return None, "it raised an error"
        if state is None:
            return None, None
        if not isinstance(state, dict) or not is_json_safe(state):
            logger.error(
                "Plugin '%s' returned workspace state that is not a JSON-serializable dict",
                plugin.name,
            )
            return None, "its data is not JSON-serializable"
        return copy.deepcopy(state), None


def recording_deactivation_hooks(
    workspace_state: PluginWorkspaceState,
    reload_one: "Callable[[str], bool]",
    set_enabled: "Callable[[str, bool], object]",
    active_plugin_names_for: "Callable[[str], list[str]]",
) -> "tuple[Callable[[str], bool], Callable[[str, bool], object]]":
    """Wrap PluginLoader.reload_one/set_enabled for #190: Disable records
    each deactivated plugin's state for later saves (REQ-PLUGIN-646); Reload
    hands the plugin's state to its fresh copy (REQ-PLUGIN-647). Returns
    ``(reload_one, set_enabled)`` with the same signatures, for
    MainWindow.set_plugin_loader_hooks()."""

    def reload_plugin(name: str) -> bool:
        entry = workspace_state.state_before_reload(name)
        ok = reload_one(name)
        workspace_state.restore_after_reload(name, entry)
        return ok

    def set_plugin_enabled(folder: str, enabled: bool):
        if not enabled:
            for name in active_plugin_names_for(folder):
                workspace_state.record_before_deactivate(name)
        return set_enabled(folder, enabled)

    return reload_plugin, set_plugin_enabled
