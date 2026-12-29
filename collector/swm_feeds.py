"""Versioned research and dataset evidence for UIUC's Social World Model."""

import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from html.parser import HTMLParser
from urllib.parse import urlencode

from requests.exceptions import HTTPError, RequestException

from feed_errors import PartialFeedError
from research_feeds import ATOM


HF_DATASET = "https://huggingface.co/datasets/ulab-ai/swm-bench"
DATA_FILE = re.compile(r"\.(?:jsonl?|csv|tsv|parquet|arrow|zip|gz|ndjson)$", re.I)
DATA_HOUSEKEEPING = re.compile(r"^(?:rename|move)\b|\b(?:rm|remove|delete|clean)\b.*\b(?:junk|backups?)\b", re.I)
PAPER_ID = re.compile(r"https?://arxiv\.org/abs/(\d{4}\.\d{4,5})v([1-9]\d*)")
SOCIAL_BELIEF = re.compile(r"\bSWM[- ]Bench\b|\b(?:social|collective) beliefs?\b", re.I)
RESEARCH = re.compile(r"\b(?:experiment|evaluat|benchmark|dataset|ablat|predict|model|method|survey|accurac|result|belief|forecast|correlation|train|performance|baseline|inference)", re.I)


def _recent(timestamp, days):
    when = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    now = datetime.now(timezone.utc)
    return when.tzinfo is not None and when <= now and (not days or when >= now - timedelta(days=days))


class _Blocks(HTMLParser):
    """Capture rendered research paragraphs/tables or the hub's changed-file list."""

    def __init__(self, mode):
        super().__init__()
        self.mode = mode
        self.open_tag = None
        self.depth = 0
        self.parts = []
        self.blocks = []

    def handle_starttag(self, tag, attrs):
        classes = dict(attrs).get("class", "").split()
        if self.open_tag:
            if tag == self.open_tag:
                self.depth += 1
            if tag in {"tr", "th", "td", "br"}:
                self.parts.append(" ")
            return
        if self.mode == "files":
            match = tag == "a" and "d2h-file-name" in classes
        else:
            match = (tag == "p" and "ltx_p" in classes) or (tag == "table" and "ltx_tabular" in classes)
        if match:
            self.open_tag, self.depth, self.parts = tag, 1, []

    def handle_data(self, data):
        if self.open_tag:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if tag == self.open_tag:
            self.depth -= 1
            if not self.depth:
                block = " ".join("".join(self.parts).split())
                if block:
                    self.blocks.append(block)
                self.open_tag = None


def parse_swm_dataset(feed, cfg, days, owner, note, *, fetch, make_item):
    items, errors, visited = [], [], set()
    url = feed["url"]
    while url:
        if url in visited or url.split("?", 1)[0] != feed["url"]:
            raise ValueError("SWM-Bench 数据集历史分页链接异常")
        visited.add(url)
        response = fetch(url, cfg)
        rows = response.json()
        if not isinstance(rows, list):
            raise ValueError("SWM-Bench 数据集提交列表格式异常")
        for row in rows:
            if not _recent(row["date"], days):
                continue
            if not re.fullmatch(r"[a-f0-9]{40}", row["id"]):
                raise ValueError("SWM-Bench 数据集提交标识异常")
            link = HF_DATASET + "/commit/" + row["id"]
            try:
                changed = _Blocks("files")
                changed.feed(fetch(link, cfg).text)
                if not changed.blocks:
                    raise ValueError("数据集提交缺少变更文件清单")
                files = [p for p in changed.blocks if DATA_FILE.search(p) and "backup" not in p.casefold()]
                if not files or DATA_HOUSEKEEPING.search(row["title"]):
                    continue
                body = f"{row['title']}\n{row.get('message', '')}\n变更的数据文件\n" + "\n".join(files)
                item = make_item(feed, owner, note, days, link, "SWM-Bench 数据更新 · " + row["title"], row["date"], body)
                if item:
                    items.append(item)
            except (RequestException, ValueError) as error:
                errors.append((link, error))
        url = response.links.get("next", {}).get("url") if rows and _recent(rows[-1]["date"], days) else None
    if errors:
        raise PartialFeedError(items, errors)
    return items


def _paper_entries(response):
    root = ET.fromstring(response.content)
    if root.tag != ATOM + "feed":
        raise ValueError("arXiv 未返回论文列表")
    entries = {}
    for entry in root.findall(ATOM + "entry"):
        ident = entry.findtext(ATOM + "id", "")
        match = PAPER_ID.fullmatch(ident)
        if not match:
            raise ValueError("arXiv 返回了错误或未标版本的论文")
        entries[(match[1], int(match[2]))] = entry
    return entries


