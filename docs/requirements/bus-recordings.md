# Requirements: Bus Recordings (BLF + DBC)

Part of the `docs/requirements/` collection — the single source of truth for
*what* the application does. This file covers opening Vector BLF bus
recordings and decoding their CAN frames into signals using one or more DBC
databases, so that a bus recording becomes an ordinary measurement alongside
MDF files (#199, scoped by the #195 spike and a grill-me recorded on #199),
including J1939 transport-protocol reassembly (#203, grill-me recorded on
#203).

**Out of scope here:**
- How a loaded measurement is handled once it is open. That is the same for
  every measurement and stays governed by `file-handling.md` (opening,
  Replace/Add, recent files, `.mvc` sessions) and `plotting.md` (curves,
  cursors, invalid-sample gaps).
- Showing undecoded frames as raw byte signals: #200.
- A streaming frame store for very large recordings: #201.
- MDF invalidation bits: #202.
- Transport protocols other than J1939-21 TP — J1939 Extended TP (ETP),
  J1939-22 (J1939 on CAN FD) and ISO-TP (ISO 15765-2): #206.
- LIN, FlexRay and Ethernet decoding.
- Screen layout (`docs/ui.md`) and module structure (`docs/api.md`).

**Conventions:** requirements are numbered `REQ-BUS-NNN`, grouped by
sub-topic with gaps left for insertion. Each testable statement is tagged
inline so it can be cited from an issue or a test via
`@pytest.mark.requirement("REQ-BUS-NNN")`.

---

## Supported Recordings

The application opens Vector BLF (`.blf`) files as measurements, using the
same entry points as MDF files (`file-handling.md` REQ-FILE-011)
[REQ-BUS-010]. Classical CAN frames and CAN FD frames in a BLF file are
decoded into signals [REQ-BUS-011]. Frames of every other bus type (LIN,
FlexRay, Ethernet and others) are skipped, and their number per bus type is
reported in the measurement's file-level information (REQ-BUS-101)
[REQ-BUS-012]. Error frames, bus statistics objects and BLF object types the
application does not recognise are skipped during decoding
[REQ-BUS-013].

## Opening Flow

Opening a BLF file first reads every frame in the file, before any database
is chosen [REQ-BUS-020]. While the file is read, the application shows its
progress and stays responsive, and the read can be cancelled [REQ-BUS-021].
Cancelling the read leaves every loaded measurement, tab and setting exactly
as it was before the open began [REQ-BUS-022]. When the read finishes, the
database dialog (below) appears; confirming it decodes the recording with
the chosen databases and adds it as a measurement [REQ-BUS-023]. A retry
after a database error (REQ-BUS-113, REQ-BUS-115) reopens the database dialog
using the frames already read, with no second read of the file
[REQ-BUS-024].

## Database Dialog

Every interactive opening of a BLF file shows a database dialog listing the
DBC files that will decode it, which the user can add to, remove from,
reorder and confirm [REQ-BUS-030]. Each listed DBC file has a bus-channel
setting offering "All channels" plus each bus channel actually present in
the recording, defaulting to "All channels" [REQ-BUS-031]. The dialog shows
a live preview of the share of the recording's CAN frames that the current
database list decodes, updated whenever the list or a channel setting
changes [REQ-BUS-032]. Cancelling the database dialog cancels the open,
with the same effect as REQ-BUS-022 [REQ-BUS-033].

The dialog opens pre-filled. If the BLF file's own folder contains exactly
one DBC file, the list holds that file. Otherwise the list holds the
database set last confirmed for that same recording (REQ-BUS-130), and if
there is none, the database set most recently confirmed for any recording
[REQ-BUS-034]. A remembered DBC file that no longer exists on disk is left
out of the pre-filled list, and the dialog names it as missing
[REQ-BUS-035]. DBC files chosen in the same File ▸ Open selection as one or
more BLF files are used as the pre-filled list for those BLF files, taking
precedence over REQ-BUS-034, and are not opened as measurements themselves
[REQ-BUS-036].

When several BLF files are opened in one operation, each gets its own
database dialog [REQ-BUS-037]. Each of those dialogs offers a "Use these
databases for all remaining recordings" option; choosing it applies the
confirmed list and channel settings to every remaining BLF file in that
operation, with no further dialog [REQ-BUS-038]. A remaining file that the
applied list decodes none of the frames of gets its own database dialog,
as in REQ-BUS-115 [REQ-BUS-039]. A file opened with an applied list is
remembered like a confirmed one (REQ-BUS-130).

## Database Assignment and Precedence

A recording can be decoded with several DBC files at once [REQ-BUS-040]. A
DBC file assigned to a specific bus channel decodes frames on that channel
only; a DBC file set to "All channels" decodes frames on every channel
[REQ-BUS-041]. When more than one listed DBC file defines a message matching
a frame, a DBC file assigned to that frame's specific channel takes
precedence over one set to "All channels"; among DBC files of equal
standing, the one listed earlier in the dialog takes precedence
[REQ-BUS-042].

## Message Matching

A frame is matched to a DBC message marked as J1939 using the frame's PGN and
source address, ignoring the priority bits [REQ-BUS-050]. When no J1939
message matches a frame's PGN and source address, the frame is matched to a
J1939 message with the same PGN and any source address [REQ-BUS-051]. A frame
is matched to a DBC message not marked as J1939 by its exact ID and its
standard/extended ID type [REQ-BUS-052]. CAN frames that match no message in
any applicable DBC file are counted, and the count of such frames and of their
distinct IDs is reported in the measurement's file-level information
(REQ-BUS-101); the Signal Browser lists only signals decoded from matched
messages [REQ-BUS-053]. J1939 transport-protocol frames (TP.CM and TP.DT)
are matched and decoded like any other frame, as the DBC messages that
define them, in addition to the reassembly of the messages they carry
(below) [REQ-BUS-054].

## J1939 Transport Protocol

A J1939 message longer than 8 bytes travels as a transport-protocol
transfer: a TP.CM frame (PGN 0xEC00) announces it, and TP.DT frames
(PGN 0xEB00) carry its data, either broadcast (BAM) or point-to-point
(RTS/CTS). Reassembly applies to every BLF recording, with no setting.

Every complete transfer in classical CAN frames, BAM or RTS/CTS, is
reassembled into one message holding the announced number of bytes, taken
from its TP.DT packets in sequence-number order [REQ-BUS-160]. A reassembled
message's timestamp is that of its last TP.DT packet [REQ-BUS-161]. A
reassembled message is matched to a DBC message marked as J1939 by the PGN
its TP.CM frame announces and the sender's source address, following
REQ-BUS-050–051, and its signals are decoded like those of a single frame
[REQ-BUS-162]. Reassembled messages and
single frames with the same bus channel, matched DBC message and source
address form one channel group, whose samples from both are in time order
[REQ-BUS-163]. Simultaneous transfers on the same bus channel are kept apart
by their source and destination addresses; the destination address takes
no part in matching or group naming [REQ-BUS-164]. A TP.CM or TP.DT frame
counts as decoded, in the database dialog's preview (REQ-BUS-032) and in
the unmatched-frame count (REQ-BUS-053), when it matches a DBC message
itself or belongs to a transfer whose announced PGN and sender match a DBC
message marked as J1939, whether or not the transfer completed; otherwise
it counts as unmatched [REQ-BUS-165]. A transfer's frames are those of both
sides: the sender's TP.CM and TP.DT frames and the receiver's CTS,
EndOfMsgAck and Abort frames [REQ-BUS-166].

A transfer gives a message only when all of its announced TP.DT packets
have arrived; an incomplete transfer gives no sample to any signal
[REQ-BUS-170]. A transfer is incomplete when any of these happens before
its last packet: the recording ends; the time between two consecutive
frames of the transfer, from either side, exceeds 750 ms for a BAM transfer
(J1939-21's T1) or 1,250 ms for an RTS/CTS transfer (T2/T3), so that a
receiver holding the connection with CTS frames keeps it open; the same
sender starts a new transfer to the same destination; either side sends a
TP.CM Abort [REQ-BUS-171]. A transfer is also incomplete when a TP.DT
packet carries a sequence number of 0 or above the announced packet count,
when the announced size is 0, or when the announced packet count differs
from the size divided by 7, rounded up [REQ-BUS-172]. A transfer announcing
8 bytes or fewer is reassembled like any other [REQ-BUS-174]. The
measurement's file-level information shows the number of reassembled and
of incomplete transfers in a "J1939 transfers" row, e.g. "1,203
reassembled, 2 incomplete", when either is above zero [REQ-BUS-173].

## Channel Groups and Signal Names

The decoded signals form one channel group per combination of bus channel,
matched DBC message and, for J1939 messages, sending source address
[REQ-BUS-060]. A J1939 group is named from the bus channel, the message name
and the source address in hexadecimal, e.g. `CAN2 · EEC1 · SA 0x00`; any
other group is named from the bus channel and the message name, e.g.
`CAN1 · BodyStatus` [REQ-BUS-061]. Group names depend only on the bus
channel, message and source address, so the same message in another
recording decoded with the same database gets the same group name
[REQ-BUS-062]. Each signal is named exactly as in its DBC file; signals with
the same name in different groups are told apart by their group name
[REQ-BUS-063]. A channel group is listed only if the recording contains at
least one frame for it [REQ-BUS-064].

## Multiplexed Signals

A multiplexer (selector) signal is decoded as an ordinary signal, with one
sample per frame of its message [REQ-BUS-070]. A multiplexed signal has
samples only at the frames whose multiplexer value selects it, so its
timestamps are those frames' timestamps [REQ-BUS-071]. A multiplexed
signal can be selected by a single multiplexer value or by ranges of
values, as the DBC file defines [REQ-BUS-073]. A multiplexed signal
that no frame in the recording selects is not listed in the Signal Browser
[REQ-BUS-072].

## Signal Values and Metadata

A decoded signal's samples are physical values, computed from the raw bits
with the factor and offset its DBC file defines [REQ-BUS-080]. A decoded
signal's timestamps are seconds since the BLF file's header start time,
so time zero is the start of recording, not the first frame
[REQ-BUS-081]. Its unit is the DBC unit [REQ-BUS-082]. Its comment is the
signal's DBC comment, or, when the signal has none, its message's DBC
comment [REQ-BUS-083]. A signal with a DBC value table has that table as
its enum mapping, available to the existing enum display options
(`plotting.md` REQ-PLOT-130) [REQ-BUS-084]. Its data type describes
signedness, bit length, factor and offset, e.g. "unsigned 16-bit, factor
0.125, offset 0" [REQ-BUS-085]. A signal whose factor and offset are whole
numbers is treated as integer-valued (`plotting.md` REQ-PLOT-013)
[REQ-BUS-086]. Its minimum and maximum are measured from the decoded
samples, ignoring invalid samples, the same way as for MDF signals
[REQ-BUS-087]. The DBC file's declared minimum and maximum, and for J1939
messages the SPN and PGN where known, are shown as additional signal
information [REQ-BUS-088]. A frame whose payload is shorter than its DBC
message gives a sample to each signal lying wholly inside the received
payload; for a message not marked as J1939, a signal extending beyond the
payload gets no sample at that frame [REQ-BUS-089]. A message marked as
J1939 varies its length by design (e.g. DM1 with fewer active trouble codes),
so the J1939 rule REQ-BUS-095 applies instead.

## J1939 Invalid Values

For a signal in a message marked as J1939, every raw value above the J1939
valid range for that signal's bit length — the reserved, "error" and "not
available" values — is an invalid sample [REQ-BUS-090]. The valid ranges
are those of SAE J1939-71 as applied by asammdf's `MAX_VALID_J1939` table:
a 4-bit value is valid up to 0xA, and wider values up to the J1939 maximum
for the bit length rounded up to the next defined size; 1-bit and 2-bit
values have no invalid range, since 2-bit status fields legitimately use
all four values [REQ-BUS-094]. An invalid sample
keeps its timestamp and has no value, so it is drawn as a gap and handled
as described in `plotting.md`'s "Invalid Samples (Gaps)" section
[REQ-BUS-091]. Every raw value of a signal in a message not marked as J1939,
and of a J1939 signal whose bit length has no defined J1939 valid range, is
a valid sample [REQ-BUS-092]. For a message marked as J1939, a signal
extending beyond the payload of a frame or reassembled message gets an
invalid sample at that timestamp [REQ-BUS-095]. The Signal Info Box shows how many of a
signal's samples are invalid when that number is above zero
[REQ-BUS-093].

## Measurement Information

A BLF measurement's file-level information shows: the file name; the format
(BLF, plus the logging application and its version when the file header
records them), in the row labelled "Format" that every measurement's
information uses for its file format; the recording start time from the file header; the time of
the first frame, relative to that start; the duration from the start to the
last frame; the number of frames on each bus channel; and each DBC file used
with its bus-channel setting [REQ-BUS-100]. It also shows the number of
unmatched CAN frames and their distinct IDs (REQ-BUS-053), and, only when
above zero, the number of skipped frames per bus type (REQ-BUS-012), the
number of malformed DBC entries skipped (REQ-BUS-114), the reassembled and
incomplete J1939 transfers (REQ-BUS-173), and the damaged-file notice
(REQ-BUS-112) [REQ-BUS-101]. The user text annotations recorded in the
BLF file (text objects with source 0), if any, are shown as the
measurement's comment, in recorded order; text objects the logging tool
writes for its own use (any other source) are ignored [REQ-BUS-102].

## Damaged or Unexpected Input

Malformed, truncated or unexpected BLF or DBC content never crashes the
application (`non-functional.md`'s crash-resilience rules apply)
[REQ-BUS-110]. A BLF file whose header cannot be read is reported through
the usual load-failure handling (`file-handling.md` REQ-FILE-041) and opens
nothing [REQ-BUS-111]. A BLF file that becomes unreadable partway through,
such as a truncated file or a corrupt compressed block, or that is shorter
than, or holds fewer logged objects than, the size and object count its
header records, opens with every
frame read before the damage; a status bar message and the measurement's
file-level information state that the file is damaged and how many frames
were read [REQ-BUS-112]. A DBC file that cannot be parsed is reported by
name, and the database dialog stays open so the list can be corrected
[REQ-BUS-113]. Individual malformed messages or signals inside an otherwise
readable DBC file are skipped, and their number is reported in the
measurement's file-level information [REQ-BUS-114]. Confirming a database
list that decodes none of the recording's frames is reported as an error,
and the database dialog stays open so the list can be corrected
[REQ-BUS-115].

## Large Recordings

Reading a BLF file requires memory in proportion to its number of frames,
not to its decompressed size [REQ-BUS-120]. The performance targets for
reading a BLF file are in `non-functional.md` (REQ-NFR-060, REQ-NFR-061).

## Remembering Database Selections

Each confirmed database dialog stores, for that recording's absolute path,
the DBC file list and channel settings that were confirmed; this memory
persists across application restarts [REQ-BUS-130]. The memory holds the 50
most recently confirmed recordings; confirming a recording makes it the
most recent, and the oldest entry beyond 50 is discarded [REQ-BUS-131]. The
most recently confirmed DBC list and channel settings are also stored on
their own, for use by REQ-BUS-034 [REQ-BUS-132]. A malformed stored
database memory is reset to empty rather than preventing startup
(`non-functional.md`'s settings-persistence resilience rules apply)
[REQ-BUS-133].

## Sessions, Replace and Installation

A BLF measurement is saved in and restored from `.mvc` session files, and
replaced like any other measurement; the BLF-specific parts are in
`file-handling.md` (REQ-FILE-062, REQ-FILE-109). Changing the DBC files of
an open BLF measurement is done by replacing it with the same BLF file; the
database dialog then opens pre-filled with the DBC files and channel
settings that measurement currently uses, taking precedence over
REQ-BUS-034 [REQ-BUS-140]. The Windows installer offers to associate `.blf` files with
the application, unchecked by default [REQ-BUS-150]. This is verified by
building and running the installer, like `non-functional.md` REQ-NFR-040.
