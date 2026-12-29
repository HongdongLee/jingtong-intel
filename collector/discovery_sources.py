"""Public discovery feeds. Their results are leads for local review."""

import re
from datetime import datetime, timedelta, timezone
from html import unescape
from urllib.parse import quote, urlencode, urlparse

import requests


SOCIAL_SIMULATION = re.compile(
    r"\b(?:social simulat|social world model|population simulat|persona (?:simulat|fidelity)|"
    r"simulat(?:ed|ing) (?:users|human behavio[u]?r)|synthetic population|"
    r"agent social interaction simulat|agent societ)",
    re.I,
)

# YC launches and Product Hunt name products, not papers: widen to the commercial
# phrasing of the same category (synthetic users / audiences, AI research panels).
LAUNCH_TOPIC = re.compile(
    r"social simulat|social world model|population simulat|agent societ|"
    r"synthetic (?:user|customer|respondent|audience|population|panel|participant)|"
    r"simulat(?:ed|ing|e) (?:user|audience|consumer|customer|human|population)|"
    r"persona simulat|virtual (?:user|audience|panel|consumer|respondent)|"
    r"consumer simulat|ai (?:user research|market research|focus group)|digital twin",
    re.I,
)

_UTC8 = timezone(timedelta(hours=8))


def parse_openreview(feed, cfg, days, owner, note, *, fetch, make_item):
    params = {"term": feed["query"], "type": "exact", "content": "title",
              "source": "forum", "limit": 100}
    if feed.get("group"):
        params["group"] = feed["group"]
    results = []
    offset = 0
    while True:
        payload = fetch(feed["url"] + "?" + urlencode(dict(params, offset=offset)), cfg).json()
        rows = payload["notes"]
        if payload["count"] > 500:
            raise ValueError("OpenReview 查询过宽，请缩小标题关键词或限定会议")
        for row in rows:
            forum = row.get("forum", "")
            public_at = row.get("odate")
            if (
                row["id"] != forum or not re.fullmatch(r"[A-Za-z0-9_-]+", forum)
                or row.get("ddate") or "everyone" not in row.get("readers", [])
                or not isinstance(public_at, int) or public_at <= 0
                or not any(i.endswith(("/-/Submission", "/-/Blind_Submission"))
                           for i in row.get("invitations", []))
            ):
                continue
            content = row["content"]
            title = content.get("title", {}).get("value", "")
            abstract = content.get("abstract", {}).get("value", "")
            if not SOCIAL_SIMULATION.search(title + " " + abstract):
                continue
            date = datetime.fromtimestamp(public_at / 1000, timezone.utc)
            link = "https://openreview.net/forum?" + urlencode({"id": forum})
            item = make_item(feed, owner, note, days, link, title, date.isoformat(), abstract)
            if item:
                field = content.get("authors") or {}
                names = field.get("value") or []
                readers = field.get("readers")
                if (isinstance(names, list) and (not readers or "everyone" in readers)
                    and names and all(isinstance(n, str) and n.strip() and not re.search(
                        r"anonymous|double.blind|under review|blind submission", n, re.I) for n in names)):
                    item["author"] = ", ".join(n.strip() for n in names)
                results.append(item)
        offset += len(rows)
        if offset >= payload["count"]:
            return results
        if not rows:
            raise ValueError("OpenReview 查询在未返回全部分页前结束")


