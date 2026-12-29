"""China Government Procurement Network (ccgp) research-service notices.

Read-only public title search (GET). Each result carries title, summary, buyer,
agency, notice type, region and category. Notices are kept when they look like
consumer / market / opinion research services rather than equipment, construction
or platform purchases. The body uses the public search metadata. Detail links are upgraded to https,
which www.ccgp.gov.cn serves.
"""

import re
from datetime import datetime, timedelta, timezone
from html import unescape
from urllib.parse import quote, urlencode

import requests

from feed_errors import PartialFeedError

_SEARCH = "http://search.ccgp.gov.cn/bxsearch"
_UTC8 = timezone(timedelta(hours=8))
_TERMS = ("市场调研", "市场研究", "消费者调研", "用户调研", "满意度调查", "社情民意", "品牌调研", "舆情监测",
          "消费者洞察", "概念测试", "广告前测", "合成受访者", "人群仿真")
_PAGE_SIZE = 20
_MAX_PAGES = 5

_LIST = re.compile(r'<ul class="vT-srch-result-list-bid">(.*?)</ul>', re.S)
_LI = re.compile(r"<li>(.*?)</li>", re.S)
_A = re.compile(r'<a href="([^"]+)"[^>]*>(.*?)</a>', re.S)
_P = re.compile(r"<p>(.*?)</p>", re.S)
_SPAN = re.compile(r"<span>(.*?)</span>", re.S)
_COUNT = re.compile(r"共找到\s*<span[^>]*>(\d+)</span>")
_DATE = re.compile(r"(\d{4}\.\d{2}\.\d{2} \d{2}:\d{2}:\d{2})")
_TAG = re.compile(r"<[^>]+>")

# Soft research topics are kept regardless of category; other notices must be
# service-category research. Equipment / construction / platform purchases are
# dropped even when their title contains a search term.
_SOFT = re.compile(r"满意度|社情民意|消费者|品牌|舆情|调研服务|研究服务|调查服务|咨询服务|民意")
_SIMULATION_SERVICE = re.compile(r"(?:合成受访者|合成消费者|人群仿真)(?:调研|研究|验证|评估|平台|软件|服务)")
_EXCLUDE = re.compile(
    r"设备|器材|装备|工程|施工|建设|改造|装修|物业|保洁|保安|食堂|食材|药品|器械|车辆|服装|家具"
    r"|软件|系统|平台|信息化|智慧|消防|医疗|病房|楼宇|管网|道路|绿化"
    r"|护理|手术室|医院|病床|诊疗|配置|试剂|耗材|仪器"
)


def _clean(value):
    # Chinese titles wrap the matched keyword in <font>; drop tags without a
    # space so the highlight does not split the title into fragments.
    return " ".join(unescape(_TAG.sub("", value)).split())


def _search_url(term, page, start_date, end_date):
    params = {
        "searchtype": 1, "page_index": page, "bidSort": 0, "dbselect": "bidx",
        "pinMu": 0, "bidType": 0, "kw": term,
        "start_time": start_date, "end_time": end_date, "timeType": 6,
    }
    return _SEARCH + "?" + urlencode(params, quote_via=quote)


