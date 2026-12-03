"""Read-only folder pairing and journaled, no-overwrite backup copies."""
from dataclasses import dataclass, field
import errno
import json
import sqlite3
from uuid import uuid4
from pathlib import Path
import stat

from filemind.analyzer.metadata import analyze_file
from filemind.analyzer.verified import OperationCancelled, check_cancel, hash_file, metadata_signature, signature
from filemind.database.inventory import compare, scan_inventory
from filemind.organizer import transfers
from filemind.organizer.filesystem import BackupDestinationChanged, FILE_ERRORS, directory_identity, pinned_directory


@dataclass
class BackupPreview:
    source: Path
    destination: Path
    directories: dict
    rows: dict
    missing: dict
    checksums: dict


def _missing_status(source, destination, name, expected, cancel, directories):
    # The inventory omits links and special files. They still occupy paths.
    try:
        for parent in reversed(Path(name).parents):
            try:
                info = (destination / parent).lstat()
            except FileNotFoundError:
                break
            if (not stat.S_ISDIR(info.st_mode) or
                    getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                return "Conflicting", None
            identity = directory_identity(info)
            if directories.setdefault(destination / parent, identity) != identity:
                raise BackupDestinationChanged("Backup destination changed during preview")
        try:
            (destination / name).lstat()
        except FileNotFoundError:
            pass
        else:
            return "Conflicting", None
        return "Missing", hash_file(source, expected, cancel)
    except (InterruptedError, BackupDestinationChanged):
        raise
    except FILE_ERRORS:
        return "Unreadable", None


def preview(source, destination, cancel):
    source, destination = Path(source), Path(destination)
    if source.is_relative_to(destination) or destination.is_relative_to(source):
        raise ValueError("Choose two separate, non-overlapping folders")
    with pinned_directory(source), pinned_directory(destination):
        if (any(destination.samefile(p) for p in (source, *source.parents)) or
                any(source.samefile(p) for p in destination.parents)):
            raise ValueError("Choose two separate, non-overlapping folders")
        identity = directory_identity(destination.stat())
        if not identity[1]:
            raise ValueError("Destination does not provide a stable folder identity")
        left = scan_inventory(source, cancel)
        right = scan_inventory(destination, cancel)
        directories = {destination: identity}
        rows, missing, checksums = {}, {}, {}
        for name, _, _, _, comparison in compare(left, right, cancel, verify=True, match_mtime=False):
            check_cancel(cancel)
            if comparison == "Added":
                continue
            if comparison == "Removed":
                status, checksum = _missing_status(source / name, destination, name, left.files[name], cancel, directories)
                if status == "Missing":
                    missing[name] = left.files[name]
                    checksums[name] = checksum
            elif comparison == "SHA-256 match":
                status = "Verified-identical"
            elif comparison.startswith("Changed"):
                status = "Conflicting"
            else:
                status = "Unreadable"
            rows[name] = status
        if directory_identity(destination.stat()) != identity:
            raise ValueError("Backup destination changed during preview")
        return BackupPreview(source, destination, directories, rows, missing, checksums)


@dataclass
class BackupResult:
    outcomes: dict = field(default_factory=dict)
    stopped: str = ""


def _copy_one(db, plan, name, batch, cancel):
    source, target = plan.source / name, plan.destination / name
    expected, checksum = plan.missing[name], plan.checksums[name]
    if signature(source.lstat()) != expected:
        raise transfers.SourceChangedError("Source changed since preview")
    record = analyze_file(source, extract_content=False)
    if metadata_signature(record) != expected:
        raise transfers.SourceChangedError("Source metadata changed since preview")
    root = plan.destination, plan.directories
    try:
        transfers.start(db, source, target, record, "copy", backup_root=root,
                        batch=batch, cancel=cancel, source_checksum=checksum)
    except FileExistsError:
        with pinned_directory(target.parent, backup_root=root) as parent:
            published = transfers.member(parent, target.name)
            info = published.lstat()
            if stat.S_ISREG(info.st_mode) and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                if hash_file(source, expected, cancel) != checksum:
                    raise transfers.SourceChangedError("Source contents changed since preview")
                if hash_file(published, signature(info), cancel) == checksum:
                    return "Already present and verified"
        raise
    return "Copied"


def _file_failure(error):
    if isinstance(error, OperationCancelled):
        return "Cancelled"
    if isinstance(error, transfers.SourceChangedError):
        return "Source changed"
    if isinstance(error, (FileExistsError, NotADirectoryError, IsADirectoryError)):
        return "Destination conflict"
    if isinstance(error, PermissionError) or getattr(error, "winerror", None) == 5:
        return "Permission denied"
    if isinstance(error, FileNotFoundError) or getattr(error, "errno", None) == errno.EIO:
        return "Unreadable"
    return "Failed"


def _stop_reason(plan, name, error, detail):
    if (isinstance(error, (OperationCancelled, BackupDestinationChanged))
            or getattr(error, "errno", None) in (errno.ENOSPC, getattr(errno, "EDQUOT", -1),
                                                errno.ENODEV, errno.EIO, errno.EROFS)
            or getattr(error, "winerror", None) in (21, 39, 112, 1117, 1167)):
        return detail
    try:
        root = plan.destination, plan.directories
        with pinned_directory(plan.destination, backup_root=root):
            pass
        if isinstance(error, FileNotFoundError) or getattr(error, "winerror", None) in (2, 3):
            parent = (plan.destination / name).parent
            while parent not in plan.directories:
                parent = parent.parent
            with pinned_directory(parent, backup_root=root):
                pass
    except FILE_ERRORS as drive_error:
        return f"Backup destination unavailable: {drive_error}"
    return ""


def copy_missing(journal, plan, names, cancel):
    from filemind.organizer.organizer import JournalBusyError, _stored_text
    names = tuple(dict.fromkeys(names))
    if any(name not in plan.missing for name in names):
        raise ValueError("Select missing files from the preview")
    result = BackupResult()
    batch = uuid4().hex
    name = None
    try:
        with journal._session() as db:
            for name in names:
                detail = ""
                try:
                    check_cancel(cancel)
                    status = _copy_one(db, plan, name, batch, cancel)
                except FILE_ERRORS as error:
                    status, detail = _file_failure(error), str(error) or type(error).__name__
                    result.stopped = _stop_reason(plan, name, error, detail)
                original = _stored_text(str(plan.source / name))
                row = db.execute("SELECT id,status,reason FROM moves WHERE batch=? AND original=?",
                                 (batch, original)).fetchone()
                if row is None:
                    with db:
                        db.execute("""INSERT INTO moves(batch,root,original,destination,signature,status,reason)
                                   VALUES(?,?,?,?,?,?,?)""",
                                   (batch, _stored_text(str(plan.source)), original, _stored_text(str(plan.destination / name)),
                                    json.dumps(plan.missing[name]), status.lower(), _stored_text(detail)))
                elif row["status"] == "transfer pending":
                    status, detail = "Recovery required", row["reason"]
                    result.stopped = detail
                elif row["status"] == "copied":
                    status, detail = "Copied", row["reason"]
                else:
                    detail = row["reason"] or detail
                    with db:
                        db.execute("UPDATE moves SET status=?,reason=? WHERE id=?",
                                   (status.lower(), _stored_text(detail), row["id"]))
                result.outcomes[name] = status, detail
                if result.stopped:
                    break
    except (sqlite3.Error, JournalBusyError, OSError) as error:
        result.stopped = f"Backup journal unavailable: {error}"
        if name is not None and name not in result.outcomes:
            result.outcomes[name] = "Recovery required", result.stopped
    return result
