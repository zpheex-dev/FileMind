"""Cleanup candidates and estimated bytes released after emptying Trash."""
from collections import Counter, defaultdict
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime, timedelta

from filemind.analyzer.metadata import FileMetadata
from filemind.analyzer.verified import check_cancel, hash_file, metadata_signature, signature
from filemind.duplicate_detector.detector import DuplicateResult, find_duplicates


@dataclass
class Candidate:
    record: FileMetadata
    reasons: list
    links: int
    group: str | None = None


def candidates(root, records, downloads, cancel, *, duplicate_result: DuplicateResult | None = None, mode="all"):
    if mode not in ("all", "duplicates", "age"):
        raise ValueError(f"Unknown cleanup mode: {mode}")
    if mode == "duplicates" and duplicate_result is None:
        raise ValueError("Review requires a completed duplicate check.")
    if mode == "all" and duplicate_result is None:
        duplicate_result = find_duplicates(records, cancellation_event=cancel)
    check_cancel(cancel)
    groups = {}
    issues = ()
    if mode != "age" and duplicate_result is not None:
        groups = {path: group.sha256 for group in duplicate_result.groups for path in group.files}
        issues = duplicate_result.issues
    folder_sizes = _folder_sizes(root, records, cancel) if mode == "all" else {}
    cutoff = datetime.now() - timedelta(days=90)
    rows = {}
    for record in records:
        check_cancel(cancel)
        path = record.path
        reasons = []
        if folder_sizes:
            folder = next((p for p in path.parents if folder_sizes[p] >= 100 * 1024**2), None)
            if folder:
                reasons.append(f"Large folder · {folder.relative_to(root)} ({folder_sizes[folder]:,} bytes)")
        if (mode != "duplicates" and downloads and path.is_relative_to(downloads)
                and record.modified_at and record.modified_at < cutoff):
            reasons.append("Download last modified over 90 days ago")
        group = groups.get(path)
        if group:
            reasons.append(f"Exact duplicate · {group[:12]}")
        if reasons:
            try:
                info = path.lstat()
            except OSError:
                continue
            if signature(info) == metadata_signature(record):
                rows[path] = Candidate(record, reasons, info.st_nlink, group)
    return rows, issues


def _folder_sizes(root, records, cancel):
    folder_sizes = Counter()
    seen = set()
    for record in records:
        check_cancel(cancel)
        parent = record.path.parent
        for folder in (parent, *parent.parents):
            if folder == root or not folder.is_relative_to(root):
                break
            key = folder, record.identity or record.path
            if key not in seen:
                seen.add(key)
                folder_sizes[folder] += record.size_bytes or 0
    return folder_sizes


def estimated_bytes(rows, selected):
    counts = defaultdict(list)
    for path in set(selected):
        row = rows[path]
        counts[row.record.identity].append(row)
    return sum(group[0].record.size_bytes for group in counts.values()
               if len(group) == group[0].links and group[0].links > 0)


def check_for_trash(rows, selected, keepers, cancel, *, store=None):
    if store is None:
        return _check_for_trash(rows, selected, keepers, cancel)
    with store.mutation():
        return _check_for_trash(rows, selected, keepers, cancel)


def _check_for_trash(rows, selected, keepers, cancel):
    from filemind.organizer.filesystem import FILE_ERRORS, pinned_directory, validate

    selected = tuple(dict.fromkeys(selected))
    if set(selected).intersection(keepers.values()):
        raise ValueError("A selected file is marked as a keeper.")
    outcomes = []
    for path in selected:
        if cancel.is_set():
            break
        row = rows[path]
        try:
            expected = metadata_signature(row.record)
            with ExitStack() as pins:
                parent = pins.enter_context(pinned_directory(path.parent))
                candidate = validate(parent, path.name, expected)
                if row.group:
                    keeper = keepers[row.group]
                    if keeper == path or rows[keeper].group != row.group:
                        raise ValueError("Choose another verified copy to keep.")
                    pins.enter_context(pinned_directory(keeper.parent))
                    keep_sig = metadata_signature(rows[keeper].record)
                    before = keeper.lstat()
                    if hash_file(path, expected, cancel) != row.group or hash_file(keeper, keep_sig, cancel) != row.group:
                        raise ValueError("The selected copy or keeper has changed.")
                    current = keeper.lstat()
                    if signature(current) != keep_sig or current.st_ctime_ns != before.st_ctime_ns:
                        raise ValueError("The keeper changed before Trash.")
                # Check the name the user will see in their file manager.
                current = path.lstat()
                if signature(current) != expected or current.st_ctime_ns != candidate.st_ctime_ns:
                    raise ValueError("The selected file changed before Trash.")
                check_cancel(cancel)
        except InterruptedError:
            break
        except FILE_ERRORS as error:
            outcomes.append((path, str(error)))
        else:
            # QFile.moveToTrash resolves the name again and cannot require the verified identity.
            outcomes.append((path, "Skipped. System Trash cannot confirm the file at this path is still the one reviewed."))
    return outcomes