def parse_huggingface(feed, cfg, days, owner, note, *, fetch, make_item):
    kind = urlparse(feed["url"]).path.rsplit("/", 1)[-1]
    label, path = {"models": ("模型仓库", ""), "datasets": ("数据集", "datasets/")}[kind]
    params = {"search": feed["query"], "sort": "createdAt", "direction": -1, "limit": 100}
    author = feed.get("author")
    if author:
        params["author"] = author
    api_url = feed["url"] + "?" + urlencode(params)
    try:
        response = fetch(api_url, cfg)
    except (requests.ConnectionError, requests.Timeout):
        if urlparse(api_url).hostname != "huggingface.co":
            raise
        # Official alternate hostname redirects to Hugging Face; metadata always links to the canonical repo.
        response = fetch(api_url.replace("https://huggingface.co/", "https://www.huggingface.co/", 1), cfg)
    rows = response.json()
    if not isinstance(rows, list):
        raise ValueError("Hugging Face 未返回仓库列表")
    results = []
    for row in rows:
        repo = row["id"]
        if row.get("private") or row.get("disabled") or row.get("gated"):
            continue
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo) or (author and repo.split("/", 1)[0] != author):
            continue
        description = " ".join((row.get("description") or "").split())
        title = re.sub(r"[-_]", " ", repo)
        if not author and not SOCIAL_SIMULATION.search(title + " " + description):
            continue
        summary = f"{label} · {repo}"
        if description:
            summary += f"\n{description}"
        link = "https://huggingface.co/" + path + quote(repo)
        item = make_item(feed, owner, note, days, link, repo, row.get("createdAt"), summary)
        if item:
            results.append(item)
    return results


def parse_show_hn(feed, cfg, days, owner, note, *, fetch, make_item):
    since = int((datetime.now(timezone.utc) - timedelta(days=days)).timestamp())
    params = {"query": feed["query"], "tags": "show_hn", "hitsPerPage": 100,
              "numericFilters": f"created_at_i>={since}"}
    results = []
    page = 0
    while True:
        payload = fetch(feed["url"] + "?" + urlencode(dict(params, page=page)), cfg).json()
        for row in payload["hits"]:
            title = row.get("title") or ""
            if not title.casefold().startswith("show hn:") or not row["objectID"].isdigit():
                continue
            if not SOCIAL_SIMULATION.search(title):
                continue
            story = unescape(re.sub(r"<[^>]+>", " ", row.get("story_text") or ""))
            link = "https://news.ycombinator.com/item?" + urlencode({"id": row["objectID"]})
            item = make_item(feed, owner, note, days, link, title, row.get("created_at"), story.strip() or title)
            if item:
                results.append(item)
        page += 1
        if page >= payload["nbPages"]:
            return results


def parse_yc_launches(feed, cfg, days, owner, note, *, fetch, make_item):
    """YC public launches JSON (Algolia-backed), newest first, paged by ?page=N."""
    since = datetime.now(timezone.utc) - timedelta(days=days)
    results, seen = [], set()
    page = 0
    max_pages = 20
    while page < max_pages:
        payload = fetch(feed["url"] + "?" + urlencode({"page": page}), cfg).json()
        hits = payload.get("hits") or []
        if not hits:
            break
        reached_old = False
        for row in hits:
            created = row.get("created_at") or ""
            try:
                date = datetime.fromisoformat(created.replace("Z", "+00:00"))
            except ValueError:
                continue
            if date < since:
                reached_old = True
                continue
            slug = row.get("slug") or ""
            title = " ".join((row.get("title") or "").split())
            tagline = " ".join((row.get("tagline") or "").split())
            if not slug or not title or slug in seen:
                continue
            if not LAUNCH_TOPIC.search(f"{title} {tagline}"):
                continue
            seen.add(slug)
            company = row.get("company") or {}
            name = company.get("name") if isinstance(company, dict) else str(company)
            url = "https://www.ycombinator.com/launches/" + slug
            body = f"{name} · {tagline}" if name and tagline else (tagline or title)
            item = make_item(feed, owner, note, days, url, title, date.isoformat(), body)
            if item:
                results.append(item)
        if reached_old or page + 1 >= int(payload.get("nbPages") or 1):
            return results
        page += 1
    raise ValueError("YC launches 分页超过上限，请缩小回看窗口")


