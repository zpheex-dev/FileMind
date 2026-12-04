"""Check static imports, including dependencies imported inside functions."""
import ast
from graphlib import TopologicalSorter
from importlib.util import resolve_name
from pathlib import Path


def test_import_boundaries_and_cycles():
    source = Path(__file__).resolve().parents[1] / "src"
    dependencies = {}
    for path in (source / "filemind").rglob("*.py"):
        name = ".".join(path.relative_to(source).with_suffix("").parts)
        module = name.removesuffix(".__init__")
        package = name.rpartition(".")[0]
        imports = set()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                imports.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                target = resolve_name("." * node.level + (node.module or ""), package)
                imports.add(target)
                imports.update(f"{target}.{alias.name}" for alias in node.names)
        if not module.startswith("filemind.gui"):
            assert not any(i.startswith(("filemind.gui", "PySide6")) for i in imports), module
        if module in {"filemind.inventory", "filemind.workspace", "filemind.scan_workflow"}:
            assert not any(i.startswith(("sqlite3", "filemind.database")) for i in imports), module
        dependencies[module] = imports
    graph = {module: imports & dependencies.keys() for module, imports in dependencies.items()}
    tuple(TopologicalSorter(graph).static_order())
