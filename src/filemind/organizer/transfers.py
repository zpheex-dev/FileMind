"""Verified transfers. Commit copy identities before publication and remove only after verification."""
from contextlib import contextmanager, ExitStack
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from uuid import uuid4

from filemind.analyzer.verified import OperationCancelled, check_cancel, hash_file, metadata_signature, signature
from filemind.database.journal import stored_text
from filemind.organizer.filesystem import FILE_ERRORS, pinned_directory, rename_new, validate


class SourceChangedError(ValueError):
    pass


def update(db, entry, stage, *, undo_intent=False, **values):
    values["stage"] = stage
    with db:
        db.execute("UPDATE transfers SET " + ",".join(f"{key}=?" for key in values) + " WHERE id=?",
                   (*values.values(), entry))
        if undo_intent:
            db.execute("UPDATE moves SET status='transfer pending', reason='Undo in progress' WHERE id=?", (entry,))


def outcome(db, entry, status, reason=""):
    with db:
        db.execute("UPDATE moves SET status=?,reason=? WHERE id=?", (status, stored_text(reason), entry))


def record(db, entry):
    return db.execute("SELECT m.*, t.* FROM moves m JOIN transfers t USING(id) WHERE m.id=?", (entry,)).fetchone()


def parent_id(parent):
    info = parent.stat() if os.name == "nt" else os.fstat(parent)
    if not info.st_ino:
        raise ValueError("The volume does not provide stable directory identities")
    return json.dumps([info.st_dev, info.st_ino])


def member(parent, name):
    # A pinned directory descriptor keeps I/O on the selected Linux volume after a mount change.
    return (parent if os.name == "nt" else Path("/proc/self/fd") / str(parent)) / name


def sync_dir(parent):
    if os.name != "nt":
        os.fsync(parent)


