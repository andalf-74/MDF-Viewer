"""BusDatabaseDialog — choose the DBC files decoding a bus recording (#199).

Lists DBC files with a bus-channel setting each, lets the user add, remove
and reorder them, and previews live how much of the recording the list
decodes (REQ-BUS-030–032). Pure UI: the open flow (bus_open_flow) decides
what to pre-fill and what to do with the result.
"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from mdf_viewer.errors import DbcLoadError
from mdf_viewer.model.blf_reader import BlfRecording
from mdf_viewer.model.bus_database import load_dbc
from mdf_viewer.model.bus_matching import match_recording

DBC_FILE_FILTER = "DBC Databases (*.dbc);;All Files (*)"
ALL_CHANNELS = "All channels"
_PATH_ROLE = Qt.ItemDataRole.UserRole


class BusDatabaseDialog(QDialog):
    """The database dialog for one recording."""

    def __init__(
        self,
        recording: BlfRecording,
        databases: list[tuple[str, int | None]],
        *,
        missing: list[str] = (),
        error: str | None = None,
        offer_use_for_all: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._recording = recording
        self._channels = recording.store.channels()
        self._total_frames = recording.store.total_frames()
        name = Path(recording.path).name
        self.setWindowTitle(f"Databases for {name}")
        self.setMinimumWidth(560)

        layout = QVBoxLayout(self)
        channels = ", ".join(f"CAN{c}" for c in self._channels) or "none"
        intro = QLabel(
            f"<b>{name}</b>: {self._total_frames:,} CAN frames on {channels}.<br>"
            "Choose the DBC files that decode it. Earlier files take precedence; "
            "a file set to one channel takes precedence over one set to all channels."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        self._error_label = QLabel()
        self._error_label.setWordWrap(True)
        self._error_label.setStyleSheet("color: #c0392b;")
        self._error_label.setVisible(bool(error))
        self._error_label.setText(error or "")
        layout.addWidget(self._error_label)

        self._missing_label = QLabel()
        self._missing_label.setWordWrap(True)
        if missing:
            self._missing_label.setText(
                "Not found, left out: " + ", ".join(Path(p).name for p in missing)
            )
            self._missing_label.setToolTip("\n".join(missing))
        self._missing_label.setVisible(bool(missing))
        layout.addWidget(self._missing_label)

        row = QHBoxLayout()
        self._table = QTableWidget(0, 2)
        self._table.setHorizontalHeaderLabels(["DBC file", "Bus channel"])
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.verticalHeader().setVisible(False)
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self._table.itemSelectionChanged.connect(self._update_buttons)
        row.addWidget(self._table, 1)

        buttons = QVBoxLayout()
        self._add_btn = QPushButton("Add…")
        self._remove_btn = QPushButton("Remove")
        self._up_btn = QPushButton("Move Up")
        self._down_btn = QPushButton("Move Down")
        self._add_btn.clicked.connect(self._on_add)
        self._remove_btn.clicked.connect(self._on_remove)
        self._up_btn.clicked.connect(lambda: self._move(-1))
        self._down_btn.clicked.connect(lambda: self._move(+1))
        for b in (self._add_btn, self._remove_btn, self._up_btn, self._down_btn):
            buttons.addWidget(b)
        buttons.addStretch(1)
        row.addLayout(buttons)
        layout.addLayout(row)

        self._preview_label = QLabel()
        self._preview_label.setWordWrap(True)
        layout.addWidget(self._preview_label)

        self._use_for_all = QCheckBox("Use these databases for all remaining recordings")
        self._offer_use_for_all = offer_use_for_all
        self._use_for_all.setVisible(offer_use_for_all)
        layout.addWidget(self._use_for_all)

        self._button_box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self._button_box.button(QDialogButtonBox.StandardButton.Ok).setText("Open")
        self._button_box.accepted.connect(self.accept)
        self._button_box.rejected.connect(self.reject)
        layout.addWidget(self._button_box)

        for path, channel in databases:
            self._append_row(path, channel)
        self._refresh()

    # ------------------------------------------------------------------
    # Result
    # ------------------------------------------------------------------

    def databases(self) -> list[tuple[str, int | None]]:
        """The list as shown: (DBC path, bus channel or None), in order."""
        result = []
        for r in range(self._table.rowCount()):
            path = self._table.item(r, 0).data(_PATH_ROLE)
            combo: QComboBox = self._table.cellWidget(r, 1)
            result.append((path, combo.currentData()))
        return result

    def use_for_all(self) -> bool:
        return self._offer_use_for_all and self._use_for_all.isChecked()

    def preview_text(self) -> str:
        return self._preview_label.text()

    # ------------------------------------------------------------------
    # Editing
    # ------------------------------------------------------------------

    def add_databases(self, paths: list[str]) -> None:
        """Append *paths* (skipping ones already listed), set to all channels."""
        listed = {p for p, _ in self.databases()}
        for path in paths:
            if path not in listed:
                self._append_row(path, None)
                listed.add(path)
        self._refresh()

    def _on_add(self) -> None:
        start = str(Path(self._recording.path).parent)
        paths, _ = QFileDialog.getOpenFileNames(self, "Add DBC Files", start, DBC_FILE_FILTER)
        if paths:
            self.add_databases(paths)

    def _on_remove(self) -> None:
        row = self._table.currentRow()
        if row >= 0:
            self._table.removeRow(row)
            self._refresh()

    def _move(self, step: int) -> None:
        row = self._table.currentRow()
        target = row + step
        if row < 0 or not 0 <= target < self._table.rowCount():
            return
        items = self.databases()
        items[row], items[target] = items[target], items[row]
        self._table.setRowCount(0)
        for path, channel in items:
            self._append_row(path, channel)
        self._table.selectRow(target)
        self._refresh()

    def _append_row(self, path: str, channel: int | None) -> None:
        r = self._table.rowCount()
        self._table.insertRow(r)
        item = QTableWidgetItem(Path(path).name)
        item.setData(_PATH_ROLE, path)
        item.setToolTip(path)
        self._table.setItem(r, 0, item)
        combo = QComboBox()
        combo.addItem(ALL_CHANNELS, None)
        for ch in self._channels:
            combo.addItem(f"CAN{ch}", ch)
        if channel is not None and channel not in self._channels:
            # A remembered channel this recording doesn't have: keep it
            # visible rather than silently widening it to all channels.
            combo.addItem(f"CAN{channel} (not in recording)", channel)
        index = combo.findData(channel)
        combo.setCurrentIndex(index if index >= 0 else 0)
        combo.currentIndexChanged.connect(self._refresh)
        self._table.setCellWidget(r, 1, combo)

    # ------------------------------------------------------------------
    # Preview
    # ------------------------------------------------------------------

    def _refresh(self) -> None:
        self._update_buttons()
        self._update_preview()

    def _update_buttons(self) -> None:
        row = self._table.currentRow()
        count = self._table.rowCount()
        self._remove_btn.setEnabled(row >= 0)
        self._up_btn.setEnabled(row > 0)
        self._down_btn.setEnabled(0 <= row < count - 1)
        self._button_box.button(QDialogButtonBox.StandardButton.Ok).setEnabled(count > 0)

    def _update_preview(self) -> None:
        """Live share of decoded frames (REQ-BUS-032); a DBC that can't be
        parsed is named here instead (REQ-BUS-113)."""
        listed = self.databases()
        if not listed:
            self._preview_label.setText("Add at least one DBC file.")
            return
        parsed = []
        for path, channel in listed:
            try:
                parsed.append((load_dbc(path), channel))
            except DbcLoadError as exc:
                self._preview_label.setText(f"<span style='color:#c0392b'>{exc}</span>")
                return
        plan = match_recording(self._recording.store, parsed)
        text = (
            f"Decodes {plan.decoded_share:.1%} of the CAN frames "
            f"({plan.decoded_frames:,} of {plan.total_frames:,}) "
            f"into {len(plan.groups)} message groups."
        )
        if plan.unmatched_ids:
            text += f" {plan.unmatched_ids} IDs stay undecoded."
        self._preview_label.setText(text)
