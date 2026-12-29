#!/usr/bin/env python3
"""
境瞳竞品情报系统 · 最小可用采集器 v0.1

用法：
    python3 collect.py                # 采集 + 输出简报（自动去重）
    python3 collect.py --no-dedupe     # 忽略去重状态，全量输出（调试用）
    python3 collect.py --days 14       # 覆盖配置里的 lookback_days

依赖：requests, pyyaml（均已在环境验证）；XML 用标准库，无需 feedparser。
输出：output/brief-YYYY-MM-DD.md  +  data/state.json（已见条目指纹）
"""
import argparse
import hashlib
import json
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from functools import partial
from pathlib import Path
from threading import Lock
from urllib.parse import urlencode, urljoin, urlparse

import requests
import yaml

from social_platform_hold import check_redirect, check_url

from arena_feed import parse_arena_results
from ccgp_feeds import parse_ccgp_feed
from commercial_feeds import parse_commercial_feed, read_article_page, read_page
from csf_feeds import parse_csf_notices
from discovery_sources import (parse_huggingface, parse_jqzx_search, parse_openreview,
                               parse_show_hn, parse_yc_launches, parse_public_search)
from dongfeng_feeds import parse_dongfeng_feed
from extra_feeds import parse_mrweb, parse_osf_preprints
from feed_errors import PartialFeedError
from hkex_feeds import parse_hkex_announcements
from imario_feeds import parse_imario_feed
from journal_feeds import parse_journal_feed
from matraix_sources import parse_research_post
from media_sources import parse_publisher_rss
from openalex_feeds import parse_openalex_works
from research_feeds import parse_github_atom
from scholar_feeds import parse_home_news
from social_outcomes import studies_social_outcome
from swm_feeds import parse_swm_dataset, parse_swm_papers
from ted_feeds import parse_ted_feed

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
OUT = ROOT / "output"
STATE_FILE = DATA / "state.json"
BJ = timezone(timedelta(hours=8))
ARXIV_API_HOST = "export.arxiv.org"
ARXIV_FEED_HOSTS = {ARXIV_API_HOST, "rss.arxiv.org"}
ARXIV_TEMPORARY_STATUSES = {502, 503, 504}
ARXIV_MAX_WAIT = 30
ARXIV_RATE_LIMIT_FALLBACK = 60
ARXIV_REQUEST_LOCK = Lock()
arxiv_next_request = 0.0


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def load_config():
    with open(ROOT / "sources.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


def is_arxiv_feed(feed):
    return urlparse(feed["url"]).hostname in ARXIV_FEED_HOSTS


def arxiv_retry_after(header):
    if not header:
        return None
    value = header.strip()
    if re.fullmatch(r"[0-9]+", value):
        return float(value)
    try:
        date = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if date.tzinfo is None:
        date = date.replace(tzinfo=timezone.utc)
    return max(0, date.timestamp() - time.time())


def fetch_arxiv(url, headers, timeout):
    global arxiv_next_request
    with ARXIV_REQUEST_LOCK:
        for attempt in range(2):
            delay = arxiv_next_request - time.monotonic()
            if delay > ARXIV_MAX_WAIT:
                raise requests.RequestException(f"arXiv 冷却期仍有 {delay:.0f} 秒，跳过本次请求")
            if delay > 0:
                time.sleep(delay)
            retry_after = None
            try:
                response = requests.get(url, headers=headers, timeout=timeout, hooks={"response": check_redirect})
            except requests.Timeout:
                if attempt:
                    raise
            else:
                status = response.status_code
                if status == 429 or status in ARXIV_TEMPORARY_STATUSES:
                    retry_after = arxiv_retry_after(response.headers.get("Retry-After"))
                if status == 429 and retry_after is None:
                    retry_after = ARXIV_RATE_LIMIT_FALLBACK
                if attempt or status not in ARXIV_TEMPORARY_STATUSES or retry_after is not None:
                    return response
                response.close()
            finally:
                arxiv_next_request = time.monotonic() + max(3, retry_after or 0)
            log(f"  arXiv 请求暂时失败，按限速重试一次：{url}")


def fetch(url, cfg, timeout=15):
    check_url(url)
    headers = {"User-Agent": cfg.get("meta", {}).get("user_agent", "jingtong-intel/0.1")}
    # 云端补丁：GitHub API 未认证只有 60 次/小时，多源并发直接 403。
    # Actions 自带的 GITHUB_TOKEN 就能把限额提到 5000 次/小时。
    gh_token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if gh_token and urlparse(url).hostname == "api.github.com":
        headers["Authorization"] = f"Bearer {gh_token}"
    if "aihot.news" in url:
        headers["Accept-Encoding"] = "gzip, deflate"
    if urlparse(url).hostname in ARXIV_FEED_HOSTS:
        response = fetch_arxiv(url, headers, timeout)
    else:
        response = requests.get(url, headers=headers, timeout=timeout, hooks={"response": check_redirect})
    response.raise_for_status()
    return response


def parse_date(s):
    if not s:
        return None
    s = str(s).strip()
    # ISO 8601
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        try:
            return datetime(int(m[1]), int(m[2]), int(m[3]), tzinfo=BJ)
        except ValueError:
            return None
    # RFC 822 (RSS)
    try:
        return parsedate_to_datetime(s)
    except Exception:
        return None


def within(days, date):
    if not days or date is None:
        return True
    if date.tzinfo is None:
        date = date.replace(tzinfo=BJ)
    return datetime.now(BJ) - date <= timedelta(days=days)


def strip_ns(tag):
    return tag.split("}")[-1] if "}" in tag else tag


def get_text(node, *names):
    """Atom/RSS 里按本地标签名取值，兼容命名空间。"""
    for child in node.iter():
        if strip_ns(child.tag) in names and child.text:
            return child.text.strip()
    return ""


def parse_sitemap(feed, cfg, days, owner, note):
    r = fetch(feed["url"], cfg)
    root = ET.fromstring(r.content)
    include = feed.get("include", [])
    exclude = feed.get("exclude", [])
    out = []
    for loc in root.iter():
        if strip_ns(loc.tag) != "loc" or not loc.text:
            continue
        url = loc.text.strip()
        if include and not any(k in url for k in include):
            continue
        if any(k in url for k in exclude):
            continue
        # lastmod 是兄弟节点，粗粒度从父节点找
        date = None
        parent = None
        for p in root.iter():
            if any(strip_ns(c.tag) == "loc" and (c.text or "").strip() == url for c in p):
                parent = p
                break
        if parent is not None:
            for c in parent:
                if strip_ns(c.tag) == "lastmod":
                    date = parse_date(c.text)
                    break
        if not within(days, date):
            continue
        out.append(mk_item(url, urlparse(url).path.strip("/") or url, date, owner, note, feed["url"]))
    return out


def parse_matraix_research(feed, cfg, days, owner, note):
    # The sitemap discovers links only. A research article supplies its own publication day.
    listing = parse_sitemap(feed, cfg, 0, owner, note)
    urls = dict.fromkeys(item["url"] for item in listing if re.fullmatch(
        r"https://matraix\.ai/research/[\w-]+\.html", item["url"]
    ))
    today = datetime.now(BJ).date()
    cutoff = today - timedelta(days=days)

    def read_article(url):
        response = fetch(url, cfg)
        if response.url != url:
            return None
        post = parse_research_post(response.text)
        if not post or post.published_on > today or (days and post.published_on < cutoff):
            return None
        day = post.published_on.isoformat()
        item = mk_item(url, post.title, parse_date(day), owner, note, feed["url"], post.summary)
        item["published_on"] = day
        item["body_text"] = post.body[:20000]
        if post.author:
            item["author"] = post.author
        if post.cover:
            resolved = urljoin(url, post.cover)
            if resolved.startswith(("http://", "https://")):
                item["cover"] = resolved
        return item

    with ThreadPoolExecutor(max_workers=3) as pool:
        return [item for item in pool.map(read_article, urls) if item]


def parse_competitor_details(feed, cfg, days, owner, note, *, urls=None):
    errors = []
    if urls is None:
        urls = []
        try:
            urls.extend(row["url"] for row in parse_sitemap(feed, cfg, 0, owner, note))
        except (requests.RequestException, ValueError, ET.ParseError) as exc:
            errors.append((feed["url"], exc))
        if feed.get("listing_url"):
            try:
                listing = fetch(feed["listing_url"], cfg)
                if listing.url.rstrip("/") != feed["listing_url"].rstrip("/"):
                    raise ValueError("博客目录已转向其他页面")
                page = read_page(listing, {"article_path": r"/blog/[^/]+/?"})
                urls.extend(page.links)
            except (requests.RequestException, ValueError) as exc:
                errors.append((feed["listing_url"], exc))

    today = datetime.now(BJ).date()
    cutoff = today - timedelta(days=days)
    items = []
    allowed_host = urlparse(feed["url"]).netloc
    for url in dict.fromkeys(urls):
        parsed = urlparse(url)
        if (parsed.scheme != "https" or parsed.netloc != allowed_host or parsed.query
                or parsed.fragment or not re.fullmatch(r"/[\w-]+/[\w-]+/?", parsed.path)):
            continue
        section = parsed.path.split("/")[1]
        template = {("humansand.ai", "blog"): "humansand_blog",
                    ("aaru.com", "publications"): "aaru_research",
                    ("aaru.com", "case-studies"): "aaru_case"}.get((allowed_host, section))
        if not template:
            continue
        post, cover = read_article_page(url, {"detail_template": template}, cfg, fetch, errors)
        if post is None:
            continue
        _, title, published, summary, body = post
        if not (title and body) or (not published and template != "aaru_case"):
            errors.append((url, ValueError("官网详情缺少正文、标题或可核实的署名日期")))
            continue
        day = None
        if published:
            try:
                day = datetime.fromisoformat(published.replace("Z", "+00:00")).date()
            except ValueError as exc:
                errors.append((url, exc))
                continue
            if day > today or (days and day < cutoff):
                continue
        item = mk_item(url, title, day, owner, note, feed["url"], summary)
        item["body_text"] = body[:20000]
        if day:
            item["published_on"] = day.isoformat()
        if cover:
            item["cover"] = cover
        items.append(item)
    if errors:
        raise PartialFeedError(items, errors)
    return items


def parse_atom(feed, cfg, days, owner, note):
    r = fetch(feed["url"], cfg)
    root = ET.fromstring(r.content)
    required_authors = {name.casefold() for name in feed.get("required_authors", [])}
    is_arxiv = urlparse(feed["url"]).hostname == ARXIV_API_HOST
    out = []
    for node in root.iter():
        tag = strip_ns(node.tag)
        if tag not in ("entry", "item"):
            continue
        title = get_text(node, "title")
        if is_arxiv or required_authors:
            if "/api/errors#" in get_text(node, "id"):
                raise ValueError(f"arXiv API 返回错误：{get_text(node, 'summary')[:200]}")
            authors = {get_text(child, "name").casefold() for child in node if strip_ns(child.tag) == "author"}
            if not required_authors.issubset(authors):
                continue
            link = next((child.get("href", "") for child in node
                         if strip_ns(child.tag) == "link" and child.get("rel") == "alternate"), "")
            if not re.fullmatch(r"https?://arxiv\.org/abs/[\w./-]+", link):
                continue
            summary = get_text(node, "summary")
            if feed.get("require_social_outcome") and not studies_social_outcome(title, summary):
                continue
            item = mk_activity_item(feed, owner, note, days, link, title, get_text(node, "published"), summary)
            if item:
                out.append(item)
            continue
        title = title or "(无标题)"
        link = ""
        for c in node.iter():
            if strip_ns(c.tag) in ("link", "guid") and c.text and c.text.startswith("http"):
                link = c.text.strip()
                break
            if strip_ns(c.tag) == "link" and c.attrib.get("href", "").startswith("http"):
                link = c.attrib["href"]
                break
        date = parse_date(get_text(node, "published", "updated", "pubDate", "date"))
        if not within(days, date):
            continue
        summary = get_text(node, "summary", "description", "content")[:400]
        out.append(mk_item(link or title, title, date, owner, note, feed["url"], summary))
    return out


def mk_activity_item(feed, owner, note, days, url, title, timestamp, body):
    if not (url and title.strip() and timestamp and body.strip()):
        return None
    try:
        date = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    if date.tzinfo is None or date > datetime.now(timezone.utc) or not within(days, date):
        return None
    body = body.strip()
    item = mk_item(url, title, date, owner, note, feed["url"], body[:2000])
    item["published_at"] = date.isoformat()
    item["body_text"] = body[:8000]
    return item


def parse_github(feed, cfg, days, owner, note):
    activity = feed["activity"]
    if activity not in {"releases", "commits"}:
        raise ValueError(f"未知 GitHub 活动类型：{activity}")
    rows = fetch(feed["url"], cfg).json()
    if not isinstance(rows, list):
        raise ValueError("GitHub API 未返回条目列表")
    out = []
    for row in rows:
        url = row.get("html_url") or ""
        if not url.startswith("https://github.com/"):
            continue
        if activity == "releases":
            if row.get("draft") or row.get("prerelease"):
                continue
            title = row.get("name") or row.get("tag_name") or ""
            date = row.get("published_at")
            body = re.sub(r"^.*(?:full changelog|github\.com/[^\s]+/compare/).*$", "",
                          row.get("body") or "", flags=re.I | re.M).strip()
            if body == title or not re.search(r"\w", body):
                continue
        else:
            commit = row["commit"]
            body = (commit.get("message") or "").strip()
            title = body.split("\n", 1)[0]
            if len(row.get("parents", [])) > 1:
                continue
            if not re.match(
                r"^(?:(?:feat|perf)(?:\([^)]*\))?!?:|add|introduce|implement|support|enable|release|launch)\s+\S"
                r"|^(?:新增|实现|支持|发布|引入|开放).+",
                title, re.I,
            ):
                continue
            if re.search(
                r"^(?:feat|perf)\((?:ci|deps|docs?|tests?)\)"
                r"|^add\s+(?:docs?|documentation|readme|badges?|license|tests?)\b|\[skip ci\]",
                title, re.I,
            ):
                continue
            title = f"{feed['project']}：{title}"
            date = (commit.get("committer") or {}).get("date")
        item = mk_activity_item(feed, owner, note, days, url, title, date, body)
        if item:
            out.append(item)
    return out


def parse_ashby(feed, cfg, days, owner, note):
    board = urlparse(feed["url"]).path.rsplit("/", 1)[-1]
    baseline = set(json.loads((DATA / "ashby-baseline.json").read_text())[board])
    jobs = fetch(feed["url"], cfg).json()["jobs"]
    if not isinstance(jobs, list):
        raise ValueError("Ashby 未返回岗位列表")
    out = []
    for job in jobs:
        if job.get("isListed") is not True:
            continue
        url = job.get("jobUrl") or ""
        match = re.fullmatch(rf"https://jobs\.ashbyhq\.com/{re.escape(board)}/([\da-fA-F-]+)", url)
        if not match or match[1] in baseline:
            continue
        title = (job.get("title") or "").strip()
        if not any(word in title.casefold() for word in feed["title_keywords"]):
            continue
        description = (job.get("descriptionPlain") or "").strip()
        if not description:
            continue
        details = [job.get(key) for key in ("department", "team", "location") if job.get(key)]
        body = "\n".join([title, *details, description])
        item = mk_activity_item(feed, owner, note, days, url, f"{owner} 招聘 · {title}",
                                job.get("publishedAt"), body)
        if item:
            out.append(item)
    return out


def parse_repo_search(feed, cfg, days, owner, note):
    since = (datetime.now(timezone.utc) - timedelta(days=days)).date()
    params = {"q": f"{feed['query']} created:>={since}", "sort": "updated", "per_page": 100}
    data = fetch(feed["url"] + "?" + urlencode(params), cfg).json()
    if data.get("incomplete_results") or data["total_count"] > len(data["items"]):
        raise ValueError("GitHub 搜索结果不完整，请缩小关键词或回看窗口")
    out = []
    for repo in data["items"]:
        if repo["fork"] or repo["archived"] or not repo.get("description"):
            continue
        account = (repo.get("owner") or {}).get("login")
        detail = [repo["description"]]
        if account and repo["full_name"].split("/", 1)[0].casefold() == account.casefold():
            detail.append("Repository owner: " + account)
        else:
            account = None
        if repo.get("language"):
            detail.append("Primary language: " + repo["language"])
        if repo.get("topics"):
            detail.append("Repository topics: " + ", ".join(repo["topics"][:20]))
        item = mk_activity_item(feed, owner, note, days, repo["html_url"], repo["full_name"],
                                repo["created_at"], "\n".join(detail))
        if item:
            if account:
                item["author"] = account
            out.append(item)
    return out


def parse_json(feed, cfg, days, owner, note):
    r = fetch(feed["url"], cfg)
    data = r.json()
    rows = data.get("items", data.get("results", data.get("data", [])))
    if isinstance(rows, dict):
        rows = list(rows.values())
    fields = feed.get("fields", {})
    kws = [k.lower() for k in feed.get("keywords_any", [])]

    def dig(obj, path):
        cur = obj
        for part in path.split("."):
            if not isinstance(cur, dict):
                return ""
            cur = cur.get(part, "")
        return cur

    out = []
    for row in rows:
        title = str(dig(row, fields.get("title", "title")) or "")
        url = str(dig(row, fields.get("url", "url")) or "")
        summary = str(dig(row, fields.get("summary", "summary")) or "")
        source = str(dig(row, fields.get("source", "source")) or "")
        date = parse_date(dig(row, fields.get("date", "publishedAt")))
        if not within(days, date):
            continue
        blob = (title + " " + summary).lower()
        if kws and not any(k in blob for k in kws):
            continue
        out.append(mk_item(url or title, title, date, owner, note, feed["url"],
                           f"[{source}] {summary}"[:400]))
    return out


def parse_page(feed, cfg, days, owner, note):
    """兜底：只记录页面标题，靠指纹变化发现更新（无法判定发布日期）。"""
    r = fetch(feed["url"], cfg)
    title = re.search(r"<title[^>]*>(.*?)</title>", r.text, re.I | re.S)
    t = re.sub(r"\s+", " ", title.group(1)).strip() if title else feed["url"]
    return [mk_item(feed["url"], t, None, owner, note, feed["url"], "页面更新监测（无发布日期）")]


def mk_item(url, title, date, owner, note, feed_url, summary=""):
    title = re.sub(r"\s+", " ", str(title)).strip()
    fp = hashlib.sha1((url + "|" + title).encode("utf-8")).hexdigest()[:12]
    return {
        "id": fp,
        "owner": owner,
        "note": note,
        "title": title,
        "url": url,
        "date": date.strftime("%Y-%m-%d") if date else "",
        "summary": summary,
        "feed": feed_url,
    }


PARSERS = {
    "arena_results": partial(parse_arena_results, fetch=fetch, make_item=mk_activity_item),
    "swm_dataset": partial(parse_swm_dataset, fetch=fetch, make_item=mk_activity_item),
    "swm_papers": partial(parse_swm_papers, fetch=fetch, make_item=mk_activity_item),
    "commercial_feed": partial(parse_commercial_feed, fetch=fetch, make_item=mk_activity_item),
    "csf_notices": partial(parse_csf_notices, fetch=fetch, make_item=mk_activity_item),
    "imario_blog": partial(parse_imario_feed, fetch=fetch, make_item=mk_activity_item),
    "imario_changelog": partial(parse_imario_feed, fetch=fetch, make_item=mk_activity_item),
    "dongfeng_feed": partial(parse_dongfeng_feed, fetch=fetch, make_item=mk_activity_item),
    "journal_feed": partial(parse_journal_feed, fetch=fetch, make_item=mk_item),
    "mrweb": partial(parse_mrweb, fetch=fetch, make_item=mk_activity_item),
    "osf_preprints": partial(parse_osf_preprints, fetch=fetch, make_item=mk_activity_item),
    "openalex_works": partial(parse_openalex_works, fetch=fetch, make_item=mk_activity_item),
    "github_atom": partial(parse_github_atom, fetch=fetch, make_item=mk_activity_item),
    "sitemap": parse_sitemap,
    "competitor_details": parse_competitor_details,
    "matraix_research": parse_matraix_research,
    "atom": parse_atom,
    "json": parse_json,
    "page": parse_page,
    "github": parse_github,
    "ashby": parse_ashby,
    "repo_search": parse_repo_search,
    "google_news": partial(parse_public_search, fetch=fetch, make_item=mk_activity_item),
    "public_web_search": partial(parse_public_search, fetch=fetch, make_item=mk_activity_item),
    "publisher_rss": partial(parse_publisher_rss, fetch=fetch, make_item=mk_activity_item),
    "openreview": partial(parse_openreview, fetch=fetch, make_item=mk_activity_item),
    "huggingface": partial(parse_huggingface, fetch=fetch, make_item=mk_activity_item),
    "show_hn": partial(parse_show_hn, fetch=fetch, make_item=mk_activity_item),
    "home_news": partial(parse_home_news, fetch=fetch, make_item=mk_activity_item),
    "ted_feed": partial(parse_ted_feed, fetch=fetch, make_item=mk_activity_item),
    "ccgp_feed": partial(parse_ccgp_feed, fetch=fetch, make_item=mk_activity_item),
    "hkex_announcements": partial(parse_hkex_announcements, fetch=fetch, make_item=mk_activity_item),
    "yc_launches": partial(parse_yc_launches, fetch=fetch, make_item=mk_activity_item),
    "jqzx_search": partial(parse_jqzx_search, fetch=fetch, make_item=mk_activity_item),
}


def collect(cfg, days, failures=None):
    """采集各入口的候选。简报使用本地状态去重，站点推送另按回看窗口过滤。"""
    jobs = []
    for group in ("competitors", "signals"):
        for ent in cfg.get(group, []):
            for feed in ent.get("feeds", []):
                jobs.append((ent["name"], ent.get("note", ""), feed))
    results = []
    def fetch_feed(feed, owner, note):
        parser = PARSERS[feed["type"]]
        try:
            return parser(feed, cfg, days, owner, note)
        except (requests.ConnectionError, requests.Timeout):
            if not cfg.get("retry_transient"):
                raise
            return parser(feed, cfg, days, owner, note)

    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(fetch_feed, f, owner, note): (owner, f["type"], f["url"])
                for owner, note, f in jobs}
        for fut in as_completed(futs):
            owner, ftype, furl = futs[fut]
            try:
                got = fut.result()
                log(f"  OK  {owner:38s} {ftype:8s} {len(got):2d}")
                results.extend(got)
            except PartialFeedError as e:
                results.extend(e.items)
                log(f"  ERR {owner:38s} {ftype:8s} 保留 {len(e.items)} 条，{e}")
                for url, error in e.errors:
                    log(f"      {url} {type(error).__name__}: {error}")
                if failures is not None:
                    failures.append((owner, furl))
            except Exception as e:
                log(f"  ERR {owner:38s} {ftype:8s} {type(e).__name__}: {e}")
                if urlparse(furl).hostname in ARXIV_FEED_HOSTS:
                    log(f"      arXiv 入口：{furl}")
                if failures is not None:
                    failures.append((owner, furl))
    return results


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-dedupe", action="store_true")
    ap.add_argument("--days", type=int, default=None)
    ap.add_argument("--discovery", action="store_true", help="输出近期仓库、媒体、论文和社区线索供核实")
    args = ap.parse_args()
    cfg = load_config()
    days = args.days if args.days is not None else cfg["meta"].get("lookback_days", 7)
    if args.discovery:
        if days < 1:
            ap.error("线索回看天数至少为 1")
        failures = []
        items = collect({"meta": cfg["meta"], "signals": cfg["discovery"]}, days, failures)
        unique = {item["url"]: item for item in items}
        print(f"近 {days} 天待核实线索 {len(unique)} 条，入口失败 {len(failures)} 个")
        for item in sorted(unique.values(), key=lambda i: i.get("published_at") or "", reverse=True):
            print(f"{item['date']} · {item['owner']} · {item['title']} · {item['summary']}\n  {item['url']}")
        return int(bool(failures))

    log(f"采集开始：lookback={days}d")
    items = collect(cfg, days)

    seen = {} if args.no_dedupe else (json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {})
    fresh = [it for it in items if it["id"] not in seen]
    for it in fresh:
        seen[it["id"]] = {"first_seen": datetime.now(BJ).isoformat(), "title": it["title"], "url": it["url"]}

    DATA.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)
    if not args.no_dedupe:
        STATE_FILE.write_text(json.dumps(seen, ensure_ascii=False, indent=2))

    now = datetime.now(BJ)
    today = now.strftime("%Y-%m-%d")
    groups = {}
    for it in fresh:
        groups.setdefault(it["owner"], []).append(it)

    lines = [
        f"# 境瞳竞品情报简报 · {today}",
        "",
        f"> 生成时间：{now.strftime('%Y-%m-%d %H:%M')} 北京时间 ｜ 回看窗口：{days} 天 ｜ 本次新增 **{len(fresh)}** 条（总抓取 {len(items)} 条，去重后）",
        "",
    ]
    if not fresh:
        lines.append("本次无新增。若已连续多日为空，检查信源是否改版或 `lookback_days` 是否过短。")
    for owner in sorted(groups):
        lines += [f"## {owner}", ""]
        for it in sorted(groups[owner], key=lambda x: x["date"] or "0000", reverse=True):
            date = it["date"] or "日期未知"
            lines.append(f"- **[{it['title']}]({it['url']})** · {date}")
            if it["summary"]:
                s = it["summary"].replace("\n", " ")
                lines.append(f"  - {s[:220]}")
        lines.append("")
    lines += [
        "---",
        "",
        "范围说明：本简报基于公开信源（各公司 sitemap/博客、arXiv、AIHOT），非全网。",
        "AIHOT 数据仅用于境瞳组织内部研究；对外使用须取得 AIHOT 书面授权。",
    ]

    brief = OUT / f"brief-{today}.md"
    if not fresh and brief.exists():
        # 无新增时绝不覆盖当天已有简报，只追加一行巡检记录，防止成果被冲掉
        with open(brief, "a", encoding="utf-8") as f:
            f.write(f"\n<!-- 巡检 {now.strftime('%H:%M')}：无新增，保留原简报 -->\n")
        log("无新增，已保留原简报")
    else:
        brief.write_text("\n".join(lines))
    print(f"完成：新增 {len(fresh)} 条 → {brief.relative_to(ROOT)}")
    log(f"状态库累计 {len(seen)} 条指纹")


if __name__ == "__main__":
    sys.exit(main())
