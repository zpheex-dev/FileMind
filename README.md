# FileMind

FileMind is a desktop app for organizing files on Windows and Linux. Scan a folder to see what’s in it, find duplicate files, and preview where files would go before moving them. All file processing happens on your computer.

## Download

Get the standalone app from [GitHub Releases](https://github.com/zpheex-dev/FileMind/releases). The packaged app runs without a Python installation.

- **Windows 10 or later (64-bit)** — Run `FileMind-windows-x86_64.exe`.
- **Linux (x86_64)** — The release targets Ubuntu 22.04 or compatible systems. From the download directory, run the following commands.

```bash
chmod +x FileMind-linux-x86_64
./FileMind-linux-x86_64
```

## What you can do

- **Browse and search.** Scan a folder or Downloads, explore the file tree, and search by name or path. Build a local index to search inside supported text files and PDFs with selectable text.
- **Organize files.** Preview proposed moves, set rules for destinations, and keep project folders together. Confirm the moves you want and use **History & undo** to reverse them.
- **Find duplicates and review cleanup.** Find exact content matches and review old downloads or files in large folders. Use your file manager if you decide to move reviewed files to Trash.
- **Compare and back up folders.** Save a snapshot, compare two folders, or copy missing files to a backup destination with verification.
- **Watch Downloads.** While FileMind is open, the optional inbox suggests destinations for new downloads and asks before moving them.

## Run from source

Install Python 3.11 or later. From the repository root, create and activate a virtual environment.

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

Install the project, start the app, or run the tests.

```text
python -m pip install -r requirements-dev.txt
filemind
python -m pytest
```

For a terminal scan, run `filemind-scan "/path/to/folder"` with your own folder path.

To build a standalone executable, install `.[build]` with `python -m pip install ".[build]"`, then run `python build_app.py`. The executable appears in `dist/`.

See the [architecture notes](docs/ARCHITECTURE.md) for how the app is structured.
