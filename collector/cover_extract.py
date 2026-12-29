"""从新闻与媒体网页、RSS 条目中提取文章封面图（cover）。"""

from html import unescape
from html.parser import HTMLParser
import json
import re
import time
from urllib.parse import parse_qsl, urljoin, urlsplit

import requests

from social_platform_hold import check_redirect, check_url, held_url

EXCLUDED_HOSTS = {
    "arxiv.org",
    "osf.io",
    "openreview.net",
    "www.jasss.org",
    "link.springer.com",
    "ted.europa.eu",
    "etp.dfmc.com.cn",
    "www.ccgp.gov.cn",
    "jobs.ashbyhq.com",
    "x.com",
    "twitter.com",
    "xiaohongshu.com",
    "www.xiaohongshu.com",
    "bilibili.com",
    "www.bilibili.com",
    "b23.tv",
}

META_SKIP = re.compile(r"(?:favicon|blank|placeholder|1x1|\.svg(?:$|\?))", re.I)
BODY_IMAGE_SKIP = re.compile(
    r"(?:(?<![a-z])(?:logos?|icons?|avatars?|emojis?|favicons?|badges?|banners?|adverts?|sponsors?|twitter|facebook|linkedin|share|spinners?|pixels?|1x1)(?![a-z])|\.svg(?:$|\?)|\.gif(?:$|\?))",
    re.I,
)
EDITORIAL_IMG_HINT = re.compile(
    r"(?:^|[\s_-])(?:news-?img|article-?img|post-?image|wp-post-image|entry-?image|story-?img|hero|featured|cover|lead)(?:$|[\s_-])",
    re.I,
)
CONTENT_CONTAINER_HINT = re.compile(
    r"(?:^|[\s_-])(?:article|story|entry|post|content|news-?body|main-?content)(?:$|[\s_-])",
    re.I,
)
NOISE_CONTAINER_HINT = re.compile(
    r"(?:^|[\s_-])(?:header|nav|footer|aside|sidebar|related|comment|promo|banner|advert|sponsor|menu|widget|regional-?tabs|tab-?content|tab-?pane)(?:$|[\s_-])",
    re.I,
)
VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "input", "link", "param", "source", "track", "wbr"}

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

_IMG_TAG_RE = re.compile(r"<img\b([^>]*)>", re.I)
_ATTR_RE = re.compile(r"""([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+))""")


def _int_or_none(val: str | None) -> int | None:
    if val and val.isdigit():
        n = int(val)
        return n if n > 0 else None
    return None


def _first_srcset_url(srcset: str) -> str:
    text = unescape(srcset or "").strip()
    if not text:
        return ""
    for part in re.split(r",\s+", text):
        tokens = part.strip().split()
        if tokens:
            return tokens[0]
    return ""


def _pick_img_src(attr_map: dict[str, str]) -> str:
    candidates = [
        attr_map.get("src") or "",
        attr_map.get("data-src") or "",
        attr_map.get("data-lazy-src") or "",
        _first_srcset_url(attr_map.get("srcset") or ""),
        _first_srcset_url(attr_map.get("data-srcset") or ""),
    ]
    for raw in candidates:
        cleaned = raw.strip()
        if cleaned and not cleaned.startswith("data:") and not BODY_IMAGE_SKIP.search(cleaned):
            return cleaned
    return ""


def _resolve_image(base: str, raw: str, pattern: re.Pattern[str]) -> str | None:
    if not raw:
        return None
    cleaned = unescape(raw.strip())
    if not cleaned or cleaned.startswith("data:") or pattern.search(cleaned):
        return None
    resolved = urljoin(base, cleaned)
    parts = urlsplit(resolved)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    return resolved


