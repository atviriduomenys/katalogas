from __future__ import annotations

import ast
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ADAPTER = "vitrina/structure/spinta.py"

# Modules that still import spinta outside the adapter. Remove a path when its module stops importing spinta.
LEGACY = {
    "vitrina/structure/services.py",
    "vitrina/structure/tasks.py",
    "vitrina/structure/views.py",
}
PRIVATE_LOADER = ("configure_context", "_read_tabular_manifest_rows", "load_manifest_nodes")
SKIPPED_DIRS = {"node_modules", "__pycache__", "tests"}


def _is_spinta(name: str | None) -> bool:
    return name is not None and (name == "spinta" or name.startswith("spinta."))


def _spinta_imports(tree: ast.AST) -> set[str]:
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names if _is_spinta(alias.name))
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and _is_spinta(node.module):
            found.add(node.module)
    return found


def _python_files() -> list[str]:
    files = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in SKIPPED_DIRS]
        for filename in filenames:
            if filename.endswith(".py"):
                files.append((Path(dirpath) / filename).relative_to(ROOT).as_posix())
    return sorted(files)


def test_only_the_adapter_and_legacy_modules_import_spinta():
    importers = set()
    for rel in _python_files():
        if _spinta_imports(ast.parse((ROOT / rel).read_text(encoding="utf-8"))):
            importers.add(rel)

    new = importers - LEGACY - {ADAPTER}
    stale = LEGACY - importers

    assert not new, f"import spinta only through {ADAPTER}: {sorted(new)}"
    assert not stale, f"remove these from LEGACY, they no longer import spinta: {sorted(stale)}"


def test_adapter_imports_only_spinta_lib_and_spyna_and_not_the_private_loader():
    source = (ROOT / ADAPTER).read_text(encoding="utf-8")

    assert _spinta_imports(ast.parse(source)) == {"spinta.lib", "spinta.spyna"}
    assert not [name for name in PRIVATE_LOADER if name in source]