def _candidate(li):
    a = _A.search(li)
    if not a:
        return None
    url = a.group(1).strip()
    if url.startswith("http://www.ccgp.gov.cn/"):
        url = "https://" + url[len("http://"):]
    if not url.startswith("https://www.ccgp.gov.cn/"):
        return None
    title = _clean(a.group(2))
    if not title:
        return None

    span = _SPAN.search(li)
    meta = _clean(span.group(1).replace("<br/>", "|").replace("<br>", "|")) if span else ""
    date_m = _DATE.search(meta)
    if not date_m:
        return None
    try:
        published = datetime.strptime(date_m.group(1), "%Y.%m.%d %H:%M:%S").replace(tzinfo=_UTC8)
    except ValueError:
        return None

    parts = [p.strip() for p in meta.split("|")]
    buyer = agency = notice_type = region = category = ""
    rest = []
    for part in parts[1:]:
        if part.startswith("采购人："):
            buyer = part[len("采购人："):].strip()
        elif part.startswith("代理机构："):
            agency = part[len("代理机构："):].strip()
        elif part:
            rest.append(part)
    # remaining fields after buyer/agency: notice type, region, category
    if rest:
        notice_type = rest[0]
    if len(rest) >= 3:
        region, category = rest[1], rest[2]
    elif len(rest) == 2:
        category = rest[1]

    service = category.startswith("服务")
    if _EXCLUDE.search(title) and not (service and _SIMULATION_SERVICE.search(title)):
        return None
    if not (_SOFT.search(title) or service):
        return None

    summary = _clean(_P.search(li).group(1)) if _P.search(li) else ""
    body = (
        f"{title}\n采购人：{buyer or '未知'}\n代理机构：{agency or '未知'}\n"
        f"公告类型：{notice_type or '未知'}\n品目：{category or '未标注'}\n地区：{region or '未知'}\n"
        f"摘要：{summary or '无'}\n原文链接：{url}"
    )
    return url, title, published.isoformat(), body


def parse_ccgp_feed(feed, cfg, days, owner, note, *, fetch, make_item):
    today = datetime.now(_UTC8).date()
    earliest = today - timedelta(days=days) if days else None
    start_date = earliest.strftime("%Y:%m:%d") if earliest else ""
    end_date = today.strftime("%Y:%m:%d")
    terms = feed.get("terms", _TERMS)
    candidates = {}
    errors = []
    session = requests.Session()
    session.headers.update({"User-Agent": cfg.get("meta", {}).get("user_agent", "jingtong-intel/0.1")})

    for term in terms:
        try:
            collected = 0
            total = None
            for page in range(1, _MAX_PAGES + 1):
                response = session.get(_search_url(term, page, start_date, end_date), timeout=(10, 30))
                if response.status_code in (403, 429):
                    raise PermissionError(f"ccgp 暂停访问（HTTP {response.status_code}）")
                response.raise_for_status()
                if response.encoding and str(response.encoding).lower() == "iso-8859-1":
                    response.encoding = response.apparent_encoding
                html = response.text
                if re.search(r"<title[^>]*>[^<]*(?:频繁访问|访问受限|访问验证|验证码|Too Many Requests)", html, re.I):
                    raise PermissionError("ccgp 返回访问频率限制或验证页")
                count_m = _COUNT.search(html)
                if not count_m:
                    raise ValueError("ccgp 搜索响应缺少结果数")
                if total is None:
                    total = int(count_m.group(1))
                listing = _LIST.search(html)
                rows = _LI.findall(listing.group(1)) if listing else []
                if collected < total and not rows:
                    raise ValueError("ccgp 搜索结果列表不完整")
                for li in rows:
                    collected += 1
                    try:
                        candidate = _candidate(li)
                    except ValueError as exc:
                        errors.append((f"{_SEARCH} [{term}]", exc))
                        continue
                    if candidate:
                        candidates.setdefault(candidate[0], candidate[1:])
                if not rows or collected >= total:
                    break
            else:
                if total and total > _MAX_PAGES * _PAGE_SIZE:
                    raise ValueError(f"ccgp 搜索「{term}」有 {total} 条，超过 {_MAX_PAGES * _PAGE_SIZE} 条上限")
        except PermissionError as exc:
            errors.append((f"{_SEARCH} [{term}]", exc))
            break
        except (OSError, ValueError) as exc:
            errors.append((f"{_SEARCH} [{term}]", exc))

    items = []
    for url, (title, timestamp, body) in candidates.items():
        item = make_item(feed, owner, note, days, url, title, timestamp, body)
        if item:
            items.append(item)
    if errors:
        error = PartialFeedError(items, errors)
        error.args = (f"ccgp 搜索有 {len(errors)} 个失败",)
        raise error
    return items
