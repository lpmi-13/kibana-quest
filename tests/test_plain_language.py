"""Learner copy uses the Kibana Guide avoid list and short sentences."""

import json
import re
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path

from quest.catalog import choose

ROOT = Path(__file__).resolve().parents[1]
AVOID = json.loads((ROOT / "learning/plain-language.json").read_text())["avoid"]


class VisibleText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.skip = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.skip += 1

    def handle_endtag(self, tag):
        if tag in {"script", "style"}:
            self.skip -= 1

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def text_files():
    for path in (ROOT / "runbooks").glob("*.md"):
        content = re.sub(r"```.*?```", "", path.read_text(), flags=re.S)
        yield path, content
    for path in (ROOT / "services/quest/quest/page.html", ROOT / "services/quest/quest/kibana-wait.html"):
        parser = VisibleText()
        parser.feed(path.read_text())
        yield path, " ".join(parser.parts)
    started = datetime(2026, 12, 2, 14, 2, tzinfo=timezone.utc)
    for kind in ("release", "client", "lock", "deep_error", "slow_query", "retries"):
        incident = choose(17, kind)
        reveal = incident.reveal(12345)
        yield Path(f"incident {kind}"), " ".join((
            incident.page(started, started + timedelta(minutes=6)),
            reveal["cause"], reveal["fix"],
        ))


def test_learner_copy():
    for path, content in text_files():
        words = re.findall(r"[a-z]+", content.casefold())
        assert not set(words).intersection(AVOID), path
        for sentence in re.split(r"(?<=[.!?])\s+", content):
            assert len(sentence.split()) <= 25, (path, sentence)
        assert ";" not in content, path
