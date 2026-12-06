"""BusOpenFlow — turn a list of opened paths into controller open requests (#199).

Every `.blf` path is read once under a cancellable progress dialog
(REQ-BUS-020–022), then decoded with the DBC files the user confirms in the
database dialog (REQ-BUS-023, 030–039). The result is handed to the
controller as an `OpenRequest` carrying the finished loader, or the read
error. `.dbc` paths in the same selection pre-fill the dialog and are not
opened themselves (REQ-BUS-036); every other path passes through unchanged.

View-side on purpose: it shows dialogs. It never touches the controller or
the measurement pool, so cancelling leaves the app exactly as it was
(REQ-BUS-022, 033).
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QDialog, QProgressDialog, QWidget

from mdf_viewer.controller.app_controller import OpenRequest
from mdf_viewer.errors import BlfReadCancelled, BlfReadError, DbcLoadError, NoFramesMatchedError
from mdf_viewer.model.blf_loader import BlfLoader
from mdf_viewer.model.blf_reader import BlfRecording, read_blf

logger = logging.getLogger(__name__)

BLF_SUFFIX = ".blf"
DBC_SUFFIX = ".dbc"

DatabaseList = list[tuple[str, int | None]]


def is_blf(path: str | os.PathLike) -> bool:
    return Path(path).suffix.lower() == BLF_SUFFIX


def is_dbc(path: str | os.PathLike) -> bool:
    return Path(path).suffix.lower() == DBC_SUFFIX


class BusOpenFlow:
    """One open operation's bus-recording handling."""

    def __init__(
        self,
        settings=None,
        parent: QWidget | None = None,
        *,
        read: Callable[..., BlfRecording] = read_blf,
        build: Callable[[BlfRecording, DatabaseList], BlfLoader] = BlfLoader.build,
    ) -> None:
        self._settings = settings
        self._parent = parent
        self._read = read
        self._build = build
        self._cancel_requested = False
        self._progress: QProgressDialog | None = None

    # ------------------------------------------------------------------
    # Public
    # ------------------------------------------------------------------

    def cancel(self) -> None:
        """Cancel the running read, e.g. because the window is closing."""
        self._cancel_requested = True
        if self._progress is not None:
            self._progress.cancel()

    def prepare(
        self,
        paths: Sequence[str | os.PathLike],
        *,
        current: Mapping[str, DatabaseList] | None = None,
    ) -> list[str | os.PathLike | OpenRequest] | None:
        """Return the open requests for *paths*, in order, without `.dbc`
        entries; or None when the user cancelled (nothing was changed).

        *current* maps a recording path to the databases it is decoded with
        right now; it pre-fills that recording's dialog first (REQ-BUS-140).
        """
        selected_dbcs = [os.path.abspath(p) for p in paths if is_dbc(p)]
        items = [p for p in paths if not is_dbc(p)]
        blf_count = sum(1 for p in items if is_blf(p))
        current = {_key(p): v for p, v in (current or {}).items()}

        result: list[str | os.PathLike | OpenRequest] = []
        applied: DatabaseList | None = None
        remaining = blf_count
        for item in items:
            if not is_blf(item):
                result.append(item)
                continue
            remaining -= 1
            path = str(item)
            request = self._prepare_one(
                path, selected_dbcs, current.get(_key(path)), applied,
                offer_use_for_all=remaining > 0 and applied is None,
            )
            if request is None:
                _close_prepared(result)
                return None
            req, use_for_all = request
            if use_for_all:
                applied = req.loader.databases if req.loader is not None else None
            result.append(req)
        return result

    def prepare_saved(
        self, items: Sequence[tuple[str, DatabaseList, Sequence[str]]]
    ) -> list[OpenRequest] | None:
        """Prepare recordings restored from a saved session (REQ-FILE-062).

        Each item is (recording path, saved databases that still exist,
        saved databases that are missing). A recording whose saved list is
        complete and decodes it opens with no dialog; one with a missing,
        unreadable or non-matching DBC, or with no saved list at all, shows
        the database dialog. Returns one OpenRequest per item, in order, or
        None when the user cancelled (loaders already built are closed).
        """
        result: list[OpenRequest] = []
        for path, databases, missing in items:
            request = self._prepare_saved_one(str(path), list(databases), list(missing))
            if request is None:
                _close_prepared(result)
                return None
            result.append(request)
        return result

    def _prepare_saved_one(
        self, path: str, databases: DatabaseList, missing: list[str]
    ) -> OpenRequest | None:
        try:
            recording = self._read_with_progress(path)
        except BlfReadCancelled:
            return None
        except BlfReadError as exc:
            logger.warning("Reading '%s' failed: %s", path, exc)
            return OpenRequest(path, error=exc)

        error = None
        if databases and not missing:
            try:
                loader = self._build(recording, databases)
            except (DbcLoadError, NoFramesMatchedError) as exc:
                error = str(exc)
            else:
                self._remember(path, databases)
                return OpenRequest(path, loader=loader)
        elif not databases and not missing:
            # Nothing saved for it (e.g. a located file that replaced an
            # MDF entry): the ordinary pre-fill applies.
            databases, missing = self._prefill(path, [], None)
        answer = self._dialog_loop(recording, databases, missing, error, False)
        return None if answer is None else answer[0]

    # ------------------------------------------------------------------
    # One recording
    # ------------------------------------------------------------------

    def _prepare_one(
        self,
        path: str,
        selected_dbcs: list[str],
        current: DatabaseList | None,
        applied: DatabaseList | None,
        *,
        offer_use_for_all: bool,
    ) -> tuple[OpenRequest, bool] | None:
        try:
            recording = self._read_with_progress(path)
        except BlfReadCancelled:
            return None
        except BlfReadError as exc:
            logger.warning("Reading '%s' failed: %s", path, exc)
            return OpenRequest(path, error=exc), False

        if applied is not None:
            # "Use for all remaining" (REQ-BUS-038): no dialog unless the
            # list decodes nothing here or a DBC can't be read (REQ-BUS-039).
            try:
                loader = self._build(recording, applied)
            except (DbcLoadError, NoFramesMatchedError) as exc:
                return self._dialog_loop(recording, applied, [], str(exc), False)
            self._remember(path, applied)
            return OpenRequest(path, loader=loader), False

        databases, missing = self._prefill(path, selected_dbcs, current)
        return self._dialog_loop(recording, databases, missing, None, offer_use_for_all)

    def _dialog_loop(
        self,
        recording: BlfRecording,
        databases: DatabaseList,
        missing: list[str],
        error: str | None,
        offer_use_for_all: bool,
    ) -> tuple[OpenRequest, bool] | None:
        """Show the database dialog until its list builds or it is cancelled;
        a retry reuses the frames already read (REQ-BUS-024)."""
        while True:
            answer = self.ask_databases(
                recording, databases, missing=missing, error=error,
                offer_use_for_all=offer_use_for_all,
            )
            if answer is None:
                _close_recording(recording)
                return None
            databases, use_for_all = answer
            missing = []
            try:
                loader = self._build(recording, databases)
            except (DbcLoadError, NoFramesMatchedError) as exc:
                error = str(exc)  # REQ-BUS-113, REQ-BUS-115: the dialog stays open
                continue
            self._remember(recording.path, databases)
            return OpenRequest(recording.path, loader=loader), use_for_all

    def ask_databases(
        self,
        recording: BlfRecording,
        databases: DatabaseList,
        *,
        missing: list[str],
        error: str | None,
        offer_use_for_all: bool,
    ) -> tuple[DatabaseList, bool] | None:
        """Show the database dialog; (list, use for all) or None if cancelled."""
        from mdf_viewer.view.bus_database_dialog import BusDatabaseDialog

        dialog = BusDatabaseDialog(
            recording, databases, missing=missing, error=error,
            offer_use_for_all=offer_use_for_all, parent=self._parent,
        )
        try:
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return None
            return dialog.databases(), dialog.use_for_all()
        finally:
            dialog.deleteLater()

    # ------------------------------------------------------------------
    # Pre-fill (REQ-BUS-034–036, 140)
    # ------------------------------------------------------------------

    def _prefill(
        self, path: str, selected_dbcs: list[str], current: DatabaseList | None
    ) -> tuple[DatabaseList, list[str]]:
        if current is not None:
            candidates = list(current)
        elif selected_dbcs:
            candidates = [(p, None) for p in selected_dbcs]
        else:
            folder = _folder_dbcs(path)
            if len(folder) == 1:
                candidates = [(folder[0], None)]
            else:
                candidates = self._remembered(path)
        present = [(p, c) for p, c in candidates if Path(p).is_file()]
        missing = [p for p, _ in candidates if not Path(p).is_file()]
        return present, missing

    def _remembered(self, path: str) -> DatabaseList:
        if self._settings is None:
            return []
        for_recording = self._settings.bus_databases_for(path)
        if for_recording is not None:
            return for_recording
        return self._settings.last_bus_databases

    def _remember(self, path: str, databases: DatabaseList) -> None:
        if self._settings is not None:
            self._settings.remember_bus_databases(path, databases)

    # ------------------------------------------------------------------
    # Reading with progress (REQ-BUS-021)
    # ------------------------------------------------------------------

    def _read_with_progress(self, path: str) -> BlfRecording:
        progress = QProgressDialog(
            f"Reading {Path(path).name}…", "Cancel", 0, 1000, self._parent
        )
        progress.setWindowTitle("Open Bus Recording")
        progress.setWindowModality(Qt.WindowModality.ApplicationModal)
        progress.setMinimumDuration(0)
        progress.setAutoClose(False)
        progress.setAutoReset(False)
        progress.setValue(0)
        progress.show()
        QApplication.processEvents()
        self._progress = progress
        last = 0.0

        def on_progress(done: int, total: int) -> None:
            nonlocal last
            now = time.monotonic()
            if now - last < 0.05:
                return
            last = now
            if total > 0:
                progress.setValue(min(1000, int(done * 1000 / total)))
            QApplication.processEvents()

        def is_cancelled() -> bool:
            return self._cancel_requested or progress.wasCanceled()

        try:
            if self._cancel_requested:
                raise BlfReadCancelled(path)
            return self._read(path, progress=on_progress, is_cancelled=is_cancelled)
        finally:
            self._progress = None
            progress.close()
            progress.deleteLater()


def _key(path: str | os.PathLike) -> str:
    return os.path.normcase(os.path.abspath(path))


def _folder_dbcs(path: str) -> list[str]:
    folder = Path(path).parent
    try:
        return sorted(str(p) for p in folder.iterdir() if p.is_file() and is_dbc(p))
    except OSError:
        return []


def _close_recording(recording: BlfRecording) -> None:
    close = getattr(recording.store, "close", None)
    if close is not None:
        close()


def _close_prepared(items: list) -> None:
    """Release loaders already built in an operation that is now cancelled."""
    for item in items:
        if isinstance(item, OpenRequest) and item.loader is not None:
            item.loader.close()
