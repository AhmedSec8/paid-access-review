"""Every number in the READMEs must come from a results file."""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_readme_tables_match_results():
    spec = importlib.util.spec_from_file_location("update_readme", ROOT / "scripts/update_readme.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.main(check=True) == 0


def test_readme_blocks_are_filled():
    import re
    for name in ("README.md", "README.ar.md"):
        text = (ROOT / name).read_text()
        for block in ("gate", "opensaas", "speedpy"):
            m = re.search(rf"<!-- par:{block} -->\n(.*?)<!-- /par:{block} -->", text, re.S)
            assert m and "|" in m.group(1), f"{name}: block {block} is empty"
