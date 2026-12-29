"""Collect sources whose index pages need bespoke parsing: a daily trade wire and a preprint API.

MRWeb's Daily Research News Online is the market research industry's daily paper. Its home page
lists today's numbered stories, and each story page carries a visible date but no machine-readable
metadata, so the date comes from the rendered text. OSF exposes SocArXiv preprints as JSON with
`date_published` and an abstract, which is enough to score without a second request.
"""

import re
from datetime import datetime, timedelta, timezone
from html import unescape
from urllib.parse import urljoin

from requests import RequestException

from cover_extract import extract_cover_from_html
from feed_errors import PartialFeedError


MRWEB_STORY = re.compile(r'href="([^"]*news\d+\.htm)"', re.I)
MRWEB_TITLE_PREFIX = re.compile(r"^Daily Research News Online no\.\s*\d+\s*-\s*")
MRWEB_DATE = re.compile(
    r"(?:January|February|March|April|May|June|July|August|September|October|November|December)"
    r"\s+\d{1,2}\s+\d{4}"
)
MRWEB_BODY_END = (
    'class="article-additional-links"',  # print/email/share panel that closes the story
    "To receive",
    "The global MR industry's daily paper",
    "Most viewed items",
)


def plain_text(html):
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())


def _in_window(stamp, days):
    """Skip old stories before fetching them; the item builder repeats the check."""
    if not days:
        return True
    return datetime.now(timezone.utc) - stamp <= timedelta(days=days)


def parse_mrweb(feed, cfg, days, owner, note, *, fetch, make_item):
    index = fetch(feed["url"], cfg)
    links = {urljoin(index.url, href) for href in MRWEB_STORY.findall(index.text)}
    if not links:
        raise ValueError("MRWeb 首页未发现新闻链接")
    # The wire numbers stories sequentially, so the highest id is the newest.
    links = sorted(links, key=lambda url: int(re.search(r"news(\d+)\.htm", url, re.I)[1]), reverse=True)

    keywords = [term.casefold() for term in feed.get("keywords_any", ())]
    limit = int(feed.get("limit", 24))
    results = []
    errors = []
    for url in links[:limit]:
        try:
            page = fetch(url, cfg)
            html = page.text
            match = MRWEB_DATE.search(html)
            if not match:
                raise ValueError("MRWeb 原文没有可读的发布日期")
            date = datetime.strptime(match.group(0), "%B %d %Y").replace(tzinfo=timezone.utc)
            if not _in_window(date, days):
                continue
            title_tag = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
            title = plain_text(title_tag.group(1)) if title_tag else ""
            title = MRWEB_TITLE_PREFIX.sub("", title)
            body_html = html[match.end():]
            cuts = [body_html.find(marker) for marker in MRWEB_BODY_END]
            cuts = [cut for cut in cuts if cut > 0]
            if cuts:
                body_html = body_html[:min(cuts)]
            body = plain_text(body_html)
            if len(body) < 60:
                raise ValueError("MRWeb 原文正文为空")
            text = f"{title}\n{body}".casefold()
            if keywords and not any(term in text for term in keywords):
                continue
            item = make_item(feed, owner, note, days, url, title,
                             date.isoformat(), f"{title}\n\n{body}")
            if item:
                cover, _ = extract_cover_from_html(f"<article>{body_html}</article>", page.url)
                if not cover:
                    cover, _ = extract_cover_from_html(html, page.url)
                if cover:
                    item["cover"] = cover
                results.append(item)
        except (RequestException, ValueError) as error:
            errors.append((url, error))

    if errors:
        raise PartialFeedError(results, errors)
    return results


def _preprint_date(attributes):
    stamp = attributes.get("date_published") or attributes.get("date_created") or ""
    if not stamp:
        return ""
    if not re.search(r"(?:Z|[+-]\d{2}:\d{2})$", stamp):
        stamp += "+00:00"
    return stamp


def parse_osf_preprints(feed, cfg, days, owner, note, *, fetch, make_item):
    payload = fetch(feed["url"], cfg, timeout=int(feed.get("timeout", 30))).json()
    rows = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise ValueError("OSF 预印本接口未返回条目列表")

    keywords = [term.casefold() for term in feed.get("keywords_any", ())]
    limit = int(feed.get("limit", 100))
    results = []
    for row in rows[:limit]:
        attributes = row.get("attributes") or {}
        title = plain_text(str(attributes.get("title") or ""))
        stamp = _preprint_date(attributes)
        url = (row.get("links") or {}).get("html") or ""
        summary = plain_text(str(attributes.get("description") or ""))
        if not (title and stamp and url):
            continue
        text = f"{title}\n{summary}".casefold()
        if keywords and not any(term in text for term in keywords):
            continue
        item = make_item(feed, owner, note, days, url, title, stamp, summary or title)
        if item:
            results.append(item)
    return results
