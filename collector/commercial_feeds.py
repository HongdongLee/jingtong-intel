"""Collect official commercial research from dated RSS posts and article indexes."""

import json
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from email.utils import parsedate_to_datetime
from html import unescape
from html.parser import HTMLParser
from itertools import islice
from typing import NamedTuple
from urllib.parse import urljoin, urlsplit, urlunsplit


from requests import ConnectionError, RequestException, Timeout
from requests.exceptions import ProxyError, SSLError
from requests.utils import requote_uri

from feed_errors import PartialFeedError


VOID = set("area base br col embed hr img input link meta param source track wbr".split())
IMAGE_SKIP = re.compile(r"(?:logo|icon|avatar|emoji|favicon|badge|spinner|pixel|1x1|\.svg(?:$|\?))", re.I)


def _ld_image(value):
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return value.get("url") or value.get("contentUrl") or ""
    if isinstance(value, list):
        for entry in value:
            got = _ld_image(entry)
            if got:
                return got
    return ""


def _valid_image_url(base, raw):
    if not isinstance(raw, str):
        return ""
    raw = unescape(raw.strip())
    if not raw or raw.startswith("data:"):
        return ""
    resolved = urljoin(base, raw)
    parsed = urlsplit(resolved)
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return requote_uri(resolved)
    return ""


def normalized(text):
    return " ".join(text.split())


class Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def plain_text(value):
    parser = Text()
    parser.feed(value)
    return normalized(" ".join(parser.parts))


