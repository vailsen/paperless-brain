"""NiceGUI 4 keys event listeners by int: a hand-built socket event that sends
the id as a quoted string hits no listener (KeyError on the server) — every
citation, document and note link in the chat was dead that way."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_no_hand_built_event_quotes_its_listener_id():
    bad = []
    for f in (ROOT / "app_ui").rglob("*.py"):
        for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r"listener_id:\s*['\"]\{", line):
                bad.append(f"{f.relative_to(ROOT)}:{n}")
    assert not bad, bad
