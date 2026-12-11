# FileMind

FileMind is a desktop file organizer for Windows and Linux. It shows what’s in a folder, finds exact duplicates, and lets you review proposed moves before applying them. FileMind scans and processes files locally.

## Download

Download the executable for your platform from [GitHub Releases](https://github.com/zpheex-dev/FileMind/releases). The standalone builds run without a separate Python installation.

| Platform | Download | Requirements |
| --- | --- | --- |
| Windows | `FileMind-windows-x86_64.exe` | Windows 10 or later, 64-bit |
| Linux | `FileMind-linux-x86_64` | x86_64 desktop with glibc 2.35 or later and Qt system libraries. The release is built on Ubuntu 22.04. |

On Windows, open the executable. On Linux, run these commands from the download directory.

```bash
chmod +x FileMind-linux-x86_64
./FileMind-linux-x86_64
```

## Quick start

1. Open FileMind and select **Choose folder** or **Scan Downloads**.
2. Open **My Files** to browse the inventory, filter by category, or inspect a file.
3. Open **Organizer** to preview destinations. Select the moves you want, then choose **Review moves** and confirm.
4. Open **History & undo** to see completed or skipped operations and undo eligible moves, including after a restart.

## Features

- **Saved workspaces.** Save a scan folder with a display name and an optional comparison snapshot. Reopen it from Workspaces to scan again. If a drive is offline, reconnect it and use Retry failed scan. A missing baseline still allows the scan to finish.
- **File inventory and search.** See file counts by category, browse the folder tree, and search by name or path. Select **Build / refresh index** to search inside supported text files (`.txt`, `.md`, `.py`, `.csv`, `.json`, `.log`) and PDFs with selectable text.
- **Organization rules.** Set destination folders and use rules based on extension, filename, source folder, age, size, or a phrase in supported documents. Rules run in order, and the first match wins. FileMind keeps recognized project folders together and flags destination conflicts in the preview.
- **Duplicates and cleanup.** Find byte-for-byte duplicates and review old downloads or files in large folders. Cleanup leaves files in place. Move anything you choose to remove to system Trash through your file manager.
- **Folder snapshots and backups.** Compare a scan with an earlier snapshot or another folder. Preview missing or conflicting files before running a verified backup. Verified copy and move also support transfers between drives.
- **Downloads inbox.** Optionally watch for completed downloads while FileMind is open. Review proposed destinations and decide which files to move.

## File changes and local data

Scanning, duplicate detection, and organizer previews leave source files untouched. Organizer moves require confirmation and skip occupied destinations. Undo checks the recorded file and paths before restoring a move. History shows the reason when an operation is skipped.

FileMind stores its move history, snapshots, optional search index, and logs in your local app data. The search index contains extracted text from supported documents. For troubleshooting, use **Open scan log** in Overview or **Open activity logs** in History.

## Development

Use Python 3.11 or later. CI tests Python 3.11 and 3.12 on Windows and Linux.

```bash
git clone https://github.com/zpheex-dev/FileMind.git
cd FileMind
```

Create and activate a virtual environment.

**Windows PowerShell**

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
```

**Linux**

```bash
python3 -m venv .venv
source .venv/bin/activate
```

Install the development dependencies and launch the app.

```bash
python -m pip install -r requirements-dev.txt
filemind
```

Run the test suite with `python -m pytest`. For a terminal-only file listing, run `filemind-scan "/path/to/folder"` with the folder you want to scan.

### Build an executable

Run the build on your target platform.

```bash
python -m pip install ".[build]"
python build_app.py
```

The output is `dist/FileMind.exe` on Windows and `dist/FileMind` on Linux. Pass `--smoke-test` to the built executable to check that it starts and closes.

See the [architecture notes](docs/ARCHITECTURE.md) for the code structure and file-operation behavior.

## Reporting bugs

Include your FileMind version, operating system, steps to reproduce the issue, and what you expected to happen. For file operations, mention the filesystems involved if you know them. Remove personal paths from any logs you share. [FileMind Issues](https://github.com/zpheex-dev/FileMind/issues)

## License

No license file is included in this repository.