class CoverPageParser(HTMLParser):
    def __init__(self, base_url: str):
        super().__init__()
        self.base_url = base_url
        self.meta: dict[str, str] = {}
        self.ld_images: list[str] = []
        self.body_images: list[dict] = []
        self.editorial_images: list[dict] = []
        # (tag, in_semantic_body, in_content_container, in_noise, ld_parts)
        self.stack: list[tuple[str, bool, bool, bool, list[str] | None]] = []

    def handle_starttag(self, tag, attrs):
        attr_map = {k.lower(): (v or "") for k, v in attrs if k}
        if tag == "meta":
            key = (attr_map.get("property") or attr_map.get("name") or "").strip().lower()
            content = attr_map.get("content", "").strip()
            if key and content and key not in self.meta:
                self.meta[key] = content
            return

        if tag == "img":
            _, in_semantic_body, in_content_container, in_noise, _ = (
                self.stack[-1] if self.stack else ("", False, False, False, None)
            )
            w_raw = attr_map.get("width", "").strip()
            h_raw = attr_map.get("height", "").strip()
            too_small = (w_raw.isdigit() and int(w_raw) <= 48) or (h_raw.isdigit() and int(h_raw) <= 48)
            src = _pick_img_src(attr_map)
            if not src or too_small or BODY_IMAGE_SKIP.search(src):
                return
            img_ident = f"{attr_map.get('class', '')} {attr_map.get('id', '')}".strip()
            candidate = {
                "src": src,
                "width": _int_or_none(w_raw),
                "height": _int_or_none(h_raw),
                "alt": attr_map.get("alt", "").strip()[:400] or None,
            }
            if in_semantic_body:
                self.body_images.append(candidate)
            elif not in_noise and (EDITORIAL_IMG_HINT.search(img_ident) or in_content_container):
                self.editorial_images.append(candidate)
            return

        if tag in VOID_TAGS:
            return

        _, parent_semantic, parent_content, parent_noise, _ = (
            self.stack[-1] if self.stack else ("", False, False, False, None)
        )
        ident = f"{attr_map.get('class', '')} {attr_map.get('id', '')}".strip()
        in_noise = (
            parent_noise
            or tag in {"header", "nav", "footer", "aside"}
            or bool(NOISE_CONTAINER_HINT.search(ident))
        )
        in_semantic_body = (not in_noise) and (parent_semantic or tag in {"article", "main"})
        in_content_container = (not in_noise) and (
            parent_content
            or attr_map.get("role", "").strip().lower() == "main"
            or bool(CONTENT_CONTAINER_HINT.search(ident))
        )
        capture = [] if tag == "script" and attr_map.get("type", "").strip().lower() == "application/ld+json" else None
        self.stack.append((tag, in_semantic_body, in_content_container, in_noise, capture))

    def handle_data(self, data):
        for _, _, _, _, parts in reversed(self.stack):
            if parts is not None:
                parts.append(data)
                break

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            cur, _, _, _, parts = self.stack[i]
            if cur != tag:
                continue
            del self.stack[i:]
            if parts is not None and tag == "script":
                try:
                    obj = json.loads("".join(parts))
                except ValueError:
                    return
                self._collect_ld_images(obj)
            break

    def _collect_ld_images(self, node):
        if isinstance(node, list):
            for item in node:
                self._collect_ld_images(item)
        elif isinstance(node, dict):
            img = node.get("image")
            if isinstance(img, str):
                self.ld_images.append(img)
            elif isinstance(img, dict):
                u = img.get("url") or img.get("contentUrl")
                if isinstance(u, str):
                    self.ld_images.append(u)
            elif isinstance(img, list):
                for entry in img:
                    if isinstance(entry, str):
                        self.ld_images.append(entry)
                    elif isinstance(entry, dict) and isinstance(entry.get("url") or entry.get("contentUrl"), str):
                        self.ld_images.append(entry.get("url") or entry.get("contentUrl"))
            if "@graph" in node:
                self._collect_ld_images(node["@graph"])


