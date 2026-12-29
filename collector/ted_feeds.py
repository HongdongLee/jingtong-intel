"""EU TED procurement notices through the official search API (POST expert query).

The rolling window is computed at run time. Titles and buyer names are
multilingual objects; English is preferred. The API returns notices in
ascending date order and ignores descending sort requests, so every page
inside the window is read and the push side filters by date.
"""

import re
from datetime import datetime, timedelta, timezone

import requests
from feed_errors import PartialFeedError

_TERMS = ('"market research"', '"focus group"', '"opinion poll"',
          '"synthetic respondents"', '"social simulation"', '"concept testing"',
          '"brand tracking"', '"consumer insights"', '"advertising pretesting"')
_FIELDS = ["notice-title", "publication-date", "buyer-name",
           "publication-number", "classification-cpv", "notice-type", "description-proc",
           "description-lot", "estimated-value-proc", "estimated-value-cur-proc",
           "result-value-notice", "result-value-cur-notice"]
_PAGE_SIZE = 100
_MAX_PAGES = 5
_LANGS = ("eng", "deu", "fra", "spa", "ita")


def _lang(value):
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return " ".join(item for item in value if isinstance(item, str))
    if isinstance(value, dict):
        for lang in _LANGS:
            if value.get(lang):
                return _lang(value[lang])
        for item in value.values():
            if item:
                return _lang(item)
    return ""


def _codes(value):
    if isinstance(value, list):
        return ", ".join(str(v) for v in value)
    if isinstance(value, dict):
        return ", ".join(str(v) for v in value.values())
    return str(value) if value is not None else ""


def parse_ted_feed(feed, cfg, days, owner, note, *, fetch, make_item):
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y%m%d")
    terms = feed.get("terms", _TERMS)
    query = ("(" + " OR ".join(f"notice-title ~ {term}" for term in terms)
             + f") AND publication-date >= {since}")
    headers = {
        "User-Agent": cfg.get("meta", {}).get("user_agent", "jingtong-intel/0.1"),
        "Content-Type": "application/json",
    }
    timeout = cfg.get("meta", {}).get("request_timeout", 15)
    results, seen = [], set()
    total = None
    read = 0
    for page in range(1, _MAX_PAGES + 1):
        response = requests.post(
            feed["url"],
            json={"query": query, "fields": _FIELDS, "page": page,
                  "pageSize": _PAGE_SIZE, "scope": "ALL"},
            headers=headers, timeout=timeout,
        )
        response.raise_for_status()
        payload = response.json()
        notices = payload.get("notices") or []
        if total is None:
            total = int(payload.get("totalNoticeCount") or payload.get("total") or len(notices))
        for notice in notices:
            read += 1
            number = str(notice.get("publication-number") or "")
            if not re.fullmatch(r"\d+-\d{4}", number) or number in seen:
                continue
            seen.add(number)
            title = " ".join(_lang(notice.get("notice-title")).split())
            day = str(notice.get("publication-date") or "")[:10]
            if not title or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
                continue
            buyer = " ".join(_lang(notice.get("buyer-name")).split())
            url = f"https://ted.europa.eu/en/notice/-/detail/{number}"
            body = (f"{title}\n买方：{buyer or '未知'}\n"
                    f"CPV：{_codes(notice.get('classification-cpv')) or '未标注'}\n"
                    f"公告类型：{notice.get('notice-type') or '未知'}\n原文链接：{url}")
            for field, currency, label in [
                ("estimated-value-proc", "estimated-value-cur-proc", "预计采购金额"),
                ("result-value-notice", "result-value-cur-notice", "公告授标总额"),
            ]:
                amount = _codes(notice.get(field))
                unit = _codes(notice.get(currency))
                if amount and unit:
                    body += f"\n{label}：{amount} {unit}"
            descriptions = dict.fromkeys(" ".join(_lang(notice.get(field)).split())
                                         for field in ("description-proc", "description-lot"))
            for description in filter(None, descriptions):
                body += "\n" + description
            item = make_item(feed, owner, note, days, url, title,
                             day + "T00:00:00+00:00", body)
            if item:
                results.append(item)
        if not notices or read >= total:
            break
    if total is not None and read < total:
        raise PartialFeedError(results, [(feed["url"], ValueError(f"TED 返回 {read}/{total} 条，窗口未完整采集"))])
    return results