def parse_jqzx_search(feed, cfg, days, owner, note, *, fetch, make_item):
    """机器之心公开搜索接口，按时间排序取文章节点（标题、北京时间、原文链接、摘要）。"""
    params = {"keywords": feed["query"], "sort": "time"}
    payload = fetch(feed["url"] + "?" + urlencode(params), cfg).json()
    nodes = (payload.get("articles") or {}).get("nodes") or []
    results = []
    for row in nodes:
        title = " ".join((row.get("title") or "").split())
        url = row.get("path") or ""
        if not title or not url.startswith("https://www.jiqizhixin.com/"):
            continue
        try:
            date = datetime.strptime(row.get("published_at") or "", "%Y/%m/%d %H:%M").replace(tzinfo=_UTC8)
        except ValueError:
            continue
        content = " ".join((row.get("content") or "").split())
        item = make_item(feed, owner, note, days, url, title, date.isoformat(), content or title)
        if item:
            author = row.get("author")
            if isinstance(author, str) and author.strip():
                item["author"] = author.strip()
            results.append(item)
    return results


# Distinguish topical research/products from generic technology, games and unrelated brand names.
DIGITAL_METHOD = re.compile(r"\b(?:AI|LLMs?|GPT|agents?|computational|artificial intelligence|generative)\b|人工智能|大(?:语言|语[言文])?模型|智能体|生成式|机器学习|数字孪生|模拟|仿真", re.I)
SOCIAL_RESEARCH = re.compile(r"AI (?:for |in )?(?:the )?social sciences?|computational social science|human[- ]AI interaction|"
                             r"social simulat|societ(?:y|al) simulat|multi.agent societ|agent.based social|social world model|"
                             r"simulat(?:ed|ing) (?:users|human behavio[u]?r|consumers|patients)|agent societ|"
                             r"behavio[u]?ral (?:simulation|fidelity)|synthetic (?:respondents?|users?|populations?|personas?|consumers?|surveys?)|"
                             r"AI (?:market|user|consumer) research|opinion dynamics|silicon sampl|population.aligned persona|"
                             r"社会模拟|社会仿真|社会世界模型|计算社会科学|社会科学|硅基样本|生成式社会|智能体社会|人群仿真|"
                             r"合成(?:受访者|用户|人口|调查|消费者)|用户模拟|人类行为预测|社科仿真|社会行为模拟", re.I)
TRACKED = re.compile(r"\b(?:MatrAIx|AgentSociety2?|SocioVerse2?|AgentPersonaBench|PSI.Bench|YuLan.OneSim|"
                     r"Joon Sung Park|Cam(?:eron)? Fink|Eric Zelikman|Social Simulation Arena|AI4SS)\b|"
                     r"(?<![.\w])renlab\.ai(?![.\w])|(?<![\w@])@jingtonglab\b|humans\s*&(?=\s|$|[.,:])|斯坦福小镇|玉兰万象|境瞳(?:科技)?|计算社会模拟", re.I)
AMBIGUOUS = re.compile(r"(?<![A-Za-z])(?:Aaru|Simile|Persimmon|CAMEL-AI|OASIS|RenLab(?!\.))(?![A-Za-z])", re.I)
CONTEXT = re.compile(r"\b(?:AI|agents?|founders?|startup|funding|jobs|simulation|model|customer|consumer|interview|"
                     r"predict|benchmark|research|deployment|invest(?:ment|or)|synthetic|persimmon)\b|公司|预测|模拟|仿真|智能体|用户模型|融资", re.I)
# A buyer may specify a decision or deliverable without using the vendor's name for the category.
BUYER_TASK = re.compile(r"\b(?:consumer concept test(?:ing|s)?|ad(?:vertising)? pre-?test(?:ing|s)?|"
                        r"packaging research|brand tracking|pre[- ]launch consumer research)\b|"
                        r"上市前验证|消费者概念测试|广告创意前测|品牌追踪|消费者包装测试|包装偏好测试")
BUYER_ACTION = re.compile(r"\b(?:tenders?|rfps?|procurement|commissions?|commissioned|contracts?|"
                          r"renewals?|renews?|shortlists?)\b|招标|征集|采购|比稿|授标|中标|续约|增购|流标|终止采购")
SYNTHETIC_RESEARCH = re.compile(r"\b(?:synthetic (?:respondents?|audiences?|consumers?|users?|personas?)|"
                                r"ai focus groups?|ai market research)\b|合成受访者|合成消费者|数字消费者|"
                                r"硅基样本|人群仿真|合成用户")
