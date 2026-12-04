"""Tests for PluginWorkspaceState (#190 M4) — Qt-free, fake plugins only."""

from __future__ import annotations

import pytest

from mdf_viewer.model.viewer_config import PluginStateConfig
from mdf_viewer.plugin_api.plugin import Plugin
from mdf_viewer.plugin_api.workspace_state import PluginWorkspaceState


def _plugin(name: str, *, save=None, save_raises=False, restore_raises=False):
    """A Plugin instance whose hooks record calls and return *save*."""

    class _P(Plugin):
        name = "placeholder"

        def activate(self, context):
            pass

        def save_workspace_state(self):
            self.save_calls += 1
            if save_raises:
                raise RuntimeError("boom")
            return save

        def restore_workspace_state(self, state):
            self.restored.append(state)
            if restore_raises:
                if isinstance(state, dict):
                    state["mutated"] = True
                raise RuntimeError("boom")

    _P.name = name
    p = _P()
    p.save_calls = 0
    p.restored = []
    return p


class _Active:
    """Mutable active-plugin list standing in for PluginLoader.active_plugins."""

    def __init__(self, *plugins):
        self.items = [(p, p.name.lower() + "_folder") for p in plugins]

    def __call__(self):
        return list(self.items)


def _cfg(name, state, folder=None):
    return PluginStateConfig(plugin=name, folder=folder or name.lower() + "_folder", state=state)


# -- save hooks on the base class ---------------------------------------------

@pytest.mark.requirement("REQ-PLUGIN-610")
def test_base_plugin_save_returns_none_and_restore_is_a_noop() -> None:
    class Bare(Plugin):
        name = "Bare"

        def activate(self, context):
            pass

    p = Bare()
    assert p.save_workspace_state() is None
    p.restore_workspace_state({"x": 1})
    p.restore_workspace_state(None)


# -- collect ---------------------------------------------------------------

@pytest.mark.requirement("REQ-PLUGIN-611")
def test_collect_stores_non_none_state_with_folder() -> None:
    a = _plugin("A", save={"k": [1, 2]})
    b = _plugin("B", save=None)
    ws = PluginWorkspaceState(_Active(a, b))

    entries, warnings = ws.collect()

    assert entries == (_cfg("A", {"k": [1, 2]}),)
    assert warnings == []


@pytest.mark.requirement("REQ-PLUGIN-622")
@pytest.mark.parametrize("save, raises", [
    (None, True),
    ([1, 2], False),
    ({1: "int key"}, False),
    ({"x": float("nan")}, False),
    ({"x": object()}, False),
])
def test_collect_drops_failing_or_invalid_state_with_warning(save, raises) -> None:
    bad = _plugin("Bad", save=save, save_raises=raises)
    good = _plugin("Good", save={"ok": True})
    ws = PluginWorkspaceState(_Active(bad, good))

    entries, warnings = ws.collect()

    assert [e.plugin for e in entries] == ["Good"]
    assert len(warnings) == 1 and "Bad" in warnings[0]


def test_collect_returns_a_copy_the_plugin_cannot_mutate_later() -> None:
    shared = {"list": [1]}
    ws = PluginWorkspaceState(_Active(_plugin("A", save=shared)))
    (entry,), _ = ws.collect()
    shared["list"].append(2)
    assert entry.state == {"list": [1]}


# -- restore ---------------------------------------------------------------

@pytest.mark.requirement("REQ-PLUGIN-612")
def test_restore_calls_every_active_plugin_once_with_its_state_or_none() -> None:
    a, b = _plugin("A"), _plugin("B")
    ws = PluginWorkspaceState(_Active(a, b))

    report = ws.restore((_cfg("A", {"v": 1}),))

    assert a.restored == [{"v": 1}]
    assert b.restored == [None]
    assert report == []


@pytest.mark.requirement("REQ-PLUGIN-620")
def test_restore_keeps_state_of_inactive_plugin_and_writes_it_back() -> None:
    a = _plugin("A", save={"a": 1})
    ws = PluginWorkspaceState(_Active(a))

    ws.restore((_cfg("Gone", {"g": 1}, folder="gone_dir"),))
    entries, _ = ws.collect()

    assert _cfg("Gone", {"g": 1}, folder="gone_dir") in entries
    assert _cfg("A", {"a": 1}) in entries


@pytest.mark.requirement("REQ-PLUGIN-621")
def test_restore_reports_kept_state_naming_the_folder() -> None:
    ws = PluginWorkspaceState(_Active())
    report = ws.restore((_cfg("Gone", {"g": 1}, folder="gone_dir"),))
    assert len(report) == 1
    assert "Gone" in report[0] and "gone_dir" in report[0]


