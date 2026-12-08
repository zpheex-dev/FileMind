# FileMind

FileMind is a local-first desktop file organizer in early development. Its long-term
goal is to help users understand and organize files while keeping file processing
on their own computer.

## Launch the desktop app

On Windows, double-click **`dist/FileMind.exe`** after building, or download the
Windows executable from GitHub Releases. Python is not required to run the
standalone executable. `run_filemind.bat` also prefers the built executable.

On Linux, download `FileMind-linux-x86_64`, run `chmod +x FileMind-linux-x86_64`,
then launch it. Linux builds are produced on Linux by the release workflow;
a Windows build cannot run on Linux.

Choose **Choose folder** or **Scan Downloads** to start. **Overview** shows the
latest attempt, its timing, and any paths that could not be read. It also keeps
the last completed inventory and its category breakdown visible if a later
scan fails or is cancelled. The **Files by category** chart shows counts for every category.
Expand folders in **File tree** to browse the paths from that inventory.
Click a donut segment, bar, treemap tile or legend row (or press Enter on a legend row) to filter **My Files**, or select
a file to inspect its exact size, timestamps, classification, and local preview.
Use **Inspector** to collapse the details pane, or **Rescan** to refresh the
inventory. **About** includes a **Reduce motion** preference.

Open **Organizer** to build the preview and review each proposed destination.
A folder containing `.git`, `package.json`, or `pyproject.toml` appears once as
**Kept together**, including when you scan the project itself. Its files remain in
My Files and the overview charts. Use **Keep folders together** in the Organizer
inspector to toggle protection for another folder in this scan root. After confirming a move,
FileMind opens **History & undo** and selects the completed moves from that batch.
Use **Undo selected operations** below the table and confirm to restore those files.
You can reopen History later and select individual moved rows.

Organizer remembers custom category destinations and excluded extensions separately
for each scanned folder. Exclusions affect move proposals. Excluded types still
appear in My Files and Duplicate Finder. Select eligible files or clear the selection
in one click, then review the selected and blocked counts before applying moves.

### Rules and conflict review

In **Organizer → Rules**, add a named row and move it up or down to set its priority.
The first row whose conditions all match wins. Empty fields match everything.
Extension, filename glob and source-folder glob are case-insensitive. The source folder
is relative to the scan root (`.` for the root). Minimum age counts whole days since
modification, and minimum size is in bytes. A destination such as
`Documents/Invoices/<year>` uses the file’s local modification year.
**Contains phrase** checks bounded text from supported documents and text-bearing
PDFs after the other conditions match. It ignores case and works independently of
the search index. The details pane shows the matching rule and conditions. **Blocked only** filters
the preview. Select a row and use **Edit destination filename** to resolve a collision.
Editing rebuilds the full preview. Confirmation details list the exact selected routes.

### My Files search

Choose **Name or path**, **Contents**, or **Both** beside the search field. Category
and file-type filters apply to all three modes. Content matches include a snippet
in the table and file inspector. **Build / refresh index** stores bounded document
text in the local `inventory.sqlite3` using SQLite FTS5. Rescan and refresh after
files change. My Files shows the last successful refresh for this folder.
Filename and path searches work without an index.

### Downloads inbox

Enable **Watch Downloads while FileMind is open** on the Downloads inbox page.
FileMind uses the existing top-level files as its baseline. It ignores partial-download
names and waits for a new file to stay unchanged across two observations. **Accept**
opens the move confirmation. **Keep here** dismisses the file, and **Decide later**
leaves it in the inbox for another session. Accepted moves appear in History & undo.

### My Files → Tools

- **Snapshots and folder comparison** saves a dated snapshot of the current scan on demand.
  Compare a saved snapshot with a later scan of the same folder to see added, removed
  and changed paths and byte deltas. Unknown sizes and inaccessible subtrees are marked.
  For two folders, the current scan is on the left. Choose the right folder, then
  optionally verify apparent size/time matches with cancellable SHA-256 reads.
