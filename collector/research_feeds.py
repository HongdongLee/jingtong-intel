"""Read releases and feature commits from GitHub's public Atom feeds."""

import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from urllib.parse import urlsplit

from requests.exceptions import RequestException

from feed_errors import PartialFeedError


ATOM = "{http://www.w3.org/2005/Atom}"
RELEASE_TIME = re.compile(r'(released|tagged) this\s*<relative-time\b[^>]*\bdatetime="([^"]+)"')
NONFINAL_RELEASE = re.compile(r'class="[^"]*\bLabel\b[^"]*"[^>]*>\s*(?:Pre-release|Draft)\s*<')
FEATURE_COMMIT = re.compile(
    r"^(?:(?:\[feat\]|(?:feat|perf|enhancement)(?:\([^)]*\))?!?:)"
    r"|(?:add|adds|allow|introduce|implement|support|enable|release|launch|optimize|expand))\s+\S"
    r"|^(?:新增|实现|支持|发布|引入|开放).+",
    re.I,
)
ROUTINE_COMMIT = re.compile(
    r"^(?:feat|perf)\((?:ci|deps|docs?|tests?)\)"
    r"|^add(?:s)?\s+(?:docs?|documentation|readme|badges?|license|a\s+test|tests?)\b"
    r"|\[skip ci\]",
    re.I,
)


class _PlainText(HTMLParser):
    BLOCK_TAGS = {"br", "div", "h1", "h2", "h3", "h4", "li", "ol", "p", "pre", "ul"}

    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in self.BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data):
        self.parts.append(data)


def _entry_body(entry):
    content = entry.find(ATOM + "content")
    if content is None:
        return ""
    source = "".join(content.itertext())
    if content.get("type") == "html":
        parser = _PlainText()
        parser.feed(source)
        parser.close()
        source = "".join(parser.parts)
    return "\n".join(line.strip() for line in source.splitlines() if line.strip())


def _release_time(url, cfg, fetch):
    page = fetch(url, cfg).text
    match = RELEASE_TIME.search(page)
    if match is None:
        raise ValueError(f"GitHub 发布页缺少公开发布时间：{url}")
    status, timestamp = match.groups()
    if status == "tagged" or NONFINAL_RELEASE.search(page):
        return None
    return timestamp


def parse_github_atom(feed, cfg, days, owner, note, *, fetch, make_item):
    activity = feed["activity"]
    if activity not in {"releases", "commits"}:
        raise ValueError(f"未知 GitHub Atom 活动类型：{activity}")
    feed_url = urlsplit(feed["url"])
    if feed_url.scheme != "https" or feed_url.netloc != "github.com":
        raise ValueError("GitHub Atom 地址必须使用 github.com")
    repo = "/".join(feed_url.path.split("/")[:3])
    root = ET.fromstring(fetch(feed["url"], cfg).content)
    if root.tag != ATOM + "feed":
        raise ValueError("GitHub 未返回 Atom feed")
    suffix = r"releases/tag/[^/]+(?:/[^/]+)*" if activity == "releases" else r"commit/[\da-f]{40}"
    item_path = re.compile(re.escape(repo) + "/" + suffix, re.I)
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=days) if days else None
    keywords = [term.casefold() for term in feed.get("title_keywords", [])]
    out = []
    errors = []
    for entry in root.findall(ATOM + "entry"):
        link = entry.find(ATOM + "link[@rel='alternate']")
        if link is None:
            continue
        url = link.get("href", "")
        target = urlsplit(url)
        if (target.scheme != "https" or target.netloc != "github.com" or target.query or target.fragment
                or not item_path.fullmatch(target.path)):
            continue
        updated = entry.findtext(ATOM + "updated", "").strip()
        try:
            activity_time = datetime.fromisoformat(updated.replace("Z", "+00:00"))
        except ValueError:
            continue
        if activity_time.tzinfo is None or activity_time > now or (cutoff and activity_time < cutoff):
            continue
        title = entry.findtext(ATOM + "title", "").strip()
        body = _entry_body(entry)
        if activity == "releases":
            if feed.get("version_tags_only"):
                version = target.path.rsplit("/", 1)[-1]
                if not re.fullmatch(r"v\d+(?:\.\d+){1,2}", version):
                    continue
            body = re.sub(r"^.*(?:full changelog|github\.com/[^\s]+/compare/).*$", "",
                          body, flags=re.I | re.M).strip()
            if not title or body == title or not re.search(r"\w", body):
                continue
            try:
                timestamp = _release_time(url, cfg, fetch)
            except (RequestException, ValueError) as error:
                errors.append((url, error))
                continue
            if not timestamp:
                continue
            if feed.get("version_tags_only") and version not in title:
                title = f"{version} · {title}"
            project = feed["project"]
            if not title.casefold().startswith(project.casefold() + " "):
                title = f"{project} {title}"
        else:
            body = re.sub(r"^(?:Co-authored-by|Signed-off-by|PiperOrigin-RevId|Change-Id):[^\n]*$", "",
                          body, flags=re.I | re.M).strip()
            if body:
                title = body.split("\n", 1)[0]
            if (not FEATURE_COMMIT.search(title) or ROUTINE_COMMIT.search(title)
                    or (keywords and not any(word in title.casefold() for word in keywords))):
                continue
            timestamp = updated
            title = f"{feed['project']}：{title}"
        item = make_item(feed, owner, note, days, url, title, timestamp, body)
        if item:
            out.append(item)
    if errors:
        raise PartialFeedError(out, errors)
    return out
