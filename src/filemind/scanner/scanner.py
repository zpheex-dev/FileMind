"""Read-only recursive directory scanning."""

import os
import stat
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from typing import Callable


PROJECT_MARKERS = {".git", "package.json", "pyproject.toml"}


def is_project_folder(folder):
    for marker in PROJECT_MARKERS:
        try:
            (folder / marker).lstat()
        except (FileNotFoundError, NotADirectoryError):
            continue
        return True
    return False


@dataclass(frozen=True)
class ScanProgress:
    directories_scanned: int
    files_found: int


@dataclass(frozen=True)
class ScanIssue:
    path: Path
    message: str


@dataclass(frozen=True)
class ScanResult:
    directory: Path
    files: tuple[Path, ...]
    issues: tuple[ScanIssue, ...]
    directories_scanned: int
    cancelled: bool
    projects: tuple[Path, ...] = ()


def _plain_directory(info):
    return stat.S_ISDIR(info.st_mode) and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT


def scan_directory(
    directory_path: str | Path,
    *,
    progress_callback: Callable[[ScanProgress], None] | None = None,
    cancellation_event: Event | None = None,
) -> ScanResult:
    """Recursively list regular files without changing the filesystem.

    Symlinks are not followed. Errors encountered below the selected root are
    returned in ``issues`` so accessible parts of the tree can still be scanned.
    """
    directory = Path(directory_path)
    try:
        root_info = directory.lstat()
    except FileNotFoundError as error:
        raise FileNotFoundError(f"Directory not found: {directory}") from error
    if not _plain_directory(root_info):
        raise NotADirectoryError(f"Not a directory: {directory}")

    pending_directories = [directory]
    projects = set()
    files: list[Path] = []
    issues: list[ScanIssue] = []
    directories_scanned = 0
    cancelled = False

    while pending_directories:
        if cancellation_event is not None and cancellation_event.is_set():
            cancelled = True
            break

        current_directory = pending_directories.pop()
        directories_scanned += 1
        try:
            if current_directory != directory and not _plain_directory(current_directory.lstat()):
                raise NotADirectoryError(f"Scan directory changed: {current_directory}")
            with os.scandir(current_directory) as entries:
                for entry in entries:
                    if cancellation_event is not None and cancellation_event.is_set():
                        cancelled = True
                        break

                    if os.path.normcase(entry.name) in PROJECT_MARKERS:
                        projects.add(current_directory)
                    entry_path = Path(entry.path)
                    try:
                        if entry.is_symlink() or (
                            os.name == "nt" and entry.stat(follow_symlinks=False).st_file_attributes
                            & stat.FILE_ATTRIBUTE_REPARSE_POINT
                        ):
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            pending_directories.append(entry_path)
                        elif entry.is_file(follow_symlinks=False):
                            files.append(entry_path)
                            if (
                                progress_callback is not None
                                and len(files) % 25 == 0
                            ):
                                progress_callback(
                                    ScanProgress(directories_scanned, len(files))
                                )
                    except OSError as error:
                        issues.append(ScanIssue(entry_path, str(error)))
        except OSError as error:
            if current_directory == directory:
                raise
            issues.append(ScanIssue(current_directory, str(error)))

        if progress_callback is not None:
            progress_callback(ScanProgress(directories_scanned, len(files)))
        if cancelled:
            break

    files.sort(key=lambda path: path.as_posix().casefold())
    return ScanResult(
        directory=directory,
        files=tuple(files),
        issues=tuple(issues),
        directories_scanned=directories_scanned,
        cancelled=cancelled,
        projects=tuple(sorted(projects)),
    )
