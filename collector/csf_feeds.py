"""中国仿真学会官网「通知通告」：列表页取日期与链接，详情页取标题、发布时间和正文。

站点只提供 http（https 证书异常），commercial_feed 的 https 链接限制不适用，故单独解析。
列表页最多 10 条，日期由 .news-date 的「日」与「年-月」拼出；只对窗口内条目请求详情页。
"""
import re
from datetime import datetime, timedelta, timezone
from html import unescape
from urllib.parse import urljoin, urlsplit

from feed_errors import PartialFeedError

UTC8 = timezone(timedelta(hours=8))
HOST = "www.csf-sim.org.cn"
ITEM = re.compile(r'<div class="news-item"\s*>(.*?)(?=<div class="news-item"|$)', re.S)
DATE = re.compile(r'<div class="day">\s*(\d{1,2})\s*</div>\s*<div class="month">\s*(\d{4})-(\d{1,2})\s*</div>', re.S)
ANCHOR = re.compile(r'<a href="(?P<href>[^"]+)"[^>]*>(?P<title>.*?)</a>', re.S)
TITLE = re.compile(r'<h1 class="news-detail-title">(?P<title>.*?)</h1>', re.S)
TIME = re.compile(r'layui-icon-time"></i>\s*<span>\s*(\d{4}-\d{2}-\d{2})(?: \d{2}:\d{2}:\d{2})?\s*</span>', re.S)
CONTENT = re.compile(r'<div class="news-detail-content"[^>]*>(?P<body>.*?)<div class="news-detail-footer"', re.S)


def text(html):
    """去掉 Word 粘贴带来的 meta/link/条件注释与标签，保留段落换行。"""
    html = re.sub(r"<!--.*?-->", " ", html, flags=re.S)
    html = re.sub(r"<(?:script|style)\b[^>]*>.*?</(?:script|style)>", " ", html, flags=re.S | re.I)
    html = re.sub(r"<(?:meta|link)\b[^>]*>", " ", html, flags=re.I)
    html = re.sub(r"<(?:br|/?p|/?div|/?li|/?h\d|/?tr|/?table)\b[^>]*>", "\n", html, flags=re.I)
    plain = unescape(re.sub(r"<[^>]+>", " ", html))
    return "\n".join(" ".join(line.split()) for line in plain.split("\n") if line.strip()).strip()


def parse_csf_notices(feed, cfg, days, owner, note, *, fetch, make_item):
    url = feed["url"]
    html = fetch(url, cfg).text
    start = html.find('id="news-list-content"')
    segment = html[start:] if start >= 0 else html
    cutoff = datetime.now(UTC8) - timedelta(days=days) if days else None
    keywords = [k.casefold() for k in feed.get("keywords_any") or []]
    results, errors = [], []
    for block in ITEM.findall(segment):
        listed, anchor = DATE.search(block), ANCHOR.search(block)
        if not listed or not anchor:
            continue
        try:
            listed_date = datetime(int(listed[2]), int(listed[3]), int(listed[1]), tzinfo=UTC8)
        except ValueError:
            continue
        if cutoff and listed_date < cutoff:
            continue
        link = urljoin(url, anchor["href"].strip())
        if urlsplit(link).hostname != HOST or not link.startswith("http://"):
            continue
        try:
            detail = fetch(link, cfg).text
            title_match, body_match, time_match = TITLE.search(detail), CONTENT.search(detail), TIME.search(detail)
            title = text(title_match["title"]) if title_match else text(anchor["title"])
            body = text(body_match["body"]) if body_match else ""
            if not title or not body:
                raise ValueError("详情页缺少标题或正文")
        except (OSError, ValueError) as error:
            errors.append((link, error))
            continue
        if keywords and not any(k in f"{title}\n{body}".casefold() for k in keywords):
            continue
        try:
            published = datetime.strptime(time_match[1], "%Y-%m-%d").replace(tzinfo=UTC8) if time_match else listed_date
        except ValueError:
            published = listed_date
        item = make_item(feed, owner, note, days, link, title, published.isoformat(), body)
        if item:
            results.append(item)
    if errors:
        raise PartialFeedError(results, errors)
    return results
