"""In-memory signatures and discovery gaps for a completed scan."""
from dataclasses import dataclass
from pathlib import Path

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
    return Inventory(root, {m.path.relative_to(root).as_posix(): metadata_signature(m) for m in records},
                     {i.path.relative_to(root).as_posix() for i in issues})
