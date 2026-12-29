"""Collect market research notices from Dongfeng's public procurement search."""

import re
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import requests
from requests import RequestException

from feed_errors import PartialFeedError


_ORIGIN = "https://etp.dfmc.com.cn"
_SEARCH_URL = _ORIGIN + "/EpointWebBuilder/rest/secactionopen/getSecInfoListYzm"
_SITE_GUID = "7eb5f7f1-9041-43ad-8e13-8fcb82ea831a"
_UTC_PLUS_8 = timezone(timedelta(hours=8))
_CATEGORIES = ("001002", "004002")
_SEARCH_TERMS = ("调研", "洞察", "用户研究", "市场研究", "上市前验证", "产品定义", "概念测试")
_PAGE_SIZE = 10
# The public UI requests a verification code starting on page seven.
_PUBLIC_PAGES = 6

_DETAIL_PATH = re.compile(
    r"/(?:tzgg/001002|jyxx/004002/00400200[134])/\d{8}/[0-9a-f-]{36}\.html"
)
_BUYER = re.compile(r"岚图|东风柳汽|东风柳州汽车|东风汽车集团")
_RELEVANT_TITLE = re.compile(
    r"(?:市场|消费者|用户|客户|人群|车型|品牌|竞品|产品组合|竞争力|新品|上市前|上市后|产品信息)"
    r"[\u4e00-\u9fff]{0,8}(?:调研|洞察|研究)"
    r"|上市前验证|产品定义|概念测试"
)
_OTHER_PURCHASE = re.compile(
    r"(?:平台|系统|应用|软件)(?:开发|建设|维护|运营|升级|续费)|物料制作|包装设备|样件试制"
)
_BODY_BREAKS = {"br", "div", "h3", "h4", "li", "p", "td", "th", "tr"}


class _NoticeBody(HTMLParser):
    def __init__(self, source):
        super().__init__()
        self.depth = 0
        self.parts = []
        self.feed(source)

    def handle_starttag(self, tag, attrs):
        if tag == "div":
            classes = (dict(attrs).get("class") or "").split()
            if self.depth or "article-info" in classes:
                self.depth += 1
        if self.depth and tag in _BODY_BREAKS:
            self.parts.append("\n")

    def handle_data(self, data):
        if self.depth:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if self.depth and tag in _BODY_BREAKS:
            self.parts.append("\n")
            if tag == "div":
                self.depth -= 1

    def text(self):
        lines = (" ".join(line.split()) for line in "".join(self.parts).splitlines())
        return "\n".join(line for line in lines if line)


def _search_page(session, category, keyword, page, start_date, end_date, user_agent):
    response = session.post(
        _SEARCH_URL,
        data={
            "siteGuid": _SITE_GUID,
            "categoryNum": category,
            "content": keyword,
            "pageindex": page,
            "pagesize": _PAGE_SIZE,
            "YZM": "",
            "ImgGuid": "",
            "startdate": start_date,
            "enddate": end_date,
            "clientHost": "etp.dfmc.com.cn",
        },
        headers={
            "Origin": _ORIGIN,
            "Referer": _ORIGIN + "/jyxx/004002/trade_info_newf.html",
            "User-Agent": user_agent,
            "X-Requested-With": "XMLHttpRequest",
        },
        timeout=15,
        allow_redirects=False,
    )
    response.raise_for_status()
    result = response.json()
    data = result.get("custom") if isinstance(result, dict) else None
    if not isinstance(data, dict):
        raise ValueError("东风公开搜索未返回结果对象")
    total, rows = data.get("count"), data.get("infodata")
    if not isinstance(total, int) or total < 0 or not isinstance(rows, list):
        raise ValueError("东风公开搜索缺少结果总数或列表")
    if not rows and total > page * _PAGE_SIZE:
        raise ValueError("东风公开搜索缺少当前页数据")
    return total, rows


def _candidate(row, earliest, today):
    if not isinstance(row, dict):
        raise ValueError("东风公开搜索返回无效记录")
    title = " ".join(str(row.get("title") or "").split())
    buyer = row.get("jianshedanwei") or title
    if not _BUYER.search(str(buyer)) or not _RELEVANT_TITLE.search(title) or _OTHER_PURCHASE.search(title):
        return None

    url = urljoin(_ORIGIN, str(row.get("infourl") or ""))
    link = urlsplit(url)
    if (
        (link.scheme, link.netloc) != ("https", "etp.dfmc.com.cn")
        or link.query or link.fragment or not _DETAIL_PATH.fullmatch(link.path)
    ):
        return None

    published = str(row.get("pubinwebdate") or "")
    published_at = datetime.strptime(published, "%Y-%m-%d %H:%M:%S")
    published_at = published_at.replace(tzinfo=_UTC_PLUS_8)
    if published_at.date() > today or (earliest and published_at.date() < earliest):
        return None
    return url, title, published_at.isoformat()


def parse_dongfeng_feed(feed, cfg, days, owner, note, *, fetch, make_item):
    today = datetime.now(_UTC_PLUS_8).date()
    earliest = today - timedelta(days=days) if days else None
    start_date = earliest.isoformat() if earliest else ""
    end_date = today.isoformat()
    user_agent = cfg.get("meta", {}).get("user_agent", "jingtong-intel/0.1")
    candidates = {}
    errors = []

    with requests.Session() as session:
        for category in _CATEGORIES:
            for keyword in _SEARCH_TERMS:
                try:
                    for page in range(_PUBLIC_PAGES):
                        total, rows = _search_page(
                            session, category, keyword, page, start_date, end_date, user_agent
                        )
                        for row in rows:
                            try:
                                candidate = _candidate(row, earliest, today)
                            except ValueError as exc:
                                errors.append((f"{_SEARCH_URL} [{category} · {keyword}]", exc))
                                continue
                            if candidate:
                                candidates.setdefault(candidate[0], candidate[1:])
                        if (page + 1) * _PAGE_SIZE >= total:
                            break
                    else:
                        raise ValueError(f"东风公开搜索有 {total} 条，超过无需验证的 {_PUBLIC_PAGES * _PAGE_SIZE} 条")
                except (RequestException, ValueError) as exc:
                    errors.append((f"{_SEARCH_URL} [{category} · {keyword}]", exc))

    items = []
    for url, (title, timestamp) in candidates.items():
        try:
            response = fetch(url, cfg)
            if response.url != url:
                raise ValueError("东风公告原文链接已转向其他页面")
            body = _NoticeBody(response.content.decode("utf-8-sig")).text()
            if not body:
                raise ValueError("东风公告原文没有可读正文")
            item = make_item(feed, owner, note, days, url, title, timestamp, body)
            if item:
                items.append(item)
        except (RequestException, ValueError) as exc:
            errors.append((url, exc))

    if errors:
        error = PartialFeedError(items, errors)
        error.args = (f"东风搜索或公告读取有 {len(errors)} 个失败",)
        raise error
    return items
