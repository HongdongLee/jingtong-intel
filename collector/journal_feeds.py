"""Read dated publications from publishers' and societies' own feeds."""

import re
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit

from feed_errors import PartialFeedError


class ArticleMetadata(HTMLParser):
    def __init__(self):
        super().__init__()
        self.values = {}

    def handle_starttag(self, tag, attrs):
        if tag == "meta":
            attrs = dict(attrs)
            key = attrs.get("name") or attrs.get("property")
            if key and attrs.get("content"):
                self.values.setdefault(key.casefold(), attrs["content"])


def field(row, *names):
    for name in names:
        for child in row:
            if child.tag.rsplit("}", 1)[-1] == name:
                text = "".join(child.itertext()).strip()
                if text:
                    return text
    return ""


def clean_text(value):
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", value)).split())


IMAGE_SKIP = re.compile(r"(?:logo|icon|avatar|emoji|favicon|badge|spinner|pixel|1x1|/static/browse/.*logo|\.svg(?:$|\?))", re.I)


def _valid_cover(base, raw):
    if not isinstance(raw, str):
        return ""
    raw = unescape(raw.strip())
    if not raw or raw.startswith("data:") or IMAGE_SKIP.search(raw):
        return ""
    resolved = urljoin(base, raw)
    target = urlsplit(resolved)
    if target.scheme in ("http", "https") and target.hostname:
        return resolved
    return ""


def _youtube_cover(link):
    target = urlsplit(link)
    if target.hostname not in ("www.youtube.com", "youtube.com", "m.youtube.com", "youtu.be"):
        return ""
    vid = ""
    if target.hostname == "youtu.be":
        vid = target.path.strip("/").split("/")[0]
    elif target.path.rstrip("/") == "/watch":
        vid = dict(parse_qsl(target.query)).get("v", "")
    else:
        m = re.match(r"^/(?:shorts|embed|v)/([^/?#]+)", target.path)
        if m:
            vid = m.group(1)
    if vid and re.fullmatch(r"[A-Za-z0-9_-]{6,20}", vid):
        return f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
    return ""


def _feed_cover(row, link, raw_html):
    for node in row.iter():
        name = node.tag.rsplit("}", 1)[-1]
        if name == "thumbnail":
            cover = _valid_cover(link, node.get("url") or "")
            if cover:
                return cover
        elif name == "enclosure" and (node.get("type") or "").startswith("image/"):
            cover = _valid_cover(link, node.get("url") or "")
            if cover:
                return cover
        elif name == "content" and ((node.get("type") or "").startswith("image/") or node.get("medium") == "image"):
            cover = _valid_cover(link, node.get("url") or "")
            if cover:
                return cover
    for match in re.finditer(r'<img\b[^>]*\bsrc=["\']([^"\']+)["\']', raw_html or "", re.I):
        cover = _valid_cover(link, match.group(1))
        if cover:
            return cover
    return _youtube_cover(link)


def publication_date(value):
    value = value.strip()
    if re.fullmatch(r"\d{4}/\d{2}/\d{2}", value):
        value = value.replace("/", "-")
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            return date.fromisoformat(value)
        if re.match(r"\d{4}-\d{2}-\d{2}T", value):
            result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        else:
            result = parsedate_to_datetime(value)
            if result.tzinfo is None and value.endswith(" -0000"):
                result = result.replace(tzinfo=timezone.utc)
        return result if result.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def date_in_window(published, *, day_only, now, cutoff):
    if isinstance(published, datetime) and day_only:
        published = published.date()
    if isinstance(published, datetime):
        return None if published > now or (cutoff and published < cutoff) else published
    if published and (published > now.date() or (cutoff and published < cutoff.date())):
        return None
    return published


