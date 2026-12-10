"""do_sync must not bind a page-level name locally (an import inside it made
`_username` local and every sync died with UnboundLocalError)."""

import ast
from pathlib import Path


def test_do_sync_binds_no_page_name():
    tree = ast.parse(Path("app_ui/pages/dashboard.py").read_text(encoding="utf-8"))
    page_names = {"_username", "_token"}
    for fn in ast.walk(tree):
        if isinstance(fn, ast.AsyncFunctionDef) and fn.name == "do_sync":
            bound = set()
            for node in ast.walk(fn):
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    bound |= {a.asname or a.name.split(".")[0] for a in node.names}
                elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                    bound.add(node.id)
            assert not bound & page_names, bound & page_names
            return
    raise AssertionError("do_sync not found")