def extract_cover_from_html(html: str, base_url: str) -> tuple[dict | None, str]:
    parser = CoverPageParser(base_url)
    parser.feed(html)
    parser.close()

    for key in ("og:image", "twitter:image"):
        resolved = _resolve_image(base_url, parser.meta.get(key, ""), META_SKIP)
        if resolved:
            return {
                "url": resolved,
                "width": _int_or_none(parser.meta.get("og:image:width")) if key == "og:image" else None,
                "height": _int_or_none(parser.meta.get("og:image:height")) if key == "og:image" else None,
                "alt": (parser.meta.get("og:image:alt") or "").strip()[:400] or None if key == "og:image" else None,
            }, key

    for raw in parser.ld_images:
        resolved = _resolve_image(base_url, raw, BODY_IMAGE_SKIP)
        if resolved:
            return {"url": resolved, "width": None, "height": None, "alt": None}, "json-ld"

    for via, candidates in (("body-img", parser.body_images), ("editorial-img", parser.editorial_images)):
        for entry in candidates:
            resolved = _resolve_image(base_url, entry["src"], BODY_IMAGE_SKIP)
            if resolved:
                return {
                    "url": resolved,
                    "width": entry.get("width"),
                    "height": entry.get("height"),
                    "alt": entry.get("alt"),
                }, via

    return None, "no-image"


def youtube_cover(url: str) -> dict | None:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    vid = None
    if host in {"www.youtube.com", "youtube.com", "m.youtube.com"}:
        if parts.path.rstrip("/") == "/watch":
            vid = dict(parse_qsl(parts.query)).get("v")
        else:
            m = re.match(r"^/(?:shorts|embed|v)/([^/?#]+)", parts.path)
            if m:
                vid = m.group(1)
    elif host == "youtu.be":
        vid = parts.path.strip("/").split("/")[0] or None
    if vid and re.fullmatch(r"[A-Za-z0-9_-]{6,20}", vid):
        return {"url": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg", "width": 480, "height": 360, "alt": None}
    return None


def extract_rss_cover(row, base_url: str, raw_html: str = "") -> str:
    for node in row.iter():
        name = node.tag.rsplit("}", 1)[-1]
        if name == "thumbnail":
            cover = _resolve_image(base_url, node.get("url") or "", BODY_IMAGE_SKIP)
            if cover:
                return cover
        elif name == "enclosure" and (node.get("type") or "").startswith("image/"):
            cover = _resolve_image(base_url, node.get("url") or "", BODY_IMAGE_SKIP)
            if cover:
                return cover
        elif name == "content" and ((node.get("type") or "").startswith("image/") or node.get("medium") == "image"):
            cover = _resolve_image(base_url, node.get("url") or "", BODY_IMAGE_SKIP)
            if cover:
                return cover

    for match in _IMG_TAG_RE.finditer(raw_html or ""):
        attr_map = {}
        for m in _ATTR_RE.finditer(match.group(1)):
            key = m.group(1).lower()
            val = m.group(2) if m.group(2) is not None else (m.group(3) if m.group(3) is not None else (m.group(4) or ""))
            attr_map[key] = unescape(val)
        w_raw = attr_map.get("width", "").strip()
        h_raw = attr_map.get("height", "").strip()
        if (w_raw.isdigit() and int(w_raw) <= 48) or (h_raw.isdigit() and int(h_raw) <= 48):
            continue
        raw = _pick_img_src(attr_map)
        cover = _resolve_image(base_url, raw, BODY_IMAGE_SKIP)
        if cover:
            return cover

    yt = youtube_cover(base_url)
    return yt["url"] if yt else ""


def is_excluded(url: str) -> bool:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if host in EXCLUDED_HOSTS or held_url(url):
        return True
    if host.endswith(".github.io") and parts.fragment:
        return True
    return False


def fetch_page_cover(url: str, session: requests.Session) -> tuple[dict | None, str]:
    yt = youtube_cover(url)
    if yt:
        return yt, "youtube"
    try:
        resp = None
        for attempt in range(3):
            check_url(url)
            resp = session.get(url, headers=HEADERS, timeout=15, hooks={"response": check_redirect})
            if resp.status_code not in (429, 500, 502, 503, 504) or attempt == 2:
                break
            time.sleep(1.5 * (attempt + 1))
        assert resp is not None
        if resp.status_code != 200 or "html" not in (resp.headers.get("content-type") or "").lower():
            return None, f"http-{resp.status_code}"
        return extract_cover_from_html(resp.text, resp.url)
    except Exception as exc:
        return None, f"err:{type(exc).__name__}"
