# FileMind architecture

## Ownership and dependencies

The desktop shell composes one `Workspace`, `MoveJournal` and `TaskManager` per
window. The page registry in `gui/pages.py` wires feature pages into navigation.
My Files owns selection, filters and preview caches. Organizer owns the generation
of its editable plan because a rule edit can invalidate a plan between scans.
Search, previews and duplicate checks carry their source inventory generation.
The workspace owns the inventory root, metadata references and accepted duplicate
result. The active scan root can differ from the last completed root.

The GUI calls Qt-independent modules for scanning, planning, hashing, backup,
cleanup, history and indexing. `inventory.py` defines the in-memory view shared
by the workspace, snapshot repository and search index. `database/inventory.py`
persists snapshots. `database/search.py` owns the index. Both use the same
inventory database connection configuration.

`MoveJournal` coordinates file changes and recovery. `database/journal.py`
owns the operation schema, legacy column upgrade, filesystem-name encoding,
history reads and process lock. Organizer and verified transfers use the same
encoding and connection. Backup records each attempted file on its locked
connection. `database/inbox.py` persists Downloads observations and decisions.
Accepting a download claims its row inside the transaction that queues the move.

## Inventory and inspection

`scanner.scan_directory` enumerates regular files with `os.scandir`. An enumeration
error at the root fails the attempt. An error below the root records a path and
continues. The scanner skips symlinks and Windows reparse points, including junctions.
It rechecks queued directories before enumeration.

`ScanWorkflow` collects and classifies metadata using a cancellation event and a
progress callback. `DirectoryScanWorker` adapts its progress, completion and errors
to Qt signals. `Workspace.finish_attempt` publishes an inventory only for the current
unfinished attempt when discovery and analysis complete. It advances the inventory
generation and clears duplicate results. Failed and cancelled attempts update the
report and log while preserving the previous inventory. The shell renders the same
completed scan on Overview, My Files and Organizer. A readable empty root produces a completed empty inventory.
Overview keeps the report for the latest attempt alongside the last completed
inventory. Chart shapes and the keyboard-accessible legend use the same category
navigation signal as the category table.

My Files uses a sortable Qt table model with a debounced name/path, content or
combined search. The combined result joins FTS snippets to inventory paths and
applies category and extension filters before updating the table and inspector.
The preview worker loads the selected file on demand and checks cached identity,
size, modification time and readability. The bounded extractor supports UTF-8 text
(TXT, MD, PY, CSV, JSON, LOG) up to 2 MiB and PDFs up to 20 MiB or 50 pages.
Extracted text is capped at 100,000 characters. Classification uses extension rules
behind the `Classifier` protocol.

## Downloads inbox

Watching starts with a baseline of existing files. A new top-level file must have
the same device, inode, size and nanosecond mtime on two observations. Each poll
reads the pathname with `lstat`. Windows directory enumeration can return zero
for identity fields. Entries without an identifiable inode, reparse points,
hidden names and partial download names or their unfinished siblings are excluded.
Persisted decisions use the path and signature. Acceptance checks both against
the journal before the Organizer runs. Old rows with a zero inode are retained
in SQLite and cannot authorize a move. A late result from an earlier watch session
or page visit cannot replace the current review.

## Organizer and History

The folder profile in QSettings holds protected folders, exclusions, category folders and an ordered
list of rules. The planner evaluates all populated conditions in a row and uses the
first match. The category mapping is the fallback. Nested destination components
and edited names must pass portable filename validation. The local modification year
expands `<year>`. A missing year blocks that proposal. Phrase conditions read bounded
text once per candidate after its metadata conditions pass. Text files use UTF-8
with optional BOM and replace invalid byte sequences. Phrase matching applies
Unicode case folding to both strings. Extraction uses a checked regular-file
descriptor and checks cancellation before decoding and between PDF pages. Scan discovery records
project roots while continuing to enumerate their files. The planner collapses
nested protected trees before checking destinations. Opening Organizer starts a
PlanWorker for the current inventory. A scan or profile edit cancels obsolete work,
and only the current generation can publish a selectable plan.

Apply captures selected proposals and their metadata before confirmation. A journal
worker passes those routes to `MoveJournal`. Same-volume Organizer moves stay within
the user profile and use pinned directories and a no-replace rename. The journal
records filesystem identities and a SHA-256 checksum in SQLite. Undo checks the
recorded paths and content, restores the original filename and removes only empty,
recorded destination directories with matching identities. Legacy move rows use
the same execution and recovery path. A process lock serializes mutations and recovery.

## Snapshots, folder comparison and full-text search

The tools under My Files operate on the completed scan. Each dialog runs disk I/O
in a QThread. A snapshot persists the root, relative paths, file identity, size,
nanosecond mtime and discovery gaps in the per-user `inventory.sqlite3`. Snapshot
comparisons also detect identity replacement. Two-folder comparison uses relative
paths, size and mtime across volumes. Missing metadata and unreadable subtrees are
reported explicitly. Optional SHA-256 verification reopens both apparent matches,
checks their scanned signatures and tests cancellation between chunks.

The FTS5 index shares the inventory database. Each row of bounded text is associated
with one root, relative path, extension and scanned signature. Explicit index refresh
uses a transaction, reads changed files through a checked open descriptor, skips
unchanged signatures and removes confirmed stale paths. A cancelled refresh rolls
back. Previous entries beneath discovery gaps are retained. Search quotes literal
terms, intersects them and returns ranked snippets for the chosen root and type.
The inspector uses the selected path in the current inventory. Builds without FTS5
can still scan, compare snapshots and organize files.

## Duplicates and cleanup

