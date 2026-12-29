"""Collect public SEHK filings for listed competitors via HKEXnews titleSearchServlet."""

import json
from datetime import datetime, timedelta, timezone
from html import unescape
from urllib.parse import urlencode, urljoin

HKT = timezone(timedelta(hours=8))
BASE_URL = "https://www1.hkexnews.hk/search/titleSearchServlet.do"
DOCUMENT_HOST = "https://www1.hkexnews.hk"


def parse_hkex_announcements(feed, cfg, days, owner, note, *, fetch, make_item):
    """Fetch HKEXnews announcements for one stockId and filter by topic keywords."""
    stock_id = str(feed.get("stock_id") or "").strip()
    if not stock_id:
        raise ValueError("港交所公告入口缺少 stock_id")

    stock_code = str(feed.get("stock_code") or "").strip()
    stock_name = str(feed.get("stock_name") or owner).strip()
    lookback = int(days) if days else 365
    today = datetime.now(HKT).date()
    from_date = today - timedelta(days=lookback)

    params = {
        "sortDir": "0",
        "sortByOptions": "DateTime",
        "category": "0",
        "market": "SEHK",
        "stockId": stock_id,
        "documentType": "-1",
        "fromDate": from_date.strftime("%Y%m%d"),
        "toDate": today.strftime("%Y%m%d"),
        "title": "",
        "searchType": "0",
        "t1code": "-2",
        "t2Gcode": "-2",
        "t2code": "-2",
        "rowRange": str(int(feed.get("limit", 50))),
        "lang": "ZH",
    }
    base_url = str(feed.get("url") or BASE_URL).split("?", 1)[0]
    request_url = f"{base_url}?{urlencode(params)}"
    response = fetch(request_url, cfg, timeout=int(feed.get("timeout", 20)))
    payload = response.json()
    if not isinstance(payload, dict) or "result" not in payload:
        raise ValueError("港交所披露易未返回 result 字段")

    raw_result = payload.get("result") or "[]"
    rows = json.loads(raw_result) if isinstance(raw_result, str) else raw_result
    if not isinstance(rows, list):
        raise ValueError("港交所披露易 result 不是公告列表")

    excluded_titles = [term.casefold() for term in feed.get("exclude_title_keywords", ())]
    keywords = [term.casefold() for term in feed.get("keywords_any", ())]
    results = []

    for row in rows:
        if not isinstance(row, dict):
            continue
        title = " ".join(unescape(str(row.get("TITLE") or "")).split())
        category = " ".join(
            unescape(str(row.get("LONG_TEXT") or row.get("SHORT_TEXT") or "")).split()
        )
        raw_dt = str(row.get("DATE_TIME") or "").strip()
        file_link = str(row.get("FILE_LINK") or "").strip()
        if not title or not raw_dt or not file_link:
            continue
        try:
            published = datetime.strptime(raw_dt, "%d/%m/%Y %H:%M").replace(tzinfo=HKT)
        except ValueError:
            continue

        url = file_link if file_link.startswith(("http://", "https://")) else urljoin(DOCUMENT_HOST, file_link)
        if not url.startswith("https://"):
            continue

        lowered_title = title.casefold()
        if excluded_titles and any(term in lowered_title for term in excluded_titles):
            continue

        blob = f"{title}\n{category}".casefold()
        if keywords and not any(term in blob for term in keywords):
            continue

        dt_iso = published.isoformat()
        code_label = f"{stock_code} {stock_name}".strip()
        body = (
            f"港交所披露易公告（{code_label}）\n"
            f"发布时间：{dt_iso}\n"
            f"公告分类：{category or '公告及通告'}\n"
            f"标题：{title}\n"
            f"原文 PDF：{url}"
        )
        item = make_item(feed, owner, note, days, url, f"{stock_name}港交所公告：{title}", dt_iso, body)
        if item:
            results.append(item)

    return results
