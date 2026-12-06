"""ViewerConfig — pure-data snapshot of a saved viewer session (#106: a full
workspace snapshot across every tab, every stripe, and every loaded
measurement, not just the single active tab and first measurement).

No Qt, no PyQtGraph.  Serialized to/from JSON by ConfigManager.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class VirtualRef:
    """Identifies the virtual measurement a saved signal belongs to (#190):
    its owning plugin's `Plugin.name` and the measurement's registered label
    (REQ-PLUGIN-630) — not its shown label, which can be disambiguated or
    renamed. A saved reference carrying one is written with
    `measurement_index == -1`, which every reader treats as "not a real
    measurement"."""

    plugin: str
    measurement: str


@dataclass(frozen=True)
class SignalConfig:
    """Display state for one active signal."""

    name: str
    group_name: str
    color: tuple[int, int, int]
    line_width: int
    line_style: str
    display_mode: str
    marker_shape: str
    step_mode: bool
    enum_display_table: bool
    enum_display_cursor: bool
    enum_display_yaxis: bool
    # Position within its tab's saved workspace (#106) — index into that
    # TabConfig's own stripes/ViewerConfig's measurements. Default 0 matches
    # today's single-stripe/single-measurement behavior for files saved
    # before #106.
    stripe_index: int = 0
    measurement_index: int = 0
    # Whether the signal's curve/axis were shown or hidden when saved (#133).
    # Defaults True so a file saved before this field existed loads every
    # signal visible (REQ-FILE-067 forward-compat convention).
    visible: bool = True
    # Set for a signal from a virtual measurement (#190); measurement_index
    # is then -1 and is not used.
    virtual: VirtualRef | None = None


@dataclass(frozen=True)
class StripeConfig:
    """One plot stripe's saved layout (#106, #97/#100)."""

    name: str
    size: int


@dataclass(frozen=True)
class SignalRef:
    """A saved reference to one specific active signal — its name plus
    which of the session's measurements it came from (#106, REQ-FILE-093).

    Used wherever a saved tab needs to point back at a specific signal
    (zoom Y-range, axis grouping, selection) instead of a bare name —
    a bare name is ambiguous whenever the same channel name is active
    from two different loaded measurements in the same tab.
    """

    name: str
    measurement_index: int
    # Set for a signal from a virtual measurement (#190); measurement_index
    # is then -1 and is not used.
    virtual: VirtualRef | None = None


@dataclass(frozen=True)
class TabConfig:
    """One tab's complete saved workspace (#106, #99)."""

    name: str
    stripes: tuple[StripeConfig, ...]
    active_stripe_index: int
    signals: tuple[SignalConfig, ...]
    x_range: tuple[float, float]
    y_ranges: tuple[tuple[SignalRef, tuple[float, float]], ...]
    merged_groups: tuple[tuple[SignalRef, ...], ...]  # each inner tuple = one merged group
    synced_groups: tuple[tuple[SignalRef, ...], ...]  # each inner tuple = one synced group
    cursor_mode: str                                  # "HIDDEN" | "ONE" | "TWO"
    cursor_positions: tuple[float, float]
    selected_signal: SignalRef | None
    # Per-tab plot|AST divider width and the AST's own column widths
    # (#106) — genuinely new capture points beyond the original
    # REQ-FILE-090 scope, folded in after live-testing surfaced the gap.
    page_splitter_sizes: tuple[int, int] = (500, 260)
    ast_column_widths: tuple[int, ...] = ()
    # "plot" for a normal Plot tab, "xaxis" for an X-Axis Signal tab (#86),
    # or a plugin-registered tab type's type_id for a non-plot tab (#148,
    # REQ-PLUGIN-350). Defaults "plot" so a file saved before this field
    # existed loads every tab as Plot (REQ-FILE-067 forward-compat
    # convention). A non-plot tab's own fields above are all set to their
    # empty value on capture — its content doesn't survive the round-trip,
    # only its existence/name/type. An "xaxis" tab, by contrast, captures
    # full parity via the fields above plus axis_signal below.
    view_type: str = "plot"
    # The axis signal (#86, REQ-XAXIS-080) — only set for an "xaxis" tab.
    # None for forward-compat with a file saved before this field existed,
    # matching every other optional TabConfig field's convention above.
    axis_signal: SignalRef | None = None


@dataclass(frozen=True)
class DatabaseConfig:
    """One DBC file decoding a bus recording (#199, REQ-FILE-062)."""

    path: str                 # raw — abs or relative, not yet resolved
    channel: int | None       # bus channel, or None for "All channels"


@dataclass(frozen=True)
class MeasurementConfig:
    """One loaded measurement's saved state (#106, #101/#102/#103)."""

    path: str                                         # raw — abs or relative, not yet resolved
    label: str
    offset_s: float
    #: The database list a bus recording was decoded with (#199), in list
    #: order; empty for MDF files.
    databases: tuple[DatabaseConfig, ...] = ()


@dataclass(frozen=True)
class VirtualMeasurementConfig:
    """One virtual measurement's saved settings (#190, REQ-PLUGIN-640):
    identified by (plugin, registered_label); `label` is the label shown in
    the application at save time."""

    plugin: str
    registered_label: str
    label: str
    offset_s: float


@dataclass(frozen=True)
class PluginStateConfig:
    """One plugin's saved workspace state (#190, REQ-PLUGIN-611), keyed by
    its `Plugin.name`. `folder` is only used to name the plugin package in
    messages (REQ-PLUGIN-621); `state` is opaque JSON-safe data."""

    plugin: str
    folder: str
    state: dict


@dataclass(frozen=True)
class ViewerConfig:
    """Complete snapshot of an active viewer session — every tab, every
    stripe, and every loaded measurement (#106)."""

    format_version: str
    measurements: tuple[MeasurementConfig, ...]
    # None when no real measurement was Primary at save time — either none
    # were loaded, or the Primary was itself virtual (#147, REQ-VMEAS-040
    # allows this in-session; there is no saved measurement slot to point
    # a virtual Primary's index at).
    primary_measurement_index: int | None
    measurements_synchronized: bool
    tabs: tuple[TabConfig, ...]
    active_tab_index: int
    # Display-name-shortening rule *parameters* used by this session — not
    # whether the rule is enabled, which stays governed solely by Preferences.
    display_name_separator: str
    display_name_direction: str                       # "left" | "right"
    display_name_segments: int
    # Opaque to everything except MainWindow, which captures/applies them —
    # keeps window/splitter geometry out of the Model/Controller's vocabulary.
    window_geometry: dict | None = None                # {x, y, width, height, maximized}
    splitter_sizes: dict | None = None                 # {left, right, content, outer, left_panel, info_drawer}
    # Plugin workspace state and virtual measurements (#190). Both empty in
    # a file saved before 2.1 (REQ-FILE-067).
    plugin_state: tuple[PluginStateConfig, ...] = ()
    virtual_measurements: tuple[VirtualMeasurementConfig, ...] = ()