- **Verified folder backup** pairs the scanned source with a destination you choose.
  Review missing, verified-identical, conflicting and unreadable paths, select
  missing files, and confirm the copy. Relative folders are preserved. After an
  interruption, reconnect the destination and preview again to skip completed copies.
- **Cleanup** lists files in large subfolders (at least 100 MiB), files in the system
  Downloads folder last modified over 90 days ago, and exact duplicates. Every file
  starts unchecked. Highlight a duplicate and choose **Keep highlighted copy** to
  change its keeper. **Recheck for Trash** verifies both copies. Qt accepts only a
  pathname for Trash, so FileMind leaves the files in place. Review them in your
  file manager to move them to system Trash. Estimated bytes count hard-linked
  storage once and only when all its links are selected. Recovery uses system Trash.
  Choose **Review in Cleanup** on the Duplicates screen to open the matches and read
  issues from the current inventory. A successful rescan clears those results.
  For a metadata-only age review, choose **Review old Downloads** in the My Files tools menu.
- **Verified copy** and **Verified move** transfer the selected regular file to an
  existing destination folder, including on another drive. The destination name must
  be free. FileMind verifies the temporary and published copies before removing a
  move source. **History & undo** can reverse a copy while its original still verifies,
  or restore a move by verifying the return copy first. Reconnect an unavailable
  drive and reopen FileMind to retry recovery. A move interrupted with both copies
  intact is reported as **copied**. A partial temporary file can remain for inspection.

Verified transfers require stable filesystem identities and support ordinary file contents.
Extended attributes and Windows named streams block transfer. Destination permissions
follow the target filesystem. A copy creates an independent file, including when the
source has hard links.

## Current status

The PySide6 desktop shell can recursively scan a selected directory in a background
thread, report progress, and cancel a scan. My Files displays file names, types,
sizes and modification times. Supported text previews load in a background
thread when a file is selected. On reselection FileMind checks file identity, size and nanosecond
modification time. Missing or unreadable files show errors.
Transparent extension-based classification with explanations is also available.
The Duplicate Finder uses local SHA-256 hashing to report exact duplicates from
the latest scan. It hashes only same-size candidates, runs in a background
thread, and can be cancelled. Recoverable-byte estimates count distinct filesystem
identities, so hard links do not inflate storage savings. All matching paths remain
visible. It never deletes or changes files.
The Organizer suggests destinations from the latest scan. You can apply checked moves
after confirmation and undo them from Activity History, including after restarting FileMind.

Scanning and analysis leave the selected folder untouched. Scans collect metadata without
extracting every document. The file inventory uses a virtual table model,
search is debounced, and only eight extracted previews are cached in memory. Text extraction supports TXT, Markdown,
Python, CSV, JSON, and log files, plus PDFs through PyMuPDF. Extraction is bounded
to protect responsiveness and memory use; oversized files are skipped with an
explanation. Unsupported files still appear in the file list.

The current classifier uses explicit extension rules. Its displayed score is a
heuristic rule strength, not a trained model probability. Unknown extensions are
categorized as **Other** with a low score and an explanation.

## Requirements

- Windows 10 or later (primary development platform)
- Linux x86_64 desktop (packaged executable targets Ubuntu 22.04 or compatible)
- Python 3.11 or later

## Install for development

From the project directory, create and activate a virtual environment, then
install the project and development dependencies:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
```

The `requirements.txt` file contains runtime dependencies. The development
requirements also install pytest.

On Linux, create a virtual environment and install the same requirements:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
```

## Run FileMind

Start the desktop application:

```powershell
filemind
```

You can also double-click `run_filemind.bat` from the project folder. It uses
the project's `.venv` when available, otherwise it uses the Python launcher or
`python` on your PATH. Install the project dependencies first.

On Linux, run `bash run_filemind.sh`. It uses `.venv` when available, otherwise
it uses `python3` on your PATH. Install the project dependencies first.