def parse_journal_feed(feed, cfg, days, owner, note, *, fetch, make_item):
    url = feed["url"]
    # A feed may live on a different host from its articles (arXiv's rss.arxiv.org, or a
    # newsletter that moved domains); the config states the host entries must resolve to.
    publisher = feed.get("publisher_host") or urlsplit(url).hostname
    prefixes = feed.get("path_prefixes", ["/"])
    keywords = [word.casefold() for word in feed.get("keywords_any", [])]
    abstract_meta = feed.get("abstract_meta")
    date_meta = feed.get("date_meta")
    day_only = feed.get("date_only", False)
    root = ET.fromstring(fetch(url, cfg).content.lstrip())
    kind = root.tag.rsplit("}", 1)[-1]
    if kind == "rss":
        channel = root.find("channel")
        if channel is None:
            raise ValueError("出版方 RSS 缺少 channel")
        rows = channel.findall("item")
    elif kind == "RDF":
        rows = root.findall("{http://purl.org/rss/1.0/}item")
    elif kind == "feed":
        rows = root.findall("{http://www.w3.org/2005/Atom}entry")
    else:
        raise ValueError("出版方未返回 RSS 或 Atom 订阅")

    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=days) if days else None
    results = []
    errors = []
    for row in rows:
        title = clean_text(field(row, "title"))
        link = field(row, "link")
        if kind == "feed":
            link = next((child.get("href", "") for child in row.findall("{*}link")
                         if child.get("rel", "alternate") == "alternate"), "")
        target = urlsplit(link)
        if (
            not title or target.scheme != "https" or target.hostname != publisher
            or not target.path.startswith(tuple(prefixes))
        ):
            continue
        query = parse_qsl(target.query, keep_blank_values=True)
        if any(key.casefold().startswith("utm_") for key, _ in query):
            target = target._replace(query=urlencode([
                (key, value) for key, value in query if not key.casefold().startswith("utm_")
            ]))
            link = target.geturl()
        raw_body = field(row, "encoded", "description", "summary", "content")
        summary = clean_text(raw_body)
        if not summary and kind == "feed":
            for child in row:
                if child.tag.rsplit("}", 1)[-1] == "group":
                    summary = clean_text(field(child, "description"))
                    if summary:
                        break
        # When an RSS item has no abstract, the title is the only available
        # selection signal before requesting its detail page.
        if keywords and not any(term in f"{title}\n{summary}".casefold() for term in keywords):
            continue

        published = None
        if not date_meta:
            published = date_in_window(
                publication_date(field(row, "published", "pubDate", "date")),
                day_only=day_only, now=now, cutoff=cutoff,
            )
            if not published:
                continue
        cover = _feed_cover(row, link, raw_body)
        if date_meta or (abstract_meta and not summary):
            try:
                response = fetch(link, cfg)
                if urlsplit(response.url).hostname != publisher:
                    raise ValueError("条目跳转至订阅发布方以外的网站")
                metadata = ArticleMetadata()
                metadata.feed(response.text)
                if date_meta:
                    source_date = publication_date(metadata.values.get(date_meta, ""))
                    if not source_date:
                        raise ValueError("原文没有可用的发布日期")
                    published = date_in_window(source_date, day_only=day_only, now=now, cutoff=cutoff)
                if published and abstract_meta and not summary:
                    summary = clean_text(metadata.values.get(abstract_meta, ""))
                    if not summary:
                        raise ValueError("原文没有可用的摘要")
                if not cover:
                    cover = _valid_cover(
                        response.url,
                        metadata.values.get("og:image") or metadata.values.get("twitter:image") or "",
                    )
            except (OSError, ValueError) as error:
                errors.append((link, error))
                continue
        if not published or not summary:
            continue

        item = make_item(link, title, published, owner, note, url, summary[:2000])
        date_field = "published_at" if isinstance(published, datetime) else "published_on"
        item[date_field] = published.isoformat()
        item["body_text"] = summary[:8000]
        if cover:
            item["cover"] = cover
        results.append(item)
    if errors:
        raise PartialFeedError(results, errors)
    return results