@pytest.mark.requirement("REQ-PLUGIN-623")
def test_failed_restore_writes_back_loaded_state_unchanged_without_asking() -> None:
    a = _plugin("A", save={"new": 1}, restore_raises=True)
    ws = PluginWorkspaceState(_Active(a))

    report = ws.restore((_cfg("A", {"orig": 1}),))
    entries, warnings = ws.collect()

    assert len(report) == 1 and "A" in report[0]
    assert entries == (_cfg("A", {"orig": 1}),)  # not mutated by the plugin
    assert a.save_calls == 0
    assert warnings == []


@pytest.mark.requirement("REQ-PLUGIN-624")
def test_failed_restore_does_not_stop_other_plugins() -> None:
    a = _plugin("A", restore_raises=True)
    b = _plugin("B")
    ws = PluginWorkspaceState(_Active(a, b))
    ws.restore((_cfg("A", {}), _cfg("B", {"b": 1})))
    assert b.restored == [{"b": 1}]


def test_failed_restore_with_no_saved_state_keeps_nothing() -> None:
    a = _plugin("A", save={"later": 1}, restore_raises=True)
    ws = PluginWorkspaceState(_Active(a))
    ws.restore(())
    entries, _ = ws.collect()
    assert entries == (_cfg("A", {"later": 1}),)


def test_restore_clears_previously_kept_state() -> None:
    ws = PluginWorkspaceState(_Active())
    ws.restore((_cfg("Gone", {"g": 1}),))
    ws.restore(())
    assert ws.collect() == ((), [])


def test_restore_passes_a_copy_to_the_plugin() -> None:
    a = _plugin("A")
    ws = PluginWorkspaceState(_Active(a))
    entry = _cfg("A", {"list": [1]})
    ws.restore((entry,))
    a.restored[0]["list"].append(2)
    assert entry.state == {"list": [1]}


# -- has_state -------------------------------------------------------------

@pytest.mark.requirement("REQ-PLUGIN-650")
def test_has_state_true_only_when_an_active_plugin_returns_state() -> None:
    a = _plugin("A", save=None)
    active = _Active(a)
    ws = PluginWorkspaceState(active)
    assert ws.has_state() is False
    active.items.append((_plugin("B", save={"x": 1}), "b"))
    assert ws.has_state() is True


@pytest.mark.requirement("REQ-PLUGIN-650")
def test_has_state_ignores_raising_hook_and_kept_state() -> None:
    ws = PluginWorkspaceState(_Active(_plugin("A", save_raises=True)))
    ws.restore((_cfg("Gone", {"g": 1}),))
    assert ws.has_state() is False


# -- record_before_deactivate ----------------------------------------------

@pytest.mark.requirement("REQ-PLUGIN-646")
def test_record_before_deactivate_keeps_state_after_plugin_goes_away() -> None:
    a = _plugin("A", save={"work": 1})
    active = _Active(a)
    ws = PluginWorkspaceState(active)

    ws.record_before_deactivate("A")
    active.items.clear()
    entries, _ = ws.collect()

    assert entries == (_cfg("A", {"work": 1}),)


@pytest.mark.requirement("REQ-PLUGIN-646")
def test_recorded_state_is_used_instead_of_asking_a_reactivated_plugin() -> None:
    a = _plugin("A", save={"work": 1})
    ws = PluginWorkspaceState(_Active(a))
    ws.record_before_deactivate("A")
    a.save_calls = 0

    entries, _ = ws.collect()

    assert entries == (_cfg("A", {"work": 1}),)
    assert a.save_calls == 0


def test_record_before_deactivate_keeps_an_existing_entry() -> None:
    a = _plugin("A", save={"new": 1}, restore_raises=True)
    ws = PluginWorkspaceState(_Active(a))
    ws.restore((_cfg("A", {"orig": 1}),))
    ws.record_before_deactivate("A")
    assert ws.collect()[0] == (_cfg("A", {"orig": 1}),)


def test_record_before_deactivate_with_no_state_or_unknown_plugin_records_nothing() -> None:
    ws = PluginWorkspaceState(_Active(_plugin("A", save=None), _plugin("B", save_raises=True)))
    ws.record_before_deactivate("A")
    ws.record_before_deactivate("B")
    ws.record_before_deactivate("Nobody")
    assert ws.collect()[0] == ()


# -- recording_deactivation_hooks (REQ-PLUGIN-646) ----------------------------

def _hooks(active):
    from mdf_viewer.plugin_api.workspace_state import recording_deactivation_hooks

    ws = PluginWorkspaceState(active)
    calls = []

    def reload_one(name):
        calls.append(("reload", name))
        active.items = [(p, f) for p, f in active.items if p.name != name]
        return True

    def set_enabled(folder, enabled):
        calls.append(("enabled", folder, enabled))
        if not enabled:
            active.items = [(p, f) for p, f in active.items if f != folder]
        return "result"

    def names_for(folder):
        return [p.name for p, f in active.items if f == folder]

    reload_plugin, set_plugin_enabled = recording_deactivation_hooks(ws, reload_one, set_enabled, names_for)
    return ws, calls, reload_plugin, set_plugin_enabled