def local_url(base, href):
    if not href:
        return ""
    parsed = urlsplit(urljoin(base, href))
    if parsed.scheme != "https" or parsed.netloc != urlsplit(base).netloc or parsed.query:
        return ""
    return requote_uri(urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", "")))


class PageElement(NamedTuple):
    tag: str
    active: bool
    parts: list | None
    classes: frozenset = frozenset()
    field: str = ""


class OfficialPage(HTMLParser):
    def __init__(self, url, feed):
        super().__init__()
        self.url = url
        self.feed_config = feed
        self.stack = []
        self.links = {}
        self.meta = {}
        self.times = set()
        self.paragraphs = []
        self.images = []
        self.structured = {}
        self.title_parts = []
        self.fields = {}
        self.raw = ""

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "meta":
            key = attrs.get("property") or attrs.get("name")
            if key and (key not in self.meta or not self.meta[key]):
                self.meta[key] = attrs.get("content", "")
        if tag == "time" and attrs.get("datetime"):
            self.times.add(attrs["datetime"])
        if tag == "a" and "href" in attrs and "article_path" in self.feed_config:
            url = local_url(self.url, attrs["href"])
            required = self.feed_config.get("link_parent")
            if url and re.fullmatch(self.feed_config["article_path"], urlsplit(url).path):
                if not required or any(node.tag == required for node in self.stack):
                    self.links[url] = None
        if tag == "img":
            in_active = self.stack[-1].active if self.stack else False
            if in_active:
                src = (attrs.get("src") or attrs.get("data-src") or "").strip()
                if src and not src.startswith("data:") and not IMAGE_SKIP.search(src):
                    self.images.append(src)
            return
        if tag in VOID:
            return
        self.stack.append(self.element(tag, attrs))

    def element(self, tag, attrs):
        scope = self.feed_config.get("body_scope", "article")
        active = (self.stack[-1].active if self.stack else False) or tag == scope or attrs.get("data-framer-name") == scope
        if tag in ("aside", "nav", "footer", "header"):
            active = False
        capture = tag == "title" or (tag == "p" and active)
        structured = tag == "script" and attrs.get("type") == "application/ld+json"
        return PageElement(tag, active, [] if capture or structured else None)

    def handle_data(self, data):
        for node in reversed(self.stack):
            if node.parts is not None:
                node.parts.append(data)
                break

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            node = self.stack[i]
            if node.tag != tag:
                continue
            del self.stack[i:]
            parts = node.parts
            if node.field and parts:
                self.fields.setdefault(node.field, []).append(normalized("".join(parts)))
                break
            if parts and tag == "p":
                sentence = normalized("".join(parts))
                if len(sentence) >= 20:
                    self.paragraphs.append(sentence)
            if parts and tag == "title":
                self.title_parts.append(normalized("".join(parts)))
            if parts and tag == "script":
                try:
                    obj = json.loads("".join(parts))
                except ValueError:
                    return
                nodes = obj.get("@graph", [obj]) if isinstance(obj, dict) else obj
                if not isinstance(nodes, list):
                    return
                for node in nodes:
                    if isinstance(node, dict) and node.get("@type") in ("BlogPosting", "NewsArticle", "Article"):
                        mep = node.get("mainEntityOfPage")
                        mep_url = mep if isinstance(mep, str) else (mep.get("@id") or mep.get("url") or "" if isinstance(mep, dict) else "")
                        entity = node.get("url") or str(node.get("@id", "")).split("#")[0] or str(mep_url).split("#")[0]
                        if entity and self._same_page(entity):
                            self.structured = node
            break

    def _same_page(self, entity):
        """JSON-LD 的 url 常带 canonical www 前缀，与抓取域名的 www 变体视为同一页。"""
        a, b = urlsplit(self.url), urlsplit(entity)
        return (a.scheme == b.scheme
                and a.netloc.removeprefix("www.") == b.netloc.removeprefix("www.")
                and a.path.rstrip("/") == b.path.rstrip("/"))

    def article(self):
        meta, ld = self.meta, self.structured
        date = meta.get("article:published_time") or ld.get("datePublished")
        if not date and self.feed_config.get("single_article_time") and len(self.times) == 1:
            date = next(iter(self.times))
        if not date and self.feed_config.get("visible_date_regex"):
            match = re.search(self.feed_config["visible_date_regex"], self.raw)
            if match:
                try:
                    date = datetime.strptime(
                        match.group(0), self.feed_config.get("visible_date_format", "%B %d, %Y")
                    ).date().isoformat()
                except ValueError:
                    date = None
        title = ld.get("headline") or meta.get("og:title", "") or (self.title_parts[0] if self.title_parts else "")
        title = unescape(title)
        summary = ld.get("description") or meta.get("description", "") or meta.get("og:description", "")
        body = "\n\n".join(dict.fromkeys(self.paragraphs))
        return self.url, title, date, summary, body

    def cover_url(self):
        candidates = [
            self.meta.get("og:image", ""),
            self.meta.get("twitter:image", ""),
            _ld_image(self.structured.get("image")),
            *self.images,
        ]
        for raw in candidates:
            url = _valid_image_url(self.url, raw)
            if url:
                return url
        return ""


def _rss_image(row, base, raw_html):
    for child in row:
        name = child.tag.rsplit("}", 1)[-1]
        if name == "enclosure" and (child.get("type") or "").startswith("image/"):
            url = _valid_image_url(base, child.get("url") or "")
            if url:
                return url
        if name in ("thumbnail", "content"):
            url = _valid_image_url(base, child.get("url") or "")
            if url and not IMAGE_SKIP.search(url):
                return url
    for match in re.finditer(r'<img\b[^>]*\bsrc=["\']([^"\']+)["\']', raw_html or "", re.I):
        src = match.group(1)
        if not IMAGE_SKIP.search(src):
            url = _valid_image_url(base, src)
            if url:
                return url
    return ""


def rss_posts(content, base):
    root = ET.fromstring(content)
    if root.tag != "rss" or root.find("channel") is None:
        raise ValueError("商业机构订阅未返回 RSS channel")
    for row in root.findall("channel/item"):
        url = local_url(base, (row.findtext("link") or "").strip())
        try:
            timestamp = parsedate_to_datetime(row.findtext("pubDate") or "").isoformat()
        except (TypeError, ValueError):
            continue
        title = row.findtext("title") or ""
        raw_desc = row.findtext("description") or ""
        raw_encoded = row.findtext("{http://purl.org/rss/1.0/modules/content/}encoded") or ""
        summary = plain_text(raw_desc)
        body = plain_text(raw_encoded)
        cover = _rss_image(row, url or base, raw_encoded or raw_desc)
        yield url, title, timestamp, summary, body, cover


class CompetitorPage(OfficialPage):
    """Only the company's article body, byline and explicitly cited original source."""
    def __init__(self, url, feed):
        super().__init__(url, feed)
        self.template = feed["detail_template"]
        self.byline_dates = set()
        self.source_links = []

    def handle_starttag(self, tag, attrs):
        if tag == "br":
            self.handle_data(" ")
        super().handle_starttag(tag, attrs)

    def handle_data(self, data):
        # Interactive annotations are rendered separately from their paragraph on humans&.
        if any(node.classes.intersection({"fnref", "fnote"}) for node in reversed(self.stack)):
            return
        super().handle_data(data)

    def element(self, tag, attrs):
        classes = frozenset(attrs.get("class", "").split())
        ancestors = {name for node in self.stack for name in node.classes}
        field = ""
        active = self.stack[-1].active if self.stack else False
        if self.template == "humansand_blog":
            active |= tag == "article" and "article-content" in classes
            if "article-hero" in ancestors and "article-meta" in classes:
                field = "byline"
        elif self.template == "aaru_research":
            active |= "story" in ancestors and "article" in ancestors and "prose" in classes
            if "references" in ancestors or "references" in classes:
                active = False
            if tag == "time" and "byline" in ancestors and attrs.get("datetime"):
                self.byline_dates.add(attrs["datetime"])
        else:
            active |= "story" in ancestors and "article" in ancestors and "blocks" in classes
            if tag == "li" and {"hero", "meta"} <= ancestors:
                field = "case_meta"
            if tag == "a" and {"blocks", "source"} <= ancestors:
                href = attrs.get("href", "").strip()
                parsed = urlsplit(href)
                if parsed.scheme == "https" and parsed.hostname and parsed.hostname != urlsplit(self.url).hostname:
                    self.source_links.append(href)

        if tag == "h1" and ancestors.intersection({"hero", "article-hero"}):
            field = "headline"
        if tag in {"aside", "nav", "footer", "header", "figure", "noscript"}:
            active = False
        capture = field or tag == "title" or (tag == "p" and active and "source" not in classes)
        structured = tag == "script" and attrs.get("type") == "application/ld+json"
        return PageElement(tag, active, [] if capture or structured else None, classes, field)

    def article(self):
        url, title, date, summary, body = super().article()
        if self.fields.get("headline"):
            title = self.fields["headline"][0]
        if not date and self.template == "humansand_blog":
            for line in self.fields.get("byline", []):
                tail = line.rsplit("·", 1)[-1].strip()
                try:
                    self.byline_dates.add(datetime.strptime(tail, "%B %d, %Y").date().isoformat())
                except ValueError:
                    continue
        if not date and len(self.byline_dates) == 1:
            date = next(iter(self.byline_dates))
        if self.template == "aaru_case" and body:
            cited = [line for line in self.fields.get("case_meta", [])
                     if re.match(r"^Source\s*[:—–-]\s*\S", line, re.I)]
            body = "\n\n".join(dict.fromkeys([*cited, *self.source_links, body]))
        return url, title, date, summary, body


def read_page(response, feed):
    page_class = CompetitorPage if "detail_template" in feed else OfficialPage
    page = page_class(response.url, feed)
    text = response.content.decode("utf-8-sig")
    page.raw = text
    page.feed(text)
    return page


def read_article_page(url, feed, cfg, fetch, errors):
    # A single failed article must not force a complete re-fetch of the index.
    # Do not retry HTTP errors, redirects, or TLS certificate failures.
    for attempt in range(2):
        try:
            response = fetch(url, cfg)
            break
        except RequestException as exc:
            transient = isinstance(exc, (Timeout, ConnectionError))
            if isinstance(exc, ProxyError):
                transient = False
            if isinstance(exc, SSLError):
                transient = "EOF" in str(exc).upper()
            if attempt == 0 and transient:
                time.sleep(1.5)
                continue
            errors.append((url, exc))
            return None, ""
    try:
        if local_url(url, response.url).rstrip("/") != url.rstrip("/"):
            raise ValueError("原文链接已转向其他页面")
        page = read_page(response, feed)
        return page.article(), page.cover_url()
    except (RequestException, ValueError) as exc:
        errors.append((url, exc))
        return None, ""


def read_article(url, feed, cfg, fetch, errors):
    post, _ = read_article_page(url, feed, cfg, fetch, errors)
    return post


def index_posts(feed, cfg, fetch, listing, errors):
    index = read_page(listing, feed)
    if not index.links:
        raise ValueError("商业机构目录未发现符合路径的文章")
    for url in islice(index.links, 12):
        post, cover = read_article_page(url, feed, cfg, fetch, errors)
        if post:
            yield (*post, cover)


def parse_commercial_feed(feed, cfg, days, owner, note, *, fetch, make_item):
    listing = fetch(feed["url"], cfg)
    errors = []
    if "article_path" in feed:
        posts = index_posts(feed, cfg, fetch, listing, errors)
    else:
        posts = rss_posts(listing.content, listing.url)
        if feed.get("read_article"):
            posts = islice(posts, 12)
    results = []
    dated = 0
    for url, title, timestamp, summary, body, cover in posts:
        if not (url and title and timestamp and (summary or body)):
            continue
        day_only = bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", timestamp))
        # The existing item builder compares instants. Restore source precision before returning.
        instant = timestamp + "T00:00:00+00:00" if day_only else timestamp
        try:
            date = datetime.fromisoformat(instant.replace("Z", "+00:00"))
        except ValueError:
            continue
        if date.tzinfo is None:
            continue
        dated += 1
        keywords = feed.get("keywords_any", ())
        if keywords:
            text = "\n".join((title, summary, body)).casefold()
            if not any(term.casefold() in text for term in keywords):
                continue
        excluded_titles = feed.get("exclude_title_keywords", ())
        if excluded_titles:
            lowered_title = title.casefold()
            if any(term.casefold() in lowered_title for term in excluded_titles):
                continue
        item = make_item(feed, owner, note, days, url, title, instant, body or summary)
        if not item:
            continue
        if summary:
            item["summary"] = normalized(summary)[:2000]
        if not body and feed.get("read_article"):
            article, page_cover = read_article_page(url, feed, cfg, fetch, errors)
            if article and article[4]:
                body = article[4]
                item["body_text"] = body[:8000]
            if not cover and page_cover:
                cover = page_cover
        if cover:
            item["cover"] = cover
        if not body:
            item.pop("body_text", None)
        elif feed.get("body_max_chars"):
            # Opt-in for long official research articles; the engine retains at most 20k.
            limit = int(feed["body_max_chars"])
            if not 8000 <= limit <= 20000:
                raise ValueError("body_max_chars must be between 8000 and 20000")
            item["body_text"] = body[:limit]
        if day_only:
            item.pop("published_at", None)
            item["published_on"] = timestamp
        results.append(item)
    if errors:
        raise PartialFeedError(results, errors)
    if not dated:
        raise ValueError("商业机构入口未提供带发布日期、文本和原文链接的文章")
    return results
