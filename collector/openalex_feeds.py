"""Collect interdisciplinary social simulation and synthetic respondent papers from OpenAlex."""

import re
import threading
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

from requests import RequestException

from ingest_client import read_env_var

_RATE_LOCK = threading.Lock()
_LAST_REQUEST_AT = 0.0


DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
ARXIV_DOI_RE = re.compile(r"^https?://doi\.org/10\.48550/arxiv\.(.+)$", re.I)
API_KEY_SECRET_RE = re.compile(r"api_key=[^&\s]+")
SELECT_FIELDS = (
    "id,doi,title,publication_date,type,primary_location,"
    "abstract_inverted_index,authorships"
)


def reconstruct_abstract(inverted_index) -> str:
    """Rebuild plain-text abstract from OpenAlex's inverted index map."""
    if not isinstance(inverted_index, dict) or not inverted_index:
        return ""
    pairs = []
    for word, positions in inverted_index.items():
        if not isinstance(word, str) or not isinstance(positions, list):
            continue
        for pos in positions:
            if isinstance(pos, int):
                pairs.append((pos, word))
    if not pairs:
        return ""
    pairs.sort(key=lambda item: item[0])
    return " ".join(word for _, word in pairs).strip()


def normalize_work_url(work: dict) -> str:
    """Resolve canonical article URL, rewriting arXiv DOIs to arxiv.org/abs/ links."""
    doi = str(work.get("doi") or "").strip()
    if doi:
        match = ARXIV_DOI_RE.match(doi)
        if match:
            return f"https://arxiv.org/abs/{match.group(1)}"
        if doi.startswith(("http://", "https://")):
            return doi
    primary = work.get("primary_location") or {}
    landing = str(primary.get("landing_page_url") or "").strip()
    if landing.startswith(("http://", "https://")):
        return landing
    wid = str(work.get("id") or "").strip()
    return wid if wid.startswith(("http://", "https://")) else ""


def parse_openalex_works(feed, cfg, days, owner, note, *, fetch, make_item):
    """Query OpenAlex /works and filter interdisciplinary papers by abstract keywords."""
    api_key = str(feed.get("api_key") or read_env_var("OPENALEX_API_KEY") or "").strip()
    if not api_key:
        raise ValueError("AIHOT/.env 缺少 OPENALEX_API_KEY")

    query = str(feed.get("query") or "").strip()
    if not query:
        raise ValueError("OpenAlex 入口缺少 query")

    today = datetime.now(timezone.utc).date()
    filters = [f"title_and_abstract.search:{query}"]
    if days:
        cutoff = (today - timedelta(days=int(days))).isoformat()
        filters.append(f"from_publication_date:{cutoff}")
    filters.extend([
        f"to_publication_date:{today.isoformat()}",
        "type:article|preprint",
        "has_abstract:true",
    ])

    base_url = str(feed.get("url") or "https://api.openalex.org/works").split("?", 1)[0]
    params = {
        "filter": ",".join(filters),
        "sort": "publication_date:desc",
        "per-page": str(int(feed.get("limit", 50))),
        "select": SELECT_FIELDS,
        "api_key": api_key,
    }
    request_url = f"{base_url}?{urlencode(params)}"
    timeout = int(feed.get("timeout", 25))
    min_interval = float(feed.get("min_interval", 1.1))
    global _LAST_REQUEST_AT
    response = None
    for attempt in range(3):
        try:
            with _RATE_LOCK:
                if min_interval > 0:
                    wait = min_interval - (time.monotonic() - _LAST_REQUEST_AT)
                    if wait > 0:
                        time.sleep(wait)
                try:
                    response = fetch(request_url, cfg, timeout=timeout)
                finally:
                    _LAST_REQUEST_AT = time.monotonic()
            break
        except RequestException as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status == 429 and attempt < 2:
                headers = getattr(exc.response, "headers", None) or {}
                raw_delay = str(headers.get("Retry-After", "")).strip()
                delay = float(raw_delay) if raw_delay.isdigit() else 2.0 * (attempt + 1)
                time.sleep(min(max(delay, 1.0), 10.0))
                continue
            safe_msg = API_KEY_SECRET_RE.sub("api_key=***", str(exc))
            raise RuntimeError(safe_msg) from None

    payload = response.json()
    rows = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise ValueError("OpenAlex 接口未返回 results 列表")

    clean_feed = {k: v for k, v in feed.items() if k != "api_key"}
    clean_feed["url"] = base_url

    keywords = [term.casefold() for term in feed.get("keywords_any", ())]
    require_any = [term.casefold() for term in feed.get("require_any", ())]
    seen_titles = set()
    results = []

    for work in rows:
        if not isinstance(work, dict):
            continue
        title = " ".join(str(work.get("title") or "").split())
        pub_date = str(work.get("publication_date") or "").strip()
        abstract = reconstruct_abstract(work.get("abstract_inverted_index"))
        if not title or not DATE_RE.fullmatch(pub_date) or len(abstract) < 60:
            continue

        blob = f"{title}\n{abstract}".casefold()
        if keywords and not any(term in blob for term in keywords):
            continue
        if require_any and not any(term in blob for term in require_any):
            continue

        norm_title = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", title.casefold())
        if not norm_title or norm_title in seen_titles:
            continue

        url = normalize_work_url(work)
        if not url:
            continue

        primary = work.get("primary_location") or {}
        venue = str((primary.get("source") or {}).get("display_name") or "").strip()
        authors = [
            str((entry.get("author") or {}).get("display_name") or "").strip()
            for entry in (work.get("authorships") or [])[:5]
            if isinstance(entry, dict)
        ]
        authors = [name for name in authors if name]

        header_lines = []
        if venue:
            header_lines.append(f"Venue: {venue}")
        if authors:
            header_lines.append(f"Authors: {', '.join(authors)}")
        body = "\n".join(header_lines) + "\n\n" + abstract if header_lines else abstract

        item = make_item(
            clean_feed, owner, note, days, url, title, f"{pub_date}T00:00:00+00:00", body
        )
        if not item:
            continue
        seen_titles.add(norm_title)
        item["summary"] = abstract[:2000]
        item.pop("published_at", None)
        item["published_on"] = pub_date
        results.append(item)

    return results