def set_copy_times(fd, mtime_ns):
    if os.name == "nt":
        import ctypes
        import msvcrt
        # FILETIME counts 100 ns ticks since 1601. Use the already open file handle.
        stamp = ctypes.c_uint64(mtime_ns // 100 + 116444736000000000)
        handle = ctypes.c_void_p(msvcrt.get_osfhandle(fd))
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        if not kernel.SetFileTime(handle, None, ctypes.byref(stamp), ctypes.byref(stamp)):
            raise ctypes.WinError(ctypes.get_last_error())
    else:
        os.utime(fd, ns=(mtime_ns, mtime_ns))


def publish(parent, name, dest):
    rename_new(parent, name, parent, dest)
    sync_dir(parent)


@contextmanager
def locations(row):
    original, dest = Path(row["original"]), Path(row["destination"])
    with pinned_directory(original.parent) as src, pinned_directory(dest.parent) as dst:
        if parent_id(src) != row["source_dir"] or parent_id(dst) != row["target_dir"]:
            raise ValueError("A recorded drive or folder has been replaced")
        yield src, original.name, dst, dest.name


def require_absent(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return
    raise FileExistsError(f"Destination already exists: {path.name}")


def verified_publish(db, row, src, name, expected, dst, target, restoring=False, *, cancel=None):
    entry = row["id"]
    temp_name = f".filemind-{uuid4().hex}.part"
    path, temp = member(src, name), member(dst, temp_name)
    check_cancel(cancel)
    require_absent(member(dst, target))
    update(db, entry, "restoring" if restoring else "copying", temp=temp_name, temp_sig=None, holding=None,
           undo_intent=restoring)
    fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o600)
    created = None
    try:
        with os.fdopen(fd, "wb") as stream:
            created = os.fstat(stream.fileno())
            if not created.st_ino:
                raise ValueError(f"Cannot identify temporary file {temp_name}")
            checksum = hash_file(path, expected, cancel=cancel, output=stream)
            stream.flush()
            if os.name != "nt":
                os.fchmod(stream.fileno(), path.stat().st_mode & 0o777)
            set_copy_times(stream.fileno(), expected[3])
            os.fsync(stream.fileno())
        copied = signature(temp.lstat())
        if checksum != row["checksum"]:
            raise SourceChangedError("Source contents changed during transfer")
        if (copied[:2] != (created.st_dev, created.st_ino) or copied[2] != expected[2]
                or hash_file(temp, copied, cancel=cancel) != checksum):
            raise ValueError("Temporary copy failed verification")
        update(db, entry, "restore verified" if restoring else "verified", temp_sig=json.dumps(copied))
        check_cancel(cancel)
    except FILE_ERRORS:
        if created and created.st_ino and os.path.samestat(created, temp.lstat()):
            temp.unlink()
        raise
    # From rename through post-publication verification the journal owns completion.
    try:
        publish(dst, temp_name, target)
    except FILE_ERRORS as error:
        if not isinstance(error, FileExistsError) and getattr(error, "winerror", None) not in (80, 183):
            raise
        if signature(temp.lstat()) != copied:
            raise ValueError(f"Inspect replaced temporary file {temp_name}") from error
        temp.unlink()
        update(db, entry, "restoring" if restoring else "copying", temp=None, temp_sig=None)
        raise FileExistsError(f"Destination already exists: {target}") from error
    if hash_file(member(dst, target), copied) != checksum:
        raise ValueError("Published file failed verification")
    field = "restored_sig" if restoring else "dest_sig"
    update(db, entry, "restored" if restoring else "published", **{field: json.dumps(copied)})
    return copied


def check_extra_data(path):
    if os.name == "nt":
        import win32file
        import pywintypes
        try:
            streams = win32file.FindStreams(str(path))
        except pywintypes.error as error:
            if error.winerror not in (38, 87):  # EOF or volume without named streams
                raise
        else:
            if any(name != "::$DATA" for _, name in streams):
                raise ValueError("File contains additional Windows data streams")
    elif os.listxattr(path):
        raise ValueError("File has extended attributes that cannot be verified by this transfer")


def remove_verified(db, row, src, name, expected, keep, keeper, keep_sig, undo, cancel=None):
    """Isolate the exact entry, then recheck both copies before unlinking."""
    checksum, entry = row["checksum"], row["id"]
    path, kept = member(src, name), member(keep, keeper)
    holding = f".filemind-{uuid4().hex}.holding"
    held = member(src, holding)
    if hash_file(path, expected, cancel=cancel) != checksum or hash_file(kept, keep_sig, cancel=cancel) != checksum:
        raise ValueError("Contents changed before removal")
    update(db, entry, "undo removing" if undo else "removing", holding=holding, undo_intent=undo)
    check_cancel(cancel)
    rename_new(src, name, src, holding)
    try:
        with locations(row), ExitStack() as locks:
            if os.name == "nt":
                import win32file
                handle = win32file.CreateFile(str(kept), win32file.GENERIC_READ,
                    win32file.FILE_SHARE_READ, None, win32file.OPEN_EXISTING, 0, None)
                locks.callback(handle.Close)
                handle = win32file.CreateFile(str(held), win32file.GENERIC_READ,
                    win32file.FILE_SHARE_READ | win32file.FILE_SHARE_DELETE, None, win32file.OPEN_EXISTING, 0, None)
                locks.callback(handle.Close)
            held_before, kept_before = held.lstat(), kept.lstat()
            if hash_file(held, expected) != checksum or hash_file(kept, keep_sig) != checksum:
                raise ValueError("Verification failed before removal")
            check_extra_data(held)
            # Linux allows writes to the holding file, and ctime can miss a quick edit.
            if os.name != "nt" and hash_file(held, expected) != checksum:
                raise ValueError("Held file contents changed before removal")
            current, keeper_info = held.lstat(), kept.lstat()
            if (signature(current) != tuple(expected) or current.st_ctime_ns != held_before.st_ctime_ns
                    or signature(keeper_info) != tuple(keep_sig) or keeper_info.st_ctime_ns != kept_before.st_ctime_ns):
                raise ValueError("File changed before removal")
            held.unlink()
    except BaseException:
        if state(held, json.dumps(expected), checksum) == "valid":
            rename_new(src, holding, src, name)
        raise
    sync_dir(src)


def start(db, source, destination, metadata, kind, *, backup_root=None, cancel=None, batch=None, source_checksum=None):
    if kind not in ("copy", "move") or source != metadata.path or source == destination:
        raise ValueError("Invalid transfer")
    check_cancel(cancel)
    batch = batch or uuid4().hex
    expected = metadata_signature(metadata)
    with pinned_directory(source.parent) as src, pinned_directory(destination.parent, backup_root=backup_root) as dst:
        validate(src, source.name, expected)
        check_extra_data(member(src, source.name))
        require_absent(member(dst, destination.name))
        checksum = hash_file(member(src, source.name), expected, cancel=cancel)
        if source_checksum is not None and checksum != source_checksum:
            raise SourceChangedError("Source contents changed since preview")
        check_cancel(cancel)
        with db:
            cursor = db.execute("""INSERT INTO moves(batch,root,original,destination,signature,checksum,status)
                VALUES(?,?,?,?,?,?,'transfer pending')""",
                (batch, stored_text(str(source.parent)), stored_text(str(source)), stored_text(str(destination)),
                 json.dumps(expected), checksum))
            entry = cursor.lastrowid
            db.execute("INSERT INTO transfers(id,kind,stage,source_dir,target_dir) VALUES(?,?,?,?,?)",
                       (entry, kind, "queued", parent_id(src), parent_id(dst)))
        row = record(db, entry)
        try:
            copied = verified_publish(db, row, src, source.name, expected, dst, destination.name, cancel=cancel)
            if kind == "move":
                remove_verified(db, row, src, source.name, expected, dst, destination.name, copied, False, cancel)
            with locations(row):
                outcome(db, entry, "moved" if kind == "move" else "copied")
        except FILE_ERRORS as error:
            current = record(db, entry)
            temp = current["temp"]
            if (current["stage"] in ("queued", "copying") or
                    current["stage"] == "verified" and isinstance(error, OperationCancelled)):
                reason = str(error)
                if temp and os.path.lexists(member(dst, temp)):
                    reason += f" · retained temporary file {temp}"
                outcome(db, entry, "cancelled" if isinstance(error, OperationCancelled) else "skipped", reason)
            else:
                recover(db, entry, str(error))
            if backup_root is not None:
                raise
    return batch


def state(path, expected, checksum):
    try:
        path.lstat()
    except FileNotFoundError:
        return "absent"
    if not expected:
        return "other"
    return "valid" if hash_file(path, json.loads(expected)) == checksum else "other"


def _recovered_status(kind, stage, undoing, source, destination):
    if source == "valid" and destination == "valid":
        return "copied"
    if source == "valid" and destination == "absent":
        return "undone" if undoing else "skipped"
    if source == "absent" and destination == "valid" and kind == "move" and (undoing or stage == "removing"):
        return "moved"
    return "transfer pending"


def save_check(db, entry, observed, intent=None):
    observation = json.dumps({"checked_at": datetime.now(timezone.utc).isoformat(),
                              "locations": observed, "intent": intent})
    db.execute("INSERT OR REPLACE INTO recovery_checks VALUES (?,?)", (entry, observation))


def recover(db, entry, reason="Interrupted transfer"):
    row = record(db, entry)
    stage = row["stage"]
    undoing = stage in ("restoring", "restore verified", "restored", "undo removing")
    status = "transfer pending"
    observed = {row["original"]: "unknown", row["destination"]: "unknown"}
    try:
        with locations(row) as (src, name, dst, target):
            holding_parent = dst if undoing else src
            if row["holding"] and os.path.lexists(member(holding_parent, row["holding"])):
                held = member(holding_parent, row["holding"])
                expected = row["dest_sig"] if undoing else row["signature"]
                if state(held, expected, row["checksum"]) != "valid":
                    raise ValueError(f"Inspect retained file {row['holding']}")
                held_path = str(Path(row["destination"] if undoing else row["original"]).parent / row["holding"])
                observed[held_path] = "verified"
                rename_new(holding_parent, row["holding"], holding_parent, target if undoing else name)
                observed[held_path] = "absent"
                sync_dir(holding_parent)
            if row["temp"] and member(src if undoing else dst, row["temp"]).exists():
                reason += f" · retained temporary file {row['temp']}"
            dest_sig = row["dest_sig"] or (row["temp_sig"] if stage == "verified" else None)
            original_sig = row["restored_sig"] or (row["temp_sig"] if stage == "restore verified" else row["signature"])
            source = state(member(src, name), original_sig, row["checksum"])
            observed[row["original"]] = "verified" if source == "valid" else "absent" if source == "absent" else "unknown"
            destination = state(member(dst, target), dest_sig, row["checksum"])
            observed[row["destination"]] = "verified" if destination == "valid" else "absent" if destination == "absent" else "unknown"
            recovered = _recovered_status(row["kind"], stage, undoing, source, destination)
            if destination == "valid" or undoing:
                sync_dir(dst)
            if (undoing and source == "valid") or (not undoing and recovered == "moved"):
                sync_dir(src)
            if destination == "valid" and not row["dest_sig"]:
                update(db, entry, stage, dest_sig=dest_sig)
            if recovered == "copied":
                if undoing:
                    update(db, entry, stage, restored_sig=original_sig)
                elif row["kind"] == "move":
                    reason += " · source retained"
            status = recovered
    except FILE_ERRORS as error:
        reason += f" · {error}"
    with db:
        save_check(db, entry, observed)
        outcome(db, entry, status, reason)


def undo(db, entry):
    row = record(db, entry)
    if row["status"] not in ("copied", "moved"):
        return
    try:
        with locations(row) as (src, name, dst, target):
            copied = json.loads(row["dest_sig"])
            if row["status"] == "copied":
                original = json.loads(row["restored_sig"] or row["signature"])
                if hash_file(member(src, name), original) != row["checksum"]:
                    raise ValueError("Original no longer matches the verified copy")
            else:
                require_absent(member(src, name))
            if row["status"] == "moved":
                original = verified_publish(db, row, dst, target, copied, src, name, restoring=True)
            remove_verified(db, row, dst, target, copied, src, name, original, True)
            outcome(db, entry, "undone")
    except FILE_ERRORS as error:
        if record(db, entry)["status"] == "transfer pending":
            recover(db, entry, f"Undo interrupted · {error}")
        else:
            outcome(db, entry, row["status"], f"Undo blocked · {error}")