def _reloading(active, fresh, *, ok=True):
    """reload_one stand-in: replaces the plugin named like *fresh* with
    *fresh* (or removes it when *ok* is False)."""
    def reload_one(name):
        active.items = [(p, f) for p, f in active.items if p.name != name]
        if ok:
            active.items.append((fresh, fresh.name.lower() + "_folder"))
        return ok
    return reload_one


def _reload_hook(active, reload_one):
    from mdf_viewer.plugin_api.workspace_state import recording_deactivation_hooks
    ws = PluginWorkspaceState(active)
    hook, _ = recording_deactivation_hooks(ws, reload_one, lambda f, e: None, lambda f: [])
    return ws, hook


@pytest.mark.requirement("REQ-PLUGIN-647")
def test_reload_hands_state_to_fresh_copy_and_then_asks_it_normally() -> None:
    old = _plugin("A", save={"work": 1})
    fresh = _plugin("A", save={"work": 2})
    active = _Active(old)
    ws, reload_plugin = _reload_hook(active, _reloading(active, fresh))

    assert reload_plugin("A") is True

    assert fresh.restored == [{"work": 1}]
    assert ws.collect()[0] == (_cfg("A", {"work": 2}),)
    assert fresh.save_calls == 1


@pytest.mark.requirement("REQ-PLUGIN-647")
def test_reload_with_no_state_restores_nothing() -> None:
    old, fresh = _plugin("A", save=None), _plugin("A", save=None)
    active = _Active(old)
    ws, reload_plugin = _reload_hook(active, _reloading(active, fresh))
    reload_plugin("A")
    assert fresh.restored == []
    assert ws.collect()[0] == ()


@pytest.mark.requirement("REQ-PLUGIN-647")
def test_failed_reload_keeps_state_for_later_saves() -> None:
    old = _plugin("A", save={"work": 1})
    active = _Active(old)
    ws, reload_plugin = _reload_hook(active, _reloading(active, None, ok=False))

    assert reload_plugin("A") is False
    assert ws.collect()[0] == (_cfg("A", {"work": 1}),)


@pytest.mark.requirement("REQ-PLUGIN-647")
def test_reload_whose_restore_raises_keeps_state_unchanged() -> None:
    old = _plugin("A", save={"work": 1})
    fresh = _plugin("A", save={"other": 1}, restore_raises=True)
    active = _Active(old)
    ws, reload_plugin = _reload_hook(active, _reloading(active, fresh))

    reload_plugin("A")

    assert ws.collect()[0] == (_cfg("A", {"work": 1}),)
    assert fresh.save_calls == 0


@pytest.mark.requirement("REQ-PLUGIN-647")
def test_reload_hands_back_a_previously_kept_entry_and_clears_it_on_success() -> None:
    """A plugin whose restore failed at load: after a reload (e.g. fixed
    code) the kept blob is retried on the fresh copy."""
    old = _plugin("A", restore_raises=True)
    fresh = _plugin("A", save={"fixed": 1})
    active = _Active(old)
    ws, reload_plugin = _reload_hook(active, _reloading(active, fresh))
    ws.restore((_cfg("A", {"orig": 1}),))

    reload_plugin("A")

    assert fresh.restored == [{"orig": 1}]
    assert ws.collect()[0] == (_cfg("A", {"fixed": 1}),)


@pytest.mark.requirement("REQ-PLUGIN-646")
def test_disable_hook_records_every_plugin_of_the_folder() -> None:
    a, b = _plugin("A", save={"a": 1}), _plugin("B", save={"b": 1})
    active = _Active(a, b)
    active.items = [(a, "suite"), (b, "suite")]
    ws, calls, _, set_plugin_enabled = _hooks(active)

    assert set_plugin_enabled("suite", False) == "result"
    assert calls == [("enabled", "suite", False)]
    assert ws.collect()[0] == (
        _cfg("A", {"a": 1}, folder="suite"), _cfg("B", {"b": 1}, folder="suite"),
    )


def test_enable_hook_records_nothing() -> None:
    a = _plugin("A", save={"a": 1})
    active = _Active(a)
    ws, calls, _, set_plugin_enabled = _hooks(active)
    set_plugin_enabled("a_folder", True)
    assert a.save_calls == 0
    assert calls == [("enabled", "a_folder", True)]


@pytest.mark.requirement("REQ-PLUGIN-650")
def test_has_state_counts_state_recorded_at_a_mid_session_disable() -> None:
    a = _plugin("A", save={"work": 1})
    active = _Active(a)
    ws = PluginWorkspaceState(active)
    ws.record_before_deactivate("A")
    active.items.clear()

    assert ws.has_state() is True

    ws.restore(())
    assert ws.has_state() is False
