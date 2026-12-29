"""Collect iMario's dated product notes and original Chinese blog articles."""

import re
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from urllib.parse import urljoin

from requests.exceptions import RequestException

from commercial_feeds import read_page
from feed_errors import PartialFeedError


LOCAL_TIME = timezone(timedelta(hours=8))
DATE = r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日"
DATED_HEADING = re.compile(DATE + r"\s*[:：]\s*(.+)")
BLOG_LINK = re.compile(r'<a\b[^>]*\bhref="(/zh/blog/[a-z0-9-]+)"[^>]*>(.*?)</a>', re.S)
BLOG_DATE = re.compile(r"(产品|客户案例)\s*·\s*" + DATE)
NAMED_PARTNER = re.compile(r'<h[23]\b[^>]*\bid="关于合作伙伴"', re.I)


class ChangelogPage(HTMLParser):
    def __init__(self):
        super().__init__()
        self.found = False
        self.in_article = False
        self.sections = []
        self.capture = None
        self.parts = []
        self.anchor = ""

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "article" and attrs.get("id") == "nd-page":
            self.found = self.in_article = True
        if self.in_article and not self.capture and tag in {"h2", "p", "li"}:
            self.capture = tag
            self.parts = []
            self.anchor = attrs.get("id", "")

    def handle_data(self, data):
        if self.capture:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if tag == "article":
            self.in_article = False
        if tag != self.capture:
            return
        value = " ".join("".join(self.parts).split())
        if tag == "h2":
            self.sections.append((self.anchor, value, []))
        elif value and self.sections:
            self.sections[-1][2].append(value)
        self.capture = None


def read_changelog(response, first_day):
    page = ChangelogPage()
    page.feed(response.text)
    if not page.found or not page.sections:
        raise ValueError("iMario 文档未返回更新小节")
    for anchor, heading, paragraphs in page.sections:
        match = DATED_HEADING.fullmatch(heading)
        if not match or not re.fullmatch(r"[a-z0-9-]+", anchor) or not paragraphs:
            continue
        day = date(*map(int, match.group(1, 2, 3)))
        title = match[4]
        if day < first_day or title in {"按现行流程重写", "手册扩充"}:
            continue
        yield f"{response.url}#{anchor}", f"iMario：{title}", day.isoformat(), "", "\n\n".join(paragraphs), ""


def read_blog(response, first_day, feed, cfg, fetch, errors):
    cards = {}
    for path, card in BLOG_LINK.findall(response.text):
        match = BLOG_DATE.search(card)
        if match:
            cards[path] = (match[1], date(*map(int, match.group(2, 3, 4))))
    if not cards:
        raise ValueError("iMario 博客未返回带日期的产品或案例卡片")
    for path, (category, listed_day) in cards.items():
        if listed_day < first_day:
            continue
        url = urljoin(response.url, path)
        try:
            article = fetch(url, cfg)
            if article.url != url:
                raise ValueError("iMario 原文链接已转向其他页面")
            if category == "客户案例" and not NAMED_PARTNER.search(article.text):
                continue
            page = read_page(article, feed)
            post = page.article()
            if not all((post[1], post[2], post[4])):
                raise ValueError("iMario 原文缺少标题、发布日期或正文")
            yield (*post, page.cover_url())
        except (RequestException, ValueError) as error:
            errors.append((url, error))


def parse_imario_feed(feed, cfg, days, owner, note, *, fetch, make_item):
    response = fetch(feed["url"], cfg)
    if response.url != feed["url"]:
        raise ValueError("iMario 栏目链接已转向其他页面")
    first_day = datetime.now(LOCAL_TIME).date() - timedelta(days=days) if days else date.min
    errors = []
    if feed["type"] == "imario_changelog":
        posts = read_changelog(response, first_day)
    else:
        posts = read_blog(response, first_day, feed, cfg, fetch, errors)

    results = []
    for url, title, published, summary, body, cover in posts:
        # The publisher supplies a calendar date. The timestamp is only for the local window check.
        day = date.fromisoformat(published)
        if day < first_day:
            continue
        item = make_item(feed, owner, note, days, url, title, f"{day}T00:00:00+08:00", body)
        if item:
            item.pop("published_at")
            item["published_on"] = published
            if summary:
                item["summary"] = summary
            if cover:
                item["cover"] = cover
            results.append(item)
    if errors:
        raise PartialFeedError(results, errors)
    return results