def _text(entry, field):
    return " ".join(entry.findtext(ATOM + field, "").split())


def _changed_claim(previous, current):
    """Require a sizeable new research passage or a changed quantified result."""
    for block in current:
        if block in previous or len(block.split()) < 8 or not RESEARCH.search(block):
            continue
        words = re.findall(r"[a-z]+|\d+(?:\.\d+)?", block.casefold())
        best_ratio, before = 0, []
        for old_block in previous:
            old = re.findall(r"[a-z]+|\d+(?:\.\d+)?", old_block.casefold())
            ratio = SequenceMatcher(None, old, words, autojunk=False).ratio()
            if ratio > best_ratio:
                best_ratio, before = ratio, old
        added = sum(b - a for tag, _, _, a, b in SequenceMatcher(None, before, words, autojunk=False).get_opcodes()
                    if tag in {"insert", "replace"})
        if added >= 8:
            return block
        metric = r"\b(?:accuracy|correlation|score|error|precision|recall|points)\b|%"
        old_numbers = [w for w in before if w[0].isdigit()]
        new_numbers = [w for w in words if w[0].isdigit()]
        if best_ratio >= 0.8 and re.search(metric, block, re.I) and new_numbers != old_numbers:
            return block
    return ""


def _revision_evidence(previous, entry, old_id, new_id, cfg, fetch, cache):
    # Paragraphs and tables exclude bylines, HTML version banners and asset URLs.
    old_summary, summary = _text(previous, "summary"), _text(entry, "summary")
    if old_summary != summary:
        evidence = _changed_claim(re.split(r"(?<=\.)\s+", old_summary), re.split(r"(?<=\.)\s+", summary))
        if evidence:
            return evidence
    for ident in (old_id, new_id):
        if ident not in cache:
            try:
                response = fetch("https://arxiv.org/html/" + ident, cfg)
            except HTTPError as error:
                if error.response is not None and error.response.status_code == 404:
                    cache[ident] = []
                    continue
                raise
            blocks = _Blocks("paper")
            blocks.feed(response.text)
            cache[ident] = blocks.blocks
    if cache[old_id] and cache[new_id]:
        return _changed_claim(cache[old_id], cache[new_id])
    return ""


def parse_swm_papers(feed, cfg, days, owner, note, *, fetch, make_item):
    authors = {a.casefold() for a in feed["authors_any"]}
    items, errors = [], []
    latest = _paper_entries(fetch(feed["url"], cfg))
    for (paper, version), entry in latest.items():
        names = {a.findtext(ATOM + "name", "").casefold() for a in entry.findall(ATOM + "author")}
        if not authors.intersection(names) or not SOCIAL_BELIEF.search(_text(entry, "title") + " " + _text(entry, "summary")):
            continue
        if not _recent(_text(entry, "updated"), days):
            continue
        href = "https://arxiv.org/abs/" + paper
        try:
            versions = {(paper, version): entry}
            # Replay neighbouring versions so a later byline fix cannot hide a real change.
            for start in range(1, version, 50):
                ids = [f"{paper}v{i}" for i in range(start, min(version, start + 50))]
                query = urlencode({"id_list": ",".join(ids), "max_results": len(ids)})
                versions.update(_paper_entries(fetch("https://export.arxiv.org/api/query?" + query, cfg)))
            if any((paper, i) not in versions for i in range(1, version + 1)):
                raise ValueError("arXiv 缺少比对所需的论文版本")
            cache = {}
            first = _text(versions[(paper, 1)], "published")
            for i in range(1, version + 1):
                row = versions[(paper, i)]
                date = first if i == 1 else _text(row, "updated")
                if not _recent(date, days):
                    continue
                title, summary = _text(row, "title"), _text(row, "summary")
                if i > 1:
                    changed = _revision_evidence(versions[(paper, i - 1)], row, f"{paper}v{i - 1}", f"{paper}v{i}", cfg, fetch, cache)
                    if not changed:
                        continue
                    title = f"论文修订 v{i} · {title}"
                    summary = f"首稿日期 {first[:10]}，v{i} 修订日期 {date[:10]}。\n与上一版比对的研究内容\n{changed}\n\n{summary}"
                else:
                    summary = f"论文首稿 v1 · {first[:10]}\n{summary}"
                item = make_item(feed, owner, note, days, f"{href}v{i}", title, date, summary)
                if item:
                    items.append(item)
        except (RequestException, ValueError, ET.ParseError) as error:
            errors.append((f"{href}v{version}", error))
    if errors:
        raise PartialFeedError(items, errors)
    return items