The scanner is also available as a command:

```powershell
filemind-scan "C:\Users\YourName\Documents"
```

In the GUI, use **Scan folder** to choose a directory. Use **Cancel scan** while
discovery or analysis is in progress. Existing results remain available if a scan
is cancelled. After a successful scan, open **Duplicate Finder** and choose
**Find duplicates** to check exact content matches. A new successful scan
replaces the duplicate check's source list; cancelling a duplicate check keeps
the previous complete results.

Open **Organizer** to review **Proposed Organization**. By default, files keep
their names and go to category folders under `Organized`. Turn on **Prefer
existing personal folders** to use an existing Documents, Pictures, Music, or
Videos folder on the same filesystem when no saved rule matches. A matching
rule still uses its configured destination under `Organized`.
Files already at their destination are omitted. Existing destinations and multiple
files targeting the same destination are flagged. Unknown extensions go to **Other**.
A completed scan replaces the plan, including an empty scan; cancelled or failed
scans retain the previous plan. Conflicts are a snapshot: rescan to refresh them.
Previewing a plan leaves files untouched. To try moving files:

1. Scan a personal folder containing a few test files. Open **Organizer**,
   review destinations and uncheck anything you want to keep in place.
2. Click **Review moves** and confirm the count. FileMind checks each file again
   before moving it and creates category folders only for `Organized` destinations.
3. In **History**, inspect both paths, the status and any skip reason.
   Select moved rows, click **Undo selected operations** and confirm. You can also
   do this after restarting FileMind. Undo removes empty destination folders
   that FileMind recorded creating.

Organizer moves support regular user-owned files within the user profile on the same
filesystem. Hidden paths, links and system files are excluded. Existing files
are never overwritten. Undo verifies the recorded identity, size, timestamp and
SHA-256 digest. If either path conflicts, Activity History explains the reason.
FileMind stores the journal in `moves.sqlite3` in its per-user application data
directory. On startup it checks interrupted operations against both paths and
marks ambiguous results for review without changing files.

The desktop app writes a timestamped JSON log for each scan attempt, confirmed
organize batch, and Undo operation. Scan logs include the folder, timing, file
counts, categories, and warnings. Move logs include the source, destination,
and outcome for each attempted file. Use **Open scan log** in Overview or
**Open activity logs** in History & undo. Logs are stored locally in the
`logs` folder beside the move journal.

## Standalone executables

For a repeatable build on either Windows or Linux:

```bash
python -m pip install ".[build]"
python build_app.py
```

The output is `dist/FileMind.exe` on Windows or `dist/FileMind` on Linux.
The single-file package extracts its runtime at startup, so the first launch
can take a few seconds. `--smoke-test` opens and automatically closes the app
for packaging verification.

The builder includes the SVG from the checkout. Verify the executable and its
rendered icon with `dist/FileMind.exe --smoke-test` on Windows or
`QT_QPA_PLATFORM=offscreen ./dist/FileMind --smoke-test` on Linux.

The Windows output is `dist\FileMind.exe`; the Linux output is `dist/FileMind`.
The Linux release is named `FileMind-linux-x86_64`. Make it executable, then
run it:

```bash
chmod +x FileMind-linux-x86_64
./FileMind-linux-x86_64
```

The Linux release is built on Ubuntu 22.04 for x86_64 and requires glibc 2.35 or
later plus the system libraries required by Qt. To create a GitHub Release with
both platform builds, push a version tag such as `v0.1.0`. Published downloads
will appear on the [Releases page](https://github.com/zpheex-dev/FileMind/releases).

## Run tests

```powershell
python -m pytest
```

Tests run on Windows and Linux for pushes and pull requests. Release builds
run tests before packaging. The suite also fails on unhandled Python exceptions
inside Qt callbacks.

## Architecture

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for module responsibilities,
current implementation status, and the planned development sequence.