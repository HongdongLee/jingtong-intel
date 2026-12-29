"""Dated News entries from scholar homepages.

Entries carry month (sometimes year) precision and have no link of their own:
each keeps a stable anchor on the homepage URL as its identity, and the AIHOT
source registers preserveUrlFragment so the engine keeps the anchor. Month
precision is recorded as the first of that month, year precision as Jan 1,
with the original precision stated in the body.
"""

import hashlib
import re
from datetime import datetime, timezone
from html import unescape
from urllib.parse import urljoin

_NEWS_ANCHOR = re.compile(r'id="news"|class="news"|>\s*(?:Recent\s+)?News\s*<|>\s*动态\s*<', re.I)
_UL = re.compile(r"<ul[^>]*>(.*?)</ul>", re.I | re.S)
_LI = re.compile(r"<li[^>]*>(.*?)</li>", re.I | re.S)
_TAG = re.compile(r"<[^>]+>")
_HREF = re.compile(r'href="([^"]+)"', re.I)
_DATE_YM = re.compile(r"^\s*\[?(\d{4})[.\-/年](\d{1,2})\]?")
_DATE_MY = re.compile(r"^\s*\[?(\d{1,2})[./](\d{4})\]?")
_DATE_Y = re.compile(r"^\s*\[?(\d{4})\]?\s")


def _news_items(html):
    anchor = _NEWS_ANCHOR.search(html)
    if not anchor:
        raise ValueError("主页未找到 News 区块")
    listing = _UL.search(html, anchor.end())
    if not listing:
        raise ValueError("News 区块未找到列表")
    return _LI.findall(listing.group(1))


def parse_home_news(feed, cfg, days, owner, note, *, fetch, make_item):
    url = feed["url"]
    html = fetch(url, cfg).text
    results = []
    for li in _news_items(html):
        text = re.sub(r"\s+", " ", unescape(_TAG.sub(" ", li))).strip()
        if not text:
            continue
        m = _DATE_YM.match(text)
        if m:
            year, month, precision = int(m.group(1)), int(m.group(2)), "月"
        else:
            m = _DATE_MY.match(text)
            if m:
                month, year, precision = int(m.group(1)), int(m.group(2)), "月"
            else:
                m = _DATE_Y.match(text)
                if not m:
                    continue
                year, month, precision = int(m.group(1)), 1, "年"
        if not (1 <= month <= 12 and 2000 <= year <= 2100):
            continue
        date = datetime(year, month, 1, tzinfo=timezone.utc)
        links = list(dict.fromkeys(
            urljoin(url, href) for href in _HREF.findall(li) if not href.startswith("#")
        ))
        anchor = "news-" + hashlib.sha1(text.encode("utf-8")).hexdigest()[:10]
        recorded = "当月1日" if precision == "月" else "当年1月1日"
        body = f"{text}\n（主页 News，原文日期精度为{precision}，按{recorded}记录）"
        if links:
            body += "\n文中链接：" + " ；".join(links)
        base = url if url.endswith("/") else url + "/"
        item = make_item(feed, owner, note, days, base + "#" + anchor,
                         text[:100], date.isoformat(), body)
        if item:
            results.append(item)
    return results