"""Read dated interview and news leads directly from publisher RSS / Atom feeds."""

import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from urllib.parse import urlsplit

from cover_extract import extract_rss_cover

ATOM = "{http://www.w3.org/2005/Atom}"


def _field(row, *names):
    for name in names:
        for child in row:
            if child.tag.rsplit("}", 1)[-1] == name:
                text = "".join(child.itertext()).strip()
                if text:
                    return text
    return ""


def episode_url(feed_url, row, *, atom=False):
    if atom:
        link = next((child.get("href", "") for child in row
                     if child.tag.rsplit("}", 1)[-1] == "link"
                     and child.get("rel", "alternate") == "alternate"), "")
        if not link:
            link = next((child.get("href", "") for child in row
                         if child.tag.rsplit("}", 1)[-1] == "link"
                         and child.get("href", "").startswith("https")), "")
        target = urlsplit(link)
        return link if target.scheme == "https" and target.hostname else ""

    link = (row.findtext("link") or "").strip()
    if link:
        target = urlsplit(link)
        if target.scheme == "https" and target.hostname:
            return link
    if urlsplit(feed_url).hostname != "feeds.megaphone.fm":
        return ""

    # The publisher's Megaphone feed may have an enclosure and no episode page.
    enclosure = row.find("enclosure")
    if enclosure is None:
        return ""
    media = urlsplit(enclosure.get("url", "").strip())
    episode = re.fullmatch(r"/([A-Z]{3}\d+)\.mp3", media.path)
    if media.scheme == "https" and media.hostname == "traffic.megaphone.fm" and episode:
        return f"https://player.megaphone.fm/{episode[1]}"
    return ""


def _pub_date(value):
    value = value.strip()
    try:
        date = parsedate_to_datetime(value)
    except (ValueError, TypeError):
        try:
            date = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if date.tzinfo is None:
        if value.endswith(" -0000"):
            # RFC 5322's -0000 is UTC with the sender's local zone unspecified.
            date = date.replace(tzinfo=timezone.utc)
        else:
            return None
    return date


def parse_publisher_rss(feed, cfg, days, owner, note, *, fetch, make_item):
    root = ET.fromstring(fetch(feed["url"], cfg).content)
    if root.tag == "rss":
        channel = root.find("channel")
        if channel is None:
            raise ValueError("媒体订阅未返回 RSS channel")
        rows = channel.findall("item")
        atom = False
    elif root.tag == ATOM + "feed":
        rows = root.findall(ATOM + "entry")
        atom = True
    else:
        raise ValueError("媒体订阅未返回 RSS 或 Atom 订阅")

    parts = [
        rf"(?<!\w){re.escape(term)}(?!\w)" if term.isascii() else re.escape(term)
        for term in feed["keywords_any"]
        if term
    ]
    if not parts:
        raise ValueError("媒体订阅缺少匹配的公司或创始人")
    matches = re.compile("|".join(parts), re.IGNORECASE)
    results = []
    for row in rows:
        title = " ".join(_field(row, "title").split())
        raw_summary = _field(row, "description", "summary", "content")
        raw_html = _field(row, "encoded", "description", "summary", "content")
        summary = " ".join(unescape(re.sub(r"<[^>]+>", " ", raw_summary)).split())
        text = title if feed.get("match_title_only") else f"{title}\n{summary}"
        if not title or not matches.search(text):
            continue
        url = episode_url(feed["url"], row, atom=atom)
        if not url:
            continue

        date = _pub_date(_field(row, "pubDate", "published", "updated"))
        if date is None:
            continue

        item = make_item(feed, owner, note, days, url, title, date.isoformat(), (summary or title)[:400])
        if item:
            byline = _field(row, "creator")
            if not byline:
                if atom and (an := row.find(ATOM + "author")) is not None:
                    byline = _field(an, "name")
                elif not atom:
                    byline = _field(row, "author")
            if byline:
                item["author"] = byline
            cover = extract_rss_cover(row, url, raw_html)
            if cover:
                item["cover"] = cover
            results.append(item)
    return results