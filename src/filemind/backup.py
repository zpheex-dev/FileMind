"""Read-only folder pairing and journaled, no-overwrite backup copies."""
from dataclasses import dataclass
from pathlib import Path
import stat

from filemind.analyzer.metadata import analyze_file
from filemind.analyzer.verified import check_cancel, hash_file, metadata_signature, signature
from filemind.database.inventory import compare, scan_inventory
from filemind.organizer import transfers
from filemind.organizer.filesystem import FILE_ERRORS, directory_identity, pinned_directory


@dataclass
class BackupPreview:
    source: Path
    destination: Path
    identity: list
    rows: dict
    missing: dict


def _missing_status(source, destination, name, expected, cancel):
    # The inventory omits links and special files. They still occupy paths.
    try:
        for parent in reversed(Path(name).parents):
            try:
                info = (destination / parent).lstat()
            except FileNotFoundError:
                break
            if (not stat.S_ISDIR(info.st_mode) or
                    getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                return "Conflicting"
        try:
            (destination / name).lstat()
        except FileNotFoundError:
            pass
        else:
            return "Conflicting"
        hash_file(source, expected, cancel)
    except InterruptedError:
        raise
    except FILE_ERRORS:
        return "Unreadable"
    return "Missing"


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
        rows, missing = {}, {}
        for name, _, _, _, comparison in compare(left, right, cancel, verify=True, match_mtime=False):
            check_cancel(cancel)
            if comparison == "Added":
                continue
            if comparison == "Removed":
                status = _missing_status(source / name, destination, name, left.files[name], cancel)
                if status == "Missing":
                    missing[name] = left.files[name]
            elif comparison == "SHA-256 match":
                status = "Verified-identical"
            elif comparison.startswith("Changed"):
                status = "Conflicting"
            else:
                status = "Unreadable"
            rows[name] = status
        if directory_identity(destination.stat()) != identity:
            raise ValueError("Backup destination changed during preview")
        return BackupPreview(source, destination, identity, rows, missing)


def copy_missing(journal, plan, names, cancel):
    copied = 0
    with journal._session() as db:
        for name in dict.fromkeys(names):
            check_cancel(cancel)
            if name not in plan.missing:
                raise ValueError("Select a missing file from the preview")
            source = plan.source / name
            record = analyze_file(source, extract_content=False)
            if metadata_signature(record) != plan.missing[name]:
                raise ValueError(f"Source changed since preview: {name}")
            target = plan.destination / name
            root = plan.destination, plan.identity
            try:
                batch = transfers.start(db, source, target, record, "copy", backup_root=root)
            except FileExistsError:
                with pinned_directory(target.parent, backup_root=root) as parent:
                    published = transfers.member(parent, target.name)
                    existing_hash = hash_file(published, signature(published.lstat()), cancel)
                    if existing_hash == hash_file(source, plan.missing[name], cancel):
                        continue
                raise
            status, reason = db.execute("SELECT status,reason FROM moves WHERE batch=?", (batch,)).fetchone()
            if status != "copied":
                raise ValueError(f"{name}: {reason or status}")
            copied += 1
    return copied