COMPANY_ACTION = re.compile(r"\b(?:expand(?:s|ed|ing)?(?:\s+[a-z]+){0,5}\s+(?:operations|team|workforce|offices?)|"
                            r"hiring|layoffs?|acqui(?:res?|sition)|"
                            r"tax credits?|leases?|partners? with|restructur(?:es?|ing))\b|扩张|扩招|裁员|入驻|税收抵免")
COMMERCIAL_NAME = re.compile(r"(?<![a-z])(?:aaru|simile ai|listen labs|atypica[. ]ai)(?![a-z])|"
                             r"境瞳科技|觅深科技|深演智能")


def discovery_relevant(text):
    lower = text.casefold()
    return bool(TRACKED.search(text) or (SOCIAL_RESEARCH.search(text) and DIGITAL_METHOD.search(text))
                or (AMBIGUOUS.search(text) and CONTEXT.search(AMBIGUOUS.sub(" ", text)))
                or SYNTHETIC_RESEARCH.search(lower) or (BUYER_TASK.search(lower) and BUYER_ACTION.search(lower))
                or (COMMERCIAL_NAME.search(lower) and COMPANY_ACTION.search(lower)))


def parse_public_search(feed, cfg, days, owner, note, *, fetch, make_item):
    """Discovery timestamps on search snippets are never submitted as original dates."""
    import xml.etree.ElementTree as ET
    from email.utils import parsedate_to_datetime
    is_google = feed["type"] == "google_news"
    query = feed["query"]
    params = {"q": f"{query} when:{days}d", **feed.get("edition", {"hl": "en-US", "gl": "US", "ceid": "US:en"})} if is_google else {
        "q": query + " after:" + (datetime.now(_UTC8) - timedelta(days=days)).date().isoformat(), "format": "rss", "mkt": "zh-CN"}
    rss = ET.fromstring(fetch(feed["url"] + "?" + urlencode(params), cfg).content)
    channel = rss.find("channel")
    if channel is None:
        raise ValueError("检索入口没有返回 RSS 频道")
    out = []
    for node in channel.findall("item"):
        title = unescape(node.findtext("title") or "").strip()
        link = (node.findtext("link") or "").strip()
        source = node.find("source")
        publisher = (source.text or "").strip() if source is not None else ""
        publisher_url = source.get("url", "") if source is not None else ""
        if not title or not link.startswith("https://"):
            continue
        if is_google:
            if publisher and title.endswith(" - " + publisher):
                title = title[:-(len(publisher) + 3)]
            summary = title
        else:
            if (urlparse(link).hostname or "") not in feed["allowed_hosts"]:
                continue
            p = urlparse(link)
            if not any(re.search(pattern, p.path) for pattern in feed["allowed_paths"]):
                continue
            summary = unescape(re.sub(r"<[^>]+>", " ", node.findtext("description") or ""))
        # Google News may ignore site/term constraints; narrow these explicitly on opt-in feeds.
        publisher_domain = (urlparse(publisher_url).hostname or "").removeprefix("www.")
        if feed.get("publisher_domains") and publisher_domain not in feed["publisher_domains"]:
            continue
        if feed.get("title_keywords") and not any(
                term.casefold() in title.casefold() for term in feed["title_keywords"]):
            continue
        partner_lead = (bool(publisher_url) and (urlparse(publisher_url).hostname or "").removeprefix("www.")
                        in feed.get("partner_domains", []))
        if not partner_lead and not discovery_relevant(title + " " + summary):
            continue
        try:
            seen = parsedate_to_datetime(node.findtext("pubDate") or "")
        except (TypeError, ValueError):
            seen = None
        if is_google and seen and datetime.now(_UTC8) - seen > timedelta(days=days):
            continue
        out.append({"url": link, "title": title, "summary": summary, "owner": owner,
                    "feed": feed["url"], "date": seen.strftime("%Y-%m-%d") if seen else "",
                    "published_at": seen.isoformat() if seen else "", "search_result": True,
                    "min_original_date": (datetime.now(_UTC8) - timedelta(days=days)).date().isoformat(),
                    "publisher_url": publisher_url, "publisher": publisher, "partner_lead": partner_lead})
    return out
