"""In-memory signatures and discovery gaps for a completed scan."""
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from filemind.analyzer.verified import metadata_signature


@dataclass
class Inventory:
    root: Path
    files: dict
    gaps: set

    def uncertain(self, name):
        path = Path(name)
        return any(part.as_posix() in self.gaps for part in (path, *path.parents))


def inventory(root, records, issues):
    root_parts = root.parts if isinstance(root, PurePosixPath) else None
    depth = len(root_parts) if root_parts is not None else 0

    def relative_name(path):
        # On POSIX, compare components directly to avoid walking and rebuilding every ancestor.
        if root_parts is not None and isinstance(path, PurePosixPath):
            parts = path.parts
            if (depth or not path.anchor) and parts[:depth] == root_parts:
                return "/".join(parts[depth:]) or "."
        return path.relative_to(root).as_posix()

    return Inventory(root, {relative_name(m.path): metadata_signature(m) for m in records},
                     {relative_name(i.path) for i in issues})
