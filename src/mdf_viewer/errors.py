"""Application-level exception types.

Defined here so both the model and the view can import a shared error class
without either layer depending on the other.
"""


class MdfLoadError(Exception):
    """Raised when an MDF file cannot be opened or read.

    The controller/view should catch this and present the message to the user;
    the application must never crash on malformed or incomplete MDF content.
    """


class ConfigLoadError(Exception):
    """Raised when a .mvc config file cannot be parsed or is structurally invalid."""


class LabelListParseError(Exception):
    """Raised when a .lab label list file is not structurally valid."""


class BlfReadError(MdfLoadError):
    """Raised when a BLF bus recording cannot be read at all (#199, REQ-BUS-111).

    A subclass of MdfLoadError so every existing load-failure path (error
    dialog, LoadResult.failed) handles it with no special case. A file that
    is damaged *partway through* does not raise this — it opens with the
    frames read so far (REQ-BUS-112).
    """


class BlfReadCancelled(Exception):
    """Raised when the user cancels reading a BLF recording (#199, REQ-BUS-022).

    Deliberately *not* an MdfLoadError: a cancel is not a failure and must
    never be reported in a load-error dialog.
    """


class DbcLoadError(Exception):
    """Raised when a DBC database file cannot be read or parsed (#199, REQ-BUS-113).

    Not an MdfLoadError: it is reported in the database dialog, which stays
    open so the user can correct the list, not as a failed measurement.
    """


class NoFramesMatchedError(Exception):
    """Raised when the chosen databases decode none of a recording's frames (#199, REQ-BUS-115)."""