Duplicate Finder hashes same-size candidates, checking identities and timestamps
around the read. Cancellation during hashing, grouping or worker publication keeps
the last completed result. Cleanup reuses duplicate detection and also computes
subfolder sizes and old Downloads candidates. The user chooses paths and a keeper
per duplicate group. Savings count an inode once if all its recorded links are
selected. The estimate is logical file size after emptying Trash. It excludes
filesystem compression, allocation overhead and blocks shared between distinct inodes.

Cleanup pins parent directories, checks the selected file against its inventory
and rehashes the duplicate and keeper under the FileMind operation lock. Qt's
Trash API resolves a pathname again after these checks. Cleanup reports the
skip and leaves the move to the user's file manager and its system Trash.

## Verified transfers

Explicit copy and move use a companion `transfers` table keyed by the existing
`moves` journal ID. Both selected parent directories are pinned. Their persisted
identities prevent an unavailable or replacement mount from being treated as the
recorded drive. FileMind writes a unique temporary file on the target volume,
flushes it, checks its SHA-256 against the recorded source, and commits its signature
before publishing with a no-replace rename. Linux syncs the containing directory.
Windows requests write-through publication.

A move isolates the recorded source under a journaled holding name, rechecks the
held file and published copy, then unlinks the held file. Undo of a move follows
the same verified-copy procedure back to an unoccupied original path. Undo of a
copy requires the original to pass verification before removing the destination.
Regular files with extended attributes or named streams are outside this transfer
format. The copy is independent of other hard links and inherits destination ACLs.

The transfer stage in `transfers.stage` and the History status in `moves.status`
serve different purposes. A completed operation keeps the last persisted stage.

| Operation | Persisted stages in order | History on completion |
|---|---|---|
| Copy | `queued`, `copying`, `verified`, `published` | `copied` |
| Move | Same as copy, then `removing` before isolating the source | `moved` |
| Undo a copy | `undo removing` before isolating the destination | `undone` |
| Undo a move | `restoring`, `restore verified`, `restored`, `undo removing` | `undone` |

A new transfer starts as `transfer pending`. Undo keeps the previous History
status through its read-only checks, then commits `transfer pending` and its
first undo stage together. A failure before forward publication can finish as
`skipped` or `cancelled`. A publication collision preserves the occupant and
returns to `copying` or `restoring` after cleaning up the verified temporary file.

On startup, only pending transfers need reconciliation. Recovery checks the
recorded directories, returns a verified holding entry to an unoccupied name,
and reports retained temporary files in History. During `verified` or
`restore verified`, the temporary file's recorded signature also identifies
the published file if the rename completed before the next journal write.

| Verified files at their recorded names | Forward recovery | Undo recovery |
|---|---|---|
| Source and destination | `copied`, including a move that retained its source | `copied`, eligible to retry undo |
| Source only, destination absent | `skipped` | `undone` |
| Destination only, source absent | `moved` for a move at `removing` | `moved` for a move |
| Missing evidence, mismatch or unavailable directory | `transfer pending` | `transfer pending` |

Other combinations stay pending for a later reconciliation, including after a
drive reconnects. A blocked undo before its first stage keeps its previous
History status. These checks assume a filesystem that honors flush requests.
Windows sets copy timestamps on the open temporary file handle.
Path-based operations still have a final race with external writers, unmounts
and renames.
Organizer validates the renamed entry before recording success. Linux flushes
the affected directories. A failed post-rename check is recorded for review.

## Backup, cancellation and shutdown

Backup preview keeps the SHA-256 of every selectable source and the identities
of existing destination ancestors. Apply rechecks the checksum even when size
and mtime still match. It pins the selected route, refuses a replaced recorded
directory and never creates a missing recorded mount. A newly occupied name is
reported as already present only after verifying both files against the preview
checksum. An existing file accepted this way has no Undo action.

A confirmed selection shares one batch ID in History. Each attempted name gets
its own outcome and reason. A file-level refusal allows later names to proceed.
An unavailable destination, volume error, insufficient space, cancellation,
journal failure or unresolved transfer stops the batch. The dialog keeps the
completed outcomes and counts unattempted names separately. A journal failure
can prevent recording the current outcome. A committed transfer intent remains
available for reconciliation. Empty subdirectories created for an attempted
copy may remain.

Source hashing, temporary writes and read-back verification check cancellation
between chunks. Before the no-replace rename, cancellation leaves the source
intact and attempts to remove the identified temporary file. Once publication
starts, verification, directory flush and the journal update finish together.
A cancelled move can therefore finish as an undoable copy. Once source isolation
starts, final verification and removal or recovery finish before cancellation
takes effect. A blocking system call or a single PDF page can delay cancellation.

All workers started by the desktop window and its pages or dialogs register with
the window’s `TaskManager`. It owns each worker until completion, removes the
registration on the GUI thread and then schedules deletion. A foreground scan,
duplicate check or journal operation reserves one exclusive workspace slot.
Read workers for previews, queries, planning and Inbox observation can overlap.
Modal tools own one task at a time. The journal process lock serializes Organizer,
Undo, recovery, transfers, backup and Cleanup checks across windows and processes. Index
refresh and snapshot writes use SQLite transactions in their separate database.

Workers expose pending, running, cancelling and terminal states. The manager
requests cancellation through each worker’s event. A worker reports the outcome
of its actual operation, including successful completion after a late cancel.
The shell consumes signals on the GUI thread and checks worker identity before
publishing results.

Closing the main window requests cooperative cancellation of read workers,
backup and explicit transfers. Organizer Apply and Undo finish their current
journal operation. The window waits for workers before disposal. The dialog
publishes completed mutation outcomes even when cancellation arrives late.

Published platform builds are available from [FileMind Releases](https://github.com/zpheex-dev/FileMind/releases).
