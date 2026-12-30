"""把加密台账渲染成可以放到 GitHub Pages 的公开静态站。

界面沿用 AIHOT（`~/Projects/AIHOT/apps/web/app`）那一套：同一份编译好的样式表
（`assets/aihot.css`）、同样的侧栏 / 底部标签栏 / 手机顶栏、同样的时间线卡片、
同样的详情页排版。区别只在数据来源：AIHOT 从 API 和后端数据库读，这里全部
预渲染成静态文件，搜索与筛选在浏览器里读 `data/items.json` 完成。

只从白名单里的源取数，只输出：标题、来源、首发日期、原文链接、短摘要、未评选标记。
企业档案、竞品矩阵、图谱、盯梢名单、评分、正文全文、OCR 一律不出。

所有链接都是相对路径，页面在 `/jingtong-intel-site/` 下能直接打开、刷新、复制到新窗口。
站点不请求任何接口、不加载任何外部资源。
"""
from __future__ import annotations

import html
import json
import math
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from cloud.pipeline import catalog_indexes, load_catalog
from cloud.render import load_state, safe_origin

PAGE_SIZE = 40
SITE_NAME = "境瞳雷达"
SITE_SUB = "RENLAB RADAR"
SITE_TITLE = "境瞳雷达 · 社会模拟赛道公开动态"
SITE_DESC = "境瞳雷达：社会模拟、合成受访者与 AI 人群仿真赛道的公开动态汇总。"
NOTE_UNRATED = "未评选：未经模型评分或摘要改写，摘要取自信源自身描述。"
NOTE_ENRICHED = "中文标题与摘要由混元 MT-7B 翻译，注意力分由 gpt-4o-mini 给出，仅供参考。"

BEIJING = timezone(timedelta(hours=8))
ASSETS = Path(__file__).parent / "assets"

SHORT_SOURCE = {
    "arxiv": "arXiv",
    "journal-jasss": "JASSS",
    "openreview-social-sim": "OpenReview",
    "microsoft-tinytroupe": "TinyTroupe",
    "expectedparrot-edsl": "EDSL",
    "nvidia-user-simulation": "NVIDIA",
    "humansand": "humans&",
    "simile": "Simile",
}
WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
FULL_WEEKDAYS = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]

ICONS = {
    "list": '<path d="M8 6h13M8 12h13M8 18h13"/><circle cx="3.5" cy="6" r="1"/><circle cx="3.5" cy="12" r="1"/><circle cx="3.5" cy="18" r="1"/>',
    "doc": '<rect x="5" y="3.5" width="14" height="17" rx="2"/><path d="M8.5 8h7M8.5 12h7M8.5 16h4"/>',
    "heart": '<path d="M12 20s-7.5-4.6-7.5-10.2A4.3 4.3 0 0112 7.3a4.3 4.3 0 017.5 2.5C19.5 15.4 12 20 12 20z"/>',
    "search": '<circle cx="11" cy="11" r="6.5"/><path d="M20 20l-4.2-4.2"/>',
    "back": '<path d="M15 5l-7 7 7 7"/>',
    "arrow_left": '<path d="M19 12H5M11 18l-6-6 6-6"/>',
    "external": '<path d="M14 4h6v6M20 4l-9 9"/><path d="M19 14v5a1 1 0 01-1 1H5a1 1 0 01-1-1V6a1 1 0 011-1h5"/>',
    "moon": '<path d="M20 14.5A8 8 0 019.5 4a8 8 0 1010.5 10.5z"/>',
    "monitor": '<rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8M12 16v4"/>',
    "sun": '<circle cx="12" cy="12" r="4"/><path d="M12 2.5v2M12 19.5v2M4.6 4.6l1.4 1.4M18 18l1.4 1.4M2.5 12h2M19.5 12h2M4.6 19.4L6 18M18 6l1.4-1.4"/>',
    "chevron_right": '<path d="M9 6l6 6-6 6"/>',
    "chevron_left": '<path d="M15 5l-7 7 7 7"/>',
}

NAV = [
    ("内容", [("feed", "index.html", "全部动态", "list"), ("daily", "daily.html", "日报", "doc")]),
    ("更多", [("about", "about.html", "关于", "heart")]),
]
TABS = [("feed", "index.html", "全部", "list"), ("daily", "daily.html", "日报", "doc"), ("about", "about.html", "关于", "heart")]


def _e(text: Any) -> str:
    return html.escape(str(text or ""), quote=True)


def _svg(name: str, size: int = 18, cls: str = "", sw: str = "1.7") -> str:
    return (
        f'<svg width="{size}" height="{size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        f'stroke-width="{sw}" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" '
        f'class="{cls}">{ICONS[name]}</svg>'
    )


def _parse_dt(*values: Any) -> datetime | None:
    for v in values:
        s = str(v or "").strip()
        if not s:
            continue
        try:
            if len(s) == 10 and s[4] == "-" and s[7] == "-":
                return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt
        except ValueError:
            continue
    return None


def short_source(source: str, name: str) -> str:
    if source in SHORT_SOURCE:
        return SHORT_SOURCE[source]
    head = name.split("（")[0].split("·")[0].strip()
    return (head or source)[:16]


def _collect_items(repo: Path, catalog: dict[str, Any], key: bytes | None = None) -> list[dict]:
    by_key, _ = catalog_indexes(catalog)
    state = load_state(repo, key)
    approved_file = Path(__file__).parent / "public-approved.json"
    approved = set(json.loads(approved_file.read_text(encoding="utf-8")).get("sources") or [])
    out = []
    for fp, row in state.records.items():
        if row.get("source") not in approved:
            continue
        url, ok = safe_origin(row.get("url", "")) if row.get("url") else ("", False)
        if not ok:
            continue
        src = by_key.get(row["source"], {})
        dt = _parse_dt(row.get("published_at"), row.get("published_date"), row.get("first_seen"))
        bj = dt.astimezone(BEIJING) if dt else None
        source_name = src.get("name", row["source"])
        date = bj.strftime("%Y-%m-%d") if bj else ""
        title_raw = (row.get("title") or "").strip()
        summary_raw = (row.get("summary") or "").strip()
        title_zh = (row.get("title_zh") or "").strip()
        summary_zh = (row.get("summary_zh") or "").strip()
        score = row.get("score")
        score = score if isinstance(score, int) and 0 <= score <= 100 else None
        out.append(
            {
                "id": fp,
                "title": title_zh or title_raw,
                "title_orig": title_raw if title_zh else "",
                "source": row["source"],
                "source_name": source_name,
                "source_short": short_source(row["source"], source_name),
                "published_at": bj.isoformat() if bj else "",
                "date": date,
                "date_label": f"{bj.month}月{bj.day}日" if bj else "日期未知",
                "wd": WEEKDAYS[bj.weekday()] if bj else "",
                "wdl": FULL_WEEKDAYS[bj.weekday()] if bj else "",
                "time": bj.strftime("%H:%M") if bj else "",
                "published_label": bj.strftime("%Y-%m-%d %H:%M") if bj else "日期未知",
                "ts": int(bj.timestamp()) if bj else 0,
                "first_seen": row.get("first_seen") or "",
                "url": url,
                "host": (url.split("/")[2] if "://" in url else ""),
                "summary": summary_zh or summary_raw,
                "summary_orig": summary_raw if summary_zh else "",
                "summary_zh": summary_zh,
                "translated": bool(title_zh),
                "score": score,
                "score_reason": (row.get("score_reason") or "").strip() if score is not None else "",
            }
        )
    out.sort(key=lambda i: (i["ts"], i["first_seen"] or ""), reverse=True)
    return out


# --------------------------------------------------------------------------
# 壳层：侧栏、底部标签栏、手机顶栏
# --------------------------------------------------------------------------

BOOT_SCRIPT = (
    "(function(){try{var t=localStorage.getItem('jt-theme');if(t!=='light'&&t!=='dark')"
    "{t=window.matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light'}"
    "document.documentElement.setAttribute('data-theme',t)}catch(e)"
    "{document.documentElement.setAttribute('data-theme','light')}})();"
)


def _theme_switch() -> str:
    btn = (
        "relative z-10 flex items-center justify-center rounded-full transition-colors duration-150 "
        "touch:before:absolute touch:before:inset-x-0 touch:before:top-1/2 touch:before:h-11 "
        "touch:before:-translate-y-1/2 touch:before:content-['']"
    )
    return (
        '<div role="radiogroup" aria-label="外观" data-theme-switch '
        'class="relative grid h-[34px] grid-cols-3 rounded-full border border-line bg-bg-sunk p-[3px] min-w-0 flex-1 touch:h-11">'
        '<span aria-hidden="true" data-theme-thumb '
        'class="absolute inset-y-[3px] left-[3px] w-[calc((100%-6px)/3)] rounded-full border border-line bg-surface '
        'shadow-[var(--shadow-card)] transition-transform duration-200 ease-[var(--ease-out-quart)]" style="transform:translateX(100%)"></span>'
        f'<button type="button" role="radio" aria-checked="false" title="深色" data-theme-choice="dark" class="{btn} text-ink-4 hover:text-ink-2">'
        f'{_svg("moon", 14)}<span class="sr-only">深色</span></button>'
        f'<button type="button" role="radio" aria-checked="true" title="跟随系统" data-theme-choice="system" class="{btn} text-ink">'
        f'{_svg("monitor", 14)}<span class="sr-only">跟随系统</span></button>'
        f'<button type="button" role="radio" aria-checked="false" title="浅色" data-theme-choice="light" class="{btn} text-ink-4 hover:text-ink-2">'
        f'{_svg("sun", 14)}<span class="sr-only">浅色</span></button>'
        "</div>"
    )


def _rail(active: str, up: str) -> str:
    entries = [e for _, items in NAV for e in items]
    links = []
    for key, href, label, icon in entries:
        on = key == active
        cls = (
            "relative flex h-14 shrink-0 flex-col items-center justify-center gap-[3px] rounded-control text-[11px] "
            "transition-colors duration-150 short:h-12 "
            + ("bg-accent/10 font-semibold text-ink dark:bg-accent-soft" if on else "font-medium text-ink-3 hover:bg-bg-sunk hover:text-ink")
        )
        cur = 'aria-current="page" ' if on else ""
        links.append(
            f'<a {cur}class="{cls}" href="{up}{href}">'
            f'<span class="{"text-accent" if on else ""}">{_svg(icon, 20)}</span>'
            f'<span class="max-w-full truncate">{_e(label)}</span></a>'
        )
    return (
        '<aside class="scrollbar-thin sticky top-0 hidden h-dvh w-16 shrink-0 flex-col items-center border-r border-line '
        'bg-sidebar px-1.5 pb-[max(14px,env(safe-area-inset-bottom))] pt-5 lg:flex wide:hidden short:overflow-y-auto short:pt-3 ">'
        f'<a class="mb-3 flex size-11 shrink-0 items-center justify-center text-accent short:mb-1" aria-label="{SITE_NAME} 首页" href="{up}index.html">'
        '<svg viewBox="0 0 24 24" class="size-7" aria-hidden="true"><g><circle cx="12" cy="12" r="9" fill="none" stroke="currentColor" '
        'stroke-width="2.6" stroke-linecap="round" stroke-dasharray="42 15"></circle></g><circle cx="12" cy="12" r="2.6" fill="currentColor"></circle></svg></a>'
        f'<nav class="flex w-full flex-col gap-1" aria-label="主导航">{"".join(links)}</nav>'
        "</aside>"
    )


def _sidebar(active: str, up: str) -> str:
    sections = []
    for title, items in NAV:
        links = []
        for key, href, label, icon in items:
            on = key == active
            cls = (
                "flex h-10 items-center gap-2.5 rounded-control px-2.5 text-[14px] transition-colors duration-150 touch:h-11 "
                + ("bg-accent/10 font-semibold text-ink dark:bg-accent-soft" if on else "font-medium text-ink-3 hover:bg-bg-sunk hover:text-ink")
            )
            cur = 'aria-current="page" ' if on else ""
            links.append(
                f'<a {cur}class="{cls}" href="{up}{href}">'
                f'<span class="flex w-[22px] shrink-0 justify-center {"text-accent" if on else ""}">{_svg(icon, 17)}</span>'
                f'<span class="min-w-0 truncate">{_e(label)}</span></a>'
            )
        sections.append(
            f'<div><div class="px-2.5 pb-1 pt-3.5 text-[11px] text-ink-4">{_e(title)}</div>'
            f'<div class="flex flex-col gap-1">{"".join(links)}</div></div>'
        )
    return (
        '<aside class="scrollbar-thin sticky top-0 hidden h-dvh w-[180px] shrink-0 flex-col border-r border-line bg-sidebar '
        'px-3 pb-[max(14px,env(safe-area-inset-bottom))] pt-6 wide:flex short:overflow-y-auto ">'
        f'<a class="mb-4 flex h-[50px] shrink-0 items-center px-1 text-ink" aria-label="{SITE_NAME} 首页" href="{up}index.html">'
        f'<span class="inline-flex items-center gap-[9px] " aria-label="{SITE_NAME}" role="img">'
        f'<img src="{up}assets/icon-192.png" alt="" width="26" height="26" aria-hidden="true" class="shrink-0 dark:ring-1 dark:ring-white/15" '
        'style="width:26px;height:26px;border-radius:7px"/>'
        f'<span aria-hidden="true" class="flex flex-col"><span class="text-[19px] font-black leading-[1.05] tracking-[-0.02em]">{SITE_NAME}</span>'
        f'<span class="mt-[2px] text-[9.5px] font-semibold tracking-[0.08em] text-ink-4">{SITE_SUB}</span></span></span></a>'
        f'<nav class="scrollbar-thin -mx-1 flex-1 overflow-y-auto px-1 short:flex-none short:overflow-visible " aria-label="主导航">{"".join(sections)}</nav>'
        '<div class="mt-2 space-y-2.5 px-1 pt-1">'
        f'<div class="mx-1 flex items-center gap-2">{_theme_switch()}</div>'
        '<div class="-mx-1 flex flex-col items-center gap-1.5">'
        '<span class="whitespace-nowrap text-[9.5px] leading-[1.3] text-ink-4">由 AIHOT 开源框架驱动</span>'
        "</div></div></aside>"
    )


def _tabbar(active: str, up: str) -> str:
    links = []
    for key, href, label, icon in TABS:
        on = key == active
        cls = (
            "relative flex flex-col items-center justify-center gap-[2px] text-[10.5px] transition-colors "
            + ("font-semibold text-accent" if on else "text-ink-3 active:text-ink")
        )
        cur = 'aria-current="page" ' if on else ""
        links.append(
            f'<a {cur}class="{cls}" href="{up}{href}">{_svg(icon, 23)}<span>{_e(label)}</span></a>'
        )
    return (
        '<nav aria-label="底部导航" class="fixed inset-x-0 bottom-0 z-40 bg-surface/90 pb-[env(safe-area-inset-bottom)] '
        'pl-[env(safe-area-inset-left)] pr-[env(safe-area-inset-right)] shadow-[0_-1px_0_var(--line)] backdrop-blur-xl '
        'backdrop-saturate-150 lg:hidden">'
        f'<div class="mx-auto grid h-[50px] max-w-[640px]" style="grid-template-columns:repeat({len(TABS)}, minmax(0, 1fr))">'
        f'{"".join(links)}</div></nav>'
    )


def _phone_brand_bar(up: str, right: str = "") -> str:
    return (
        '<header data-phone-bar="" class="bleed sticky top-0 z-40 bg-bg/85 backdrop-blur-xl backdrop-saturate-150 '
        'transition-shadow duration-200 lg:hidden ">'
        '<div class="-mx-2.5 grid h-[var(--bar-h)] items-center grid-cols-[minmax(0,1fr)_auto_minmax(0,1fr)]">'
        f'<div class="flex min-w-0 items-center"><a aria-label="{SITE_NAME} 首页" class="flex h-11 items-center pl-2.5 pr-2 text-ink" href="{up}index.html">'
        f'<span class="inline-flex items-center gap-1.5 " aria-label="{SITE_NAME}" role="img">'
        f'<img src="{up}assets/icon-192.png" alt="" width="18" height="18" aria-hidden="true" class="shrink-0 dark:ring-1 dark:ring-white/15" '
        'style="width:18px;height:18px;border-radius:5px"/>'
        f'<span aria-hidden="true" class="text-[15px] font-black leading-none tracking-[-0.02em]">{SITE_NAME}</span></span></a></div>'
        '<div class="flex min-w-0 justify-center max-w-[calc(100vw-184px)]"></div>'
        f'<div class="flex min-w-0 items-center justify-end">{right}</div>'
        "</div></header>"
    )


def _head(title: str, up: str, desc: str) -> str:
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">'
        '<meta name="theme-color" media="(prefers-color-scheme: light)" content="#faf9f6">'
        '<meta name="theme-color" media="(prefers-color-scheme: dark)" content="#13191c">'
        f"<title>{_e(title)}</title>"
        f'<meta name="description" content="{_e(desc)}">'
        '<meta name="robots" content="index,follow">'
        f'<link rel="icon" href="{up}assets/favicon.ico" sizes="any">'
        f'<link rel="icon" type="image/png" href="{up}assets/icon-192.png">'
        f'<link rel="apple-touch-icon" href="{up}assets/apple-icon.png">'
        f'<link rel="stylesheet" href="{up}assets/aihot.css">'
        f"<script>{BOOT_SCRIPT}</script>"
        "</head>"
    )


def _shell(active: str, up: str, content: str, *, tabbar: bool = True) -> str:
    return (
        f'<body data-root="{up}">'
        '<div class="flex min-h-dvh lg:pl-[env(safe-area-inset-left)] lg:pr-[env(safe-area-inset-right)]">'
        '<a href="#main" class="sr-only focus:not-sr-only focus:fixed focus:left-3 focus:top-3 focus:z-[70] focus:rounded-control focus:bg-surface focus:px-3 focus:py-2">跳到正文</a>'
        f"{_rail(active, up)}{_sidebar(active, up)}"
        '<main id="main" class="min-w-0 flex-1 pb-[calc(72px+env(safe-area-inset-bottom))] lg:px-5 lg:pb-[72px] lg:pt-6 wide:px-7">'
        '<div class="mx-auto w-full max-w-[640px] pl-[var(--gutter-l)] pr-[var(--gutter-r)] lg:max-w-[var(--page-max-wide)] lg:px-0">'
        f"{content}</div></main>"
        f"{_tabbar(active, up) if tabbar else ''}"
        "</div>"
        f'<script src="{up}assets/site.js"></script>'
        "</body></html>"
    )


# --------------------------------------------------------------------------
# 列表：药丸筛选 + 搜索框 + 按天分组的时间线卡片
# --------------------------------------------------------------------------


def _search_form(action: str, value: str = "", source: str = "", fid: str = "site-search") -> str:
    hidden = f'<input type="hidden" name="source" value="{_e(source)}">' if source else ""
    return (
        f'<form role="search" class="group relative w-full shrink-0 lg:w-60" action="{action}" method="get">'
        f'<label for="{fid}" class="sr-only">搜索标题和摘要</label>'
        f'{_svg("search", 16, "pointer-events-none absolute left-4 top-1/2 -translate-y-1/2 transition-colors text-ink-4 group-focus-within:text-ink-3")}'
        f'<input id="{fid}" placeholder="搜索标题、摘要…" maxlength="200" autocomplete="off" '
        'class="h-[42px] w-full rounded-full bg-well pl-10 pr-10 text-[16px] text-ink outline-none ring-1 ring-inset ring-line-soft '
        'transition-[background-color,box-shadow] placeholder:text-ink-4 hover:ring-line-strong focus:bg-surface focus:shadow-[0_0_0_3px_var(--accent-soft)] '
        f'focus:ring-accent sm:text-[14px]" name="q" value="{_e(value)}"/>{hidden}'
        '<kbd class="mono pointer-events-none absolute right-4 top-1/2 hidden -translate-y-1/2 rounded-mark border border-line-strong '
        'bg-surface px-1.5 text-[10.5px] leading-4 text-ink-4 lg:block">/</kbd></form>'
    )


def _pills(up: str, sources: list[tuple[str, str]], active: str = "", *, q: str = "", mobile: bool = False) -> str:
    """sources: [(key, 短名)]，按条目数从多到少。"""
    entries = [("", "全部")] + sources
    items = []
    for key, label in entries:
        on = key == active
        href = f"{up}index.html"
        params = []
        if key:
            params.append(f"source={quote(key)}")
        if q:
            params.append(f"q={quote(q)}")
        if params:
            href += "?" + "&".join(params)
        cls = (
            "relative inline-flex shrink-0 select-none items-center justify-center whitespace-nowrap rounded-full font-medium "
            "outline-offset-1 transition-colors duration-150 active:scale-[0.98] h-11 px-4 text-[14px] lg:h-9 "
            + ("text-ink" if on else "text-ink-3 hover:text-ink")
        )
        thumb = '<span data-pill-thumb="" class="absolute inset-0 rounded-full bg-surface shadow-[var(--shadow-thumb)] ring-1 ring-line dark:bg-raised"></span>' if on else ""
        cur = 'aria-current="page" ' if on else ""
        items.append(
            f'<a {cur}class="{cls}" href="{href}" data-pill="{_e(key)}">{thumb}'
            f'<span class="relative inline-flex items-center gap-1">{_e(label)}</span></a>'
        )
    wrap_cls = "lg:hidden scrollbar-none overflow-x-auto pb-2 " if mobile else "scrollbar-none max-w-full overflow-x-auto min-w-0 "
    nav_cls = "inline-flex w-max gap-0.5 rounded-full bg-well p-0.5 lg:p-[3px] ring-1 ring-inset ring-line-soft"
    return (
        f'<div class="{wrap_cls}"><nav data-pill-track="" aria-label="按来源筛选" class="{nav_cls}">'
        + "".join(items)
        + "</nav></div>"
    )


def _status_pill(score: int | None) -> str:
    if score is None:
        return (
            '<span class="inline-flex h-[18px] shrink-0 items-center gap-1 rounded-full px-2 text-[11px] font-medium leading-none bg-bg-muted text-ink-3">'
            '<span class="size-[5px] rounded-full bg-current" aria-hidden="true"></span>未评选</span>'
        )
    return (
        '<span class="inline-flex h-[18px] shrink-0 items-center gap-1 rounded-full px-2 text-[11px] font-medium leading-none bg-accent/10 text-accent">'
        f'<span class="size-[5px] rounded-full bg-current" aria-hidden="true"></span>评分 {score}</span>'
    )


def _note(item: dict) -> str:
    return NOTE_ENRICHED if item.get("score") is not None else NOTE_UNRATED


def _card(item: dict, up: str) -> str:
    link = f"{up}item/{item['id']}.html"
    summary = _e(item["summary"])
    orig = (
        f'<p class="mt-1 line-clamp-2 text-[13px] leading-[1.6] text-ink-4 [overflow-wrap:anywhere]">{_e(item["title_orig"])}</p>'
        if item.get("title_orig")
        else ""
    )
    return (
        '<li class="group/slot bleed touch:has-[a:active]:bg-bg-sunk/70 lg:mx-0 lg:px-0 lg:touch:has-[a:active]:bg-transparent ">'
        '<div class="grid grid-cols-[minmax(0,1fr)] border-b border-line-soft py-3.5 group-last/slot:border-b-0 lg:grid-cols-[64px_22px_minmax(0,1fr)] lg:border-b-0 lg:py-0 lg:pb-3 lg:group-last/slot:pb-0">'
        f'<time dateTime="{_e(item["published_at"])}" class="mono hidden text-ink-3 lg:block lg:pt-[17px] lg:text-[12.5px] lg:font-semibold lg:leading-6">{_e(item["time"] or "--:--")}</time>'
        '<span aria-hidden="true" class="relative hidden lg:block">'
        '<span class="absolute -bottom-[41px] left-[10.5px] top-[29px] w-px bg-line-strong group-last/slot:hidden"></span>'
        '<span class="absolute left-[7.5px] top-[25.5px] size-[7px] rounded-full bg-accent shadow-[0_0_0_4px_var(--bg)] transition-transform duration-300 group-hover/slot:scale-[1.15]"></span>'
        "</span>"
        f'<article class="relative min-w-0 lg:card lg:card-hover lg:px-[18px] lg:pb-[14px] lg:pt-[15px]" data-item-id="{_e(item["id"])}" data-source="{_e(item["source"])}">'
        '<header class="grid min-h-[22px] grid-cols-[minmax(0,1fr)_auto] items-center gap-x-2 gap-y-0.5 lg:grid-cols-[minmax(0,1.3fr)_auto_minmax(0,1fr)] text-[12.5px] leading-[18px] text-ink-4 lg:min-h-[18px] lg:gap-2">'
        '<span class="flex min-w-0 items-center gap-1.5">'
        f'<span class="inline-flex min-w-0 max-w-full items-center gap-1.5 text-ink-4"><span class="min-w-0 [overflow-wrap:anywhere]">{_e(item["source_name"])}</span></span>'
        f'<span class="inline-flex shrink-0">{_status_pill(item.get("score"))}</span>'
        "</span>"
        f'<time dateTime="{_e(item["published_at"])}" class="mono col-span-full row-start-2 whitespace-nowrap text-[12px] text-ink-2 lg:col-span-1 lg:col-start-2 lg:row-start-1 lg:justify-self-center">'
        f'<span class="text-[11px] text-ink-4">发布 </span>{_e(item["published_label"])}</time>'
        '<span class="col-start-2 row-start-1 flex shrink-0 items-center justify-end gap-1 pl-1 lg:col-start-3 lg:gap-1.5"></span>'
        "</header>"
        '<div class="mt-1.5 flex items-center gap-3 lg:mt-2"><div class="min-w-0 flex-1">'
        '<h3 class="line-clamp-2 text-[17px] font-[650] leading-[1.5] lg:line-clamp-none lg:leading-[1.55] text-ink">'
        f'<a class="after:absolute after:inset-0 after:content-[\'\']" href="{link}">{_e(item["title"])}</a></h3>'
        + orig
        + (f'<p class="mt-1 whitespace-pre-line line-clamp-2 text-[14.5px] leading-[1.7] text-ink-3 lg:mt-2 lg:line-clamp-3 lg:text-[15px] lg:leading-[1.75]">{summary}</p>' if summary else "")
        + "</div></div>"
        '<footer class="mt-2 grid grid-cols-[minmax(0,1fr)_max-content] items-baseline gap-x-3 border-t border-line-soft pt-2 text-[13px] leading-[1.65] lg:mt-3 lg:gap-x-4 lg:pt-3 lg:leading-[1.75]">'
        f'<p class="min-w-0 text-note [overflow-wrap:anywhere]">{_note(item)}</p>'
        f'<a href="{_e(item["url"])}" target="_blank" rel="noopener noreferrer" class="relative z-10 ml-auto min-w-11 shrink-0 whitespace-nowrap rounded-mark text-right text-accent transition-colors before:absolute before:inset-x-0 before:-inset-y-1.5 hover:text-accent-ink hover:underline focus-visible:underline lg:before:-inset-y-[3px]">原文 <span aria-hidden="true">↗</span></a>'
        "</footer></article></div></li>"
    )


def _day_section(day: dict, up: str) -> str:
    cards = "".join(_card(i, up) for i in day["items"])
    return (
        f'<section aria-label="{day["date"]}" data-day="{day["date"]}">'
        '<div class="bleed sticky top-[var(--bar-h)] z-20 bg-daybar lg:mx-0 lg:bg-bg lg:px-0">'
        '<div class="flex h-9 items-center gap-2 lg:hidden">'
        f'<span class="text-[14px] font-bold text-ink">{_e(day["date_label"])}</span>'
        f'<span class="text-[12.5px] text-ink-4">{_e(day["wd"])}</span>'
        f'<span class="ml-auto flex items-center gap-1 text-[12.5px] text-ink-4"><span><span class="num">{day["count"]}</span> 条</span></span>'
        "</div>"
        '<div class="hidden h-11 items-center gap-3 lg:flex">'
        f'<time dateTime="{day["date"]}" class="whitespace-nowrap text-[18px] font-semibold leading-6 text-ink">{_e(day["date_label"])}</time>'
        f'<span class="text-[13px] text-ink-4">{_e(day["wdl"])}</span>'
        f'<span class="ml-auto text-[12px] text-ink-4"><span class="num">{day["count"]}</span> 条</span>'
        "</div></div>"
        f'<ol class="lg:pt-1">{cards}</ol></section>'
    )


def _group_days(items: list[dict]) -> list[dict]:
    days: dict[str, dict] = {}
    for it in items:
        key = it["date"] or "unknown"
        day = days.setdefault(
            key,
            {"date": key, "date_label": it["date_label"], "wd": it["wd"], "wdl": it["wdl"], "items": []},
        )
        day["items"].append(it)
    out = list(days.values())
    for d in out:
        d["count"] = len(d["items"])
    return out


def _source_pills(items: list[dict]) -> list[tuple[str, str]]:
    counts: dict[str, tuple[int, str]] = {}
    for it in items:
        n, label = counts.get(it["source"], (0, it["source_short"]))
        counts[it["source"]] = (n + 1, label)
    return [(k, v[1]) for k, v in sorted(counts.items(), key=lambda kv: (-kv[1][0], kv[1][1]))]


def _pager(page: int, pages: int, up: str) -> str:
    if pages <= 1:
        return ""

    def href(p: int) -> str:
        return f"{up}index.html" if p == 1 else f"{up}page/{p}.html"

    btn = "inline-flex h-9 min-w-9 items-center justify-center rounded-full px-2.5 text-[13px] transition-colors"
    full = (
        "h-11 border border-line-strong bg-surface px-5 text-[14px] text-ink-2 active:bg-bg-sunk "
        "lg:h-9 lg:px-3 lg:text-[13px] lg:text-ink-3 lg:hover:border-ink-4 lg:hover:text-ink"
    )
    shown = sorted({1, pages, *(x for x in (page - 2, page - 1, page, page + 1, page + 2) if 1 <= x <= pages)})
    bits = []
    if page > 1:
        bits.append(f'<a class="{btn} {full}" href="{href(page - 1)}">上一页</a>')
    bits.append(f'<span class="num px-1 text-[13px] text-ink-4 lg:hidden">{page} / {pages}</span>')
    prev = None
    for p in shown:
        if prev is not None and p - prev > 1:
            bits.append('<span class="hidden items-center gap-1 lg:flex"><span class="px-0.5 text-ink-4">…</span></span>')
        cur_cls = "bg-ink font-semibold text-bg" if p == page else "text-ink-3 hover:bg-bg-sunk hover:text-ink"
        cur = 'aria-current="page" ' if p == page else ""
        bits.append(
            f'<span class="hidden items-center gap-1 lg:flex"><a class="num {btn} {cur_cls}" {cur}href="{href(p)}">{p}</a></span>'
        )
        prev = p
    if page < pages:
        bits.append(f'<a class="{btn} {full} gap-0.5" href="{href(page + 1)}">下一页 {_svg("chevron_right", 14)}</a>')
    return f'<nav aria-label="分页" class="mt-6 flex flex-wrap items-center justify-center gap-3 lg:gap-1">{"".join(bits)}</nav>'


def _feed_page(items: list[dict], page: int, pages: int, up: str, all_items: list[dict] | None = None) -> str:
    total = len(items)
    as_of = max((i["date"] for i in items if i.get("date")), default="unknown")
    sources = _source_pills(all_items if all_items is not None else items)
    pills = _pills(up, sources)
    search_btn = (
        '<button type="button" id="searchToggle" aria-label="搜索" title="搜索" '
        'class="relative grid size-11 shrink-0 place-items-center rounded-full transition-colors active:bg-bg-sunk text-ink-2 ">'
        f'{_svg("search", 21)}</button>'
    )
    days = _group_days(items)
    sections = "".join(_day_section(d, up) for d in days) or (
        '<div class="flex flex-col items-center px-6 py-14 text-center"><div class="text-[15px] font-semibold text-ink-2">还没有公开动态</div>'
        '<p class="mt-1.5 max-w-sm text-[13px] leading-relaxed text-ink-4">白名单里的信源这一轮还没有新条目。</p></div>'
    )
    title = "全部社会模拟动态" + (f" · 第 {page} 页" if page > 1 else "")
    content = (
        f'<div class="pb-6" data-feed-page data-page="{page}" data-pages="{pages}">'
        f"{_phone_brand_bar(up, search_btn)}"
        f'<div id="search-wrap" class="hidden pb-2 lg:hidden">{_search_form(f"{up}index.html", fid="site-search-m")}</div>'
        f'<div class="lg:hidden">{_pills(up, sources, mobile=True)}</div>'
        '<div class="hidden lg:block">'
        f'<h1 class="text-[24px] font-semibold leading-[1.3] text-ink">{_e(title)}</h1>'
        '<div class="mb-5 mt-4 flex items-center justify-between gap-4">'
        f"{pills}{_search_form(f'{up}index.html')}</div></div>"
        '<div class="relative"><div class="transition-opacity duration-200">'
        f'<div class="mb-2 mt-1 flex items-center justify-between text-[12.5px] text-ink-4"><span id="feed-count">共 {total} 条公开动态</span><span id="feed-asof">更新于 {_e(as_of)}</span></div>'
        f'<div id="feed" data-items-src="{up}data/items.json">{sections}</div>'
        f"{_pager(page, pages, up)}"
        "</div></div></div>"
    )
    return _head(SITE_TITLE if page == 1 else f"{SITE_TITLE} · 第 {page} 页", up, SITE_DESC) + _shell("feed", up, content)


# --------------------------------------------------------------------------
# 详情页：AIHOT 文章版式（左栏来源、中间正文、右栏操作），无评分与推荐理由
# --------------------------------------------------------------------------


def _item_page(item: dict, up: str = "../") -> str:
    href = _e(item["url"])
    back_btn = (
        f'<a class="-ml-1.5 inline-flex h-8 shrink-0 items-center gap-1.5 self-start rounded-full px-1.5 text-[13px] text-ink-3 '
        f'transition-colors hover:text-ink touch:h-11" href="{up}index.html">{_svg("arrow_left", 16)} 返回</a>'
    )
    open_btn = (
        f'<a href="{href}" target="_blank" rel="noopener noreferrer" class="inline-flex h-8 items-center justify-center gap-1.5 '
        'rounded-full border border-line-strong bg-surface px-3.5 text-[12.5px] font-medium text-ink-2 transition-colors '
        f'hover:border-ink-4 hover:text-ink flex-1 touch:h-11">打开原文 {_svg("external", 13)}</a>'
    )
    status_pill = _status_pill(item.get("score"))
    orig_title = (
        f'<p class="mt-2 text-[14px] leading-[1.6] text-ink-4 [overflow-wrap:anywhere]">{_e(item["title_orig"])}</p>'
        if item.get("title_orig")
        else ""
    )
    phone_bar = (
        '<header data-phone-bar="" class="bleed sticky top-0 z-40 bg-bg/85 backdrop-blur-xl backdrop-saturate-150 transition-shadow duration-200 lg:hidden ">'
        '<div class="-mx-2.5 grid h-[var(--bar-h)] items-center grid-cols-[minmax(0,1fr)_auto_minmax(0,1fr)]">'
        f'<div class="flex min-w-0 items-center"><a class="flex h-11 min-w-11 items-center pl-1 pr-2 text-[16px] text-accent transition-opacity active:opacity-50" href="{up}index.html">'
        f'{_svg("back", 25, "", "2.1")}<span class="max-w-[7em] truncate">全部动态</span></a></div>'
        '<div class="flex min-w-0 justify-center max-w-[calc(100vw-184px)]" style="max-width:0">'
        f'<span aria-hidden="true" class="truncate text-[15.5px] font-semibold text-ink transition-[opacity,transform] duration-200 translate-y-1 opacity-0">{_e(item["title"])}</span></div>'
        '<div class="flex min-w-0 items-center justify-end"></div></div></header>'
    )
    side_source = (
        '<section class="border-t border-line pt-3.5 "><h2 class="text-[12px] font-semibold text-ink-3">来源</h2><div class="mt-2.5 ">'
        '<span class="inline-flex min-w-0 max-w-full items-center gap-1.5 text-[14px] font-semibold leading-snug text-ink">'
        f'<span class="min-w-0 [overflow-wrap:anywhere]">{_e(item["source_name"])}</span></span>'
        f'<div class="mt-1 text-[12.5px] leading-relaxed text-ink-3">{_e(item["host"])}</div>'
        '<div class="mt-3 text-[12px] text-ink-4">首发时间</div>'
        f'<time dateTime="{_e(item["published_at"])}" class="mono mt-0.5 block text-[12.5px] text-ink-2">{_e(item["published_label"])}</time>'
        "</div></section>"
    )
    summary_html = ""
    if item["summary"]:
        label = "中文摘要 · 混元 MT-7B 翻译" if item.get("summary_zh") else "信源摘要"
        summary_html = (
            f'<section class="mt-7 xl:mt-8"><div class="mb-2 text-[12px] font-semibold text-accent">{label}</div>'
            f'<p class="text-[18px] leading-[1.7] text-ink xl:text-[20px] xl:leading-[1.7]">{_e(item["summary"][:600])}</p></section>'
        )
    if item.get("score") is not None:
        reason = (
            f'<p class="mt-2 text-[15px] leading-[1.75] text-ink-2">{_e(item["score_reason"])}</p>'
            if item.get("score_reason")
            else ""
        )
        status_section = (
            '<section class="mt-6 border-t border-line pt-4"><div class="mb-1 text-[12px] font-semibold text-ink-3">赛道注意力评分</div>'
            f'<div class="flex items-baseline gap-2"><span class="mono text-[30px] font-bold leading-none text-ink">{item["score"]}</span>'
            '<span class="text-[13px] text-ink-4">/ 100 · gpt-4o-mini</span></div>'
            f'{reason}<p class="mt-1.5 text-[12.5px] text-ink-4">分数衡量这条动态对赛道读者的注意力价值，仅供参考，不代表精选。</p></section>'
        )
    else:
        status_section = (
            '<section class="mt-6 border-t border-line pt-4"><div class="mb-1 text-[12px] font-semibold text-ink-3">未评选</div>'
            '<p class="text-[15px] leading-[1.75] text-ink-2">这条动态未经模型评分、归组或摘要改写，标题和摘要都来自信源自己的描述，点开原文看全文。</p></section>'
        )
    article = (
        '<article class="pb-6 pt-3 lg:pt-2 2xl:pt-1">'
        '<div class="mb-3 flex flex-wrap items-center gap-x-1.5 gap-y-1 text-[13px] text-ink-3 2xl:hidden">'
        f'<span class="inline-flex min-w-0 max-w-full items-center gap-1.5 font-semibold text-ink-2"><span class="min-w-0 [overflow-wrap:anywhere]">{_e(item["source_name"])}</span></span>'
        f'<span>·</span><time dateTime="{_e(item["published_at"])}" class="mono">{_e(item["published_label"])}</time>'
        f'<span class="ml-1">{status_pill}</span></div>'
        f'<h1 data-page-title="" class="text-[26px] font-bold leading-[1.38] tracking-[-0.01em] text-ink lg:text-[32px] lg:leading-[1.34] xl:text-[36px] xl:leading-[1.3]">{_e(item["title"])}</h1>'
        f"{orig_title}"
        f"{summary_html}"
        f"{status_section}"
        f'<p class="mt-8 text-[13px] text-ink-4">来源：<a href="{href}" target="_blank" rel="noopener noreferrer" class="text-ink-3 hover:text-accent">{_e(item["source_name"])}</a>'
        f'<span> · {_e(item["host"])}</span></p>'
        '<div class="mt-4 flex flex-wrap gap-1.5">'
        f'<a class="chip" href="{up}index.html?source={quote(item["source"])}">{_e(item["source_short"])}</a>'
        f'<span class="chip">{"评分 " + str(item["score"]) if item.get("score") is not None else "未评选"}</span></div>'
        "</article>"
    )
    aside_right = (
        '<aside class="hidden side:block"><div class="scrollbar-thin sticky top-6 ml-auto flex max-h-[calc(100vh-3rem)] max-w-[260px] flex-col space-y-8 overflow-y-auto ">'
        f'<div class="flex items-center gap-1">{open_btn}</div>'
        f'<section class="border-t border-line pt-3.5 "><h2 class="text-[12px] font-semibold text-ink-3">状态</h2><div class="mt-2.5 ">{status_pill}'
        f'<p class="mt-2 text-[13.5px] leading-[1.8] text-ink-2">{_note(item)}</p></div></section>'
        '<section class="border-t border-line pt-3.5 "><h2 class="text-[12px] font-semibold text-ink-3">原文</h2><div class="mt-2.5 ">'
        f'<a href="{href}" target="_blank" rel="noopener noreferrer" class="text-[13.5px] leading-[1.8] text-accent hover:text-accent-ink hover:underline [overflow-wrap:anywhere]">{_e(item["host"])}</a></div></section>'
        "</div></aside>"
    )
    bottom_bar = (
        '<nav aria-label="阅读工具" class="fixed inset-x-0 bottom-0 z-40 bg-surface/90 pb-[env(safe-area-inset-bottom)] pl-[env(safe-area-inset-left)] pr-[env(safe-area-inset-right)] '
        'shadow-[0_-1px_0_var(--line)] backdrop-blur-xl backdrop-saturate-150 lg:hidden ">'
        '<div class="mx-auto grid h-[50px] max-w-[640px] grid-cols-2">'
        f'<a href="{up}index.html" class="flex flex-col items-center justify-center gap-[2px] text-[10.5px] transition-colors active:opacity-50 text-ink-3">{_svg("list", 22)}全部动态</a>'
        f'<a href="{href}" target="_blank" rel="noopener noreferrer" class="flex flex-col items-center justify-center gap-[2px] text-[10.5px] transition-colors active:opacity-50 text-ink-3">{_svg("external", 22)}原文</a>'
        "</div></nav>"
    )
    content = (
        '<div class="mx-auto max-w-[var(--page-max-reading)] pb-8">'
        f"{phone_bar}"
        '<div class="mx-auto grid max-w-[var(--page-max-reading)] grid-cols-[minmax(0,1fr)] side:grid-cols-[minmax(0,1fr)_240px] side:gap-x-12 2xl:grid-cols-[minmax(200px,1fr)_minmax(0,760px)_minmax(200px,1fr)] 2xl:gap-x-12">'
        f'<aside class="hidden 2xl:block"><div class="scrollbar-thin sticky top-6 flex max-h-[calc(100vh-3rem)] max-w-[260px] flex-col space-y-8 overflow-y-auto ">{back_btn}{side_source}</div></aside>'
        '<div class="min-w-0"><div class="mx-auto max-w-[760px]">'
        '<div class="sticky top-0 z-20 -mx-2 hidden items-center justify-between gap-3 bg-bg/95 px-2 py-1.5 backdrop-blur lg:flex 2xl:hidden">'
        f'{back_btn}<a href="{href}" target="_blank" rel="noopener noreferrer" class="inline-flex h-8 items-center justify-center gap-1.5 rounded-full border border-line-strong bg-surface px-3.5 text-[12.5px] font-medium text-ink-2 transition-colors hover:border-ink-4 hover:text-ink touch:h-11">打开原文 {_svg("external", 13)}</a></div>'
        f"{article}</div></div>{aside_right}</div>{bottom_bar}</div>"
    )
    return _head(f"{item['title']} · {SITE_NAME}", up, SITE_DESC) + _shell("feed", up, content, tabbar=False)


# --------------------------------------------------------------------------
# 日报、关于、404
# --------------------------------------------------------------------------


def _phone_back_bar(up: str, title: str) -> str:
    return (
        '<header data-phone-bar="" class="bleed sticky top-0 z-40 bg-bg/85 backdrop-blur-xl backdrop-saturate-150 transition-shadow duration-200 lg:hidden ">'
        '<div class="-mx-2.5 grid h-[var(--bar-h)] items-center grid-cols-[minmax(0,1fr)_auto_minmax(0,1fr)]">'
        f'<div class="flex min-w-0 items-center"><a class="flex h-11 min-w-11 items-center pl-1 pr-2 text-[16px] text-accent transition-opacity active:opacity-50" href="{up}index.html">'
        f'{_svg("back", 25, "", "2.1")}<span class="max-w-[7em] truncate">全部动态</span></a></div>'
        f'<div class="flex min-w-0 justify-center max-w-[calc(100vw-184px)]"><span class="truncate text-[15.5px] font-semibold text-ink">{_e(title)}</span></div>'
        '<div class="flex min-w-0 items-center justify-end"></div></div></header>'
    )


PRIMARY_BTN = (
    "inline-flex items-center justify-center gap-1.5 rounded-full font-medium "
    "transition-[background-color,border-color,color,transform] duration-150 active:scale-[0.98] "
    "h-11 px-4 text-[13.5px] lg:h-9 bg-accent text-accent-contrast hover:bg-accent-ink"
)


def _daily_page(up: str = "") -> str:
    empty = (
        '<div class="flex flex-col items-center px-6 py-14 text-center">'
        '<div class="text-[15px] font-semibold text-ink-2">日报还没有出</div>'
        '<p class="mt-1.5 max-w-sm text-[13px] leading-relaxed text-ink-4">公开动态已经接入翻译和注意力评分，但精选和日报还没启用，往期为空。</p>'
        f'<div class="mt-4"><a class="{PRIMARY_BTN}" href="{up}index.html">看全部动态 {_svg("chevron_right", 14)}</a></div></div>'
    )
    content = (
        '<div class="pb-6">'
        f'{_phone_back_bar(up, "社会模拟日报")}'
        '<div class="pt-2 lg:pt-0"><h1 class="text-[24px] font-semibold leading-[1.3] text-ink">社会模拟日报</h1>'
        '<p class="mt-2 text-[13.5px] leading-relaxed text-ink-3">按北京时间前一天 08:00 到当天 08:00 收刊。启用前，这里不会有内容。</p></div>'
        f'<div class="card mt-5">{empty}</div>'
        "</div>"
    )
    return _head("社会模拟日报 · " + SITE_NAME, up, SITE_DESC) + _shell("daily", up, content)


def _about_page(up: str = "") -> str:
    body = (
        '<div class="mx-auto max-w-[760px] pb-14 pt-2 lg:pt-0">'
        f'{_phone_back_bar(up, "关于")}'
        '<div class="hidden lg:block"><div class="flex items-center gap-2.5 text-[12px] font-semibold tracking-[0.3em] text-accent">'
        '<span class="h-[2px] w-6 rounded-full bg-accent" aria-hidden="true"></span>关于境瞳雷达</div></div>'
        '<h1 class="mt-5 text-[28px] font-black leading-[1.25] tracking-[-0.02em] text-ink">社会模拟赛道的公开动态</h1>'
        '<p class="mt-4 text-[15.5px] leading-[1.85] text-ink-3">境瞳雷达盯着社会模拟、合成受访者与 AI 人群仿真赛道的公开信源。抓到的每一条都只保留标题、来源、首发时间、原文链接和信源自己的摘要，点标题进详情，点原文看全文。</p>'
        '<div class="prose mt-6 text-[15px] leading-[1.8] text-ink-2">'
        "<h2>内容从哪来</h2>"
        "<p>只收录公开且允许转载摘要的信源。站点每 4 小时由 GitHub Actions 在云端抓取一轮，只把白名单里信源的动态发布到这里；未获批的源、内部资料、竞品档案都不会出现在公开站。</p>"
        "<h2>中文标题、摘要和评分是怎么来的</h2>"
        "<p>白名单信源的英文原文先由混元 MT-7B 翻译模型（SiliconFlow 的 tencent/Hunyuan-MT-7B）译成简体中文标题和摘要，再交给 gpt-4o-mini 按赛道注意力价值打一个 0–100 的分数，并写一句中文理由。翻译和评分都在云端完成，结果只写进加密台账，公开站只展示中文标题、中文摘要、分数和那一句理由。</p>"
        "<p>还没翻译或还没评上分的条目会标“未评选”，标题和摘要照抄信源自己的描述。分数只代表模型对当天注意力价值的判断，不是精选，也不代表立场。</p>"
        "<h2>什么时候更新</h2>"
        "<p>每天 6 轮（北京时间 00:17 / 04:17 / 08:17 / 12:17 / 16:17 / 20:17）。有新条目才重新发布，没有变化时页面保持上一版。</p>"
        "<h2>界面与技术</h2>"
        "<p>界面沿用 AIHOT 开源框架（MIT 许可，数字生命卡兹克）的导航、卡片和移动端样式，数据换成静态文件，在浏览器里本地搜索与筛选；站点不发任何接口请求，也不加载外部资源。</p>"
        "</div>"
        f'<div class="mt-8 flex flex-wrap gap-3"><a class="{PRIMARY_BTN}" href="{up}index.html">看全部动态 {_svg("chevron_right", 14)}</a></div>'
        "</div>"
    )
    return _head("关于 · " + SITE_NAME, up, SITE_DESC) + _shell("about", up, body)


def _not_found_page() -> str:
    root = "/jingtong-intel-site/"
    body = (
        '<div class="flex min-h-[70vh] items-center justify-center px-2 py-16"><div class="max-w-sm text-center">'
        '<div class="mx-auto mb-5 flex size-10 items-center justify-center text-accent">'
        '<svg viewBox="0 0 24 24" class="size-10" aria-hidden="true"><g><circle cx="12" cy="12" r="9" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-dasharray="42 15"></circle></g><circle cx="12" cy="12" r="2.6" fill="currentColor"></circle></svg></div>'
        '<div class="mono text-[12px] text-ink-4">404</div>'
        '<h1 class="mt-1.5 text-[20px] font-bold text-ink">找不到这个页面</h1>'
        '<p class="mt-2 text-[13.5px] leading-relaxed text-ink-3">链接可能有误，或者这条内容已经下架。</p>'
        '<div class="mt-6 flex flex-wrap justify-center gap-2.5">'
        f'<a class="{PRIMARY_BTN}" href="{root}index.html">浏览全部动态</a>'
        "</div></div></div>"
    )
    content = f'<div class="mx-auto max-w-[var(--page-max-reading)]">{body}</div>'
    return _head("页面不存在 · " + SITE_NAME, root, SITE_DESC) + _shell("", root, content)


# --------------------------------------------------------------------------
# 构建入口
# --------------------------------------------------------------------------


def _write(out: Path, rel: str, text: str) -> None:
    target = out / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def build_site(repo: Path, out_dir: Path, key: bytes | None = None, catalog: dict[str, Any] | None = None) -> dict[str, Any]:
    catalog = catalog or load_catalog()
    items = _collect_items(repo, catalog, key)
    out = Path(out_dir)
    if out.exists():
        for p in sorted(out.rglob("*"), reverse=True):
            p.unlink() if p.is_file() else p.rmdir()
    out.mkdir(parents=True, exist_ok=True)

    # 静态资源：AIHOT 编译好的样式表 + 品牌图标 + 本站脚本
    (out / "assets").mkdir(exist_ok=True)
    for name in ("aihot.css", "icon-192.png", "favicon.ico", "apple-icon.png", "AIHOT-LICENSE.txt", "site.js"):
        src = ASSETS / name
        if src.exists():
            shutil.copyfile(src, out / "assets" / name)

    # 公开数据清单（搜索与筛选用；字段只限公开字段）
    slim = [
        {
            "id": i["id"], "title": i["title"], "source": i["source"], "source_name": i["source_name"],
            "source_short": i["source_short"], "date": i["date"], "date_label": i["date_label"],
            "wd": i["wd"], "wdl": i["wdl"], "time": i["time"], "published_at": i["published_at"],
            "published_label": i["published_label"], "ts": i["ts"], "url": i["url"], "summary": i["summary"][:600],
            "title_orig": i["title_orig"], "summary_orig": i["summary_orig"][:600],
            "score": i["score"], "score_reason": i["score_reason"],
        }
        for i in items
    ]
    as_of = max((i["date"] for i in items if i.get("date")), default="unknown")
    _write(out, "data/items.json", json.dumps({"generated_at": as_of, "count": len(slim), "items": slim}, ensure_ascii=False, indent=1) + "\n")

    pages = max(1, math.ceil(len(items) / PAGE_SIZE))
    for n in range(1, pages + 1):
        chunk = items[(n - 1) * PAGE_SIZE : n * PAGE_SIZE]
        up = "" if n == 1 else "../"
        _write(out, "index.html" if n == 1 else f"page/{n}.html", _feed_page(chunk, n, pages, up, all_items=items))

    for item in items:
        _write(out, f"item/{item['id']}.html", _item_page(item))

    _write(out, "daily.html", _daily_page())
    _write(out, "about.html", _about_page())
    _write(out, "404.html", _not_found_page())
    _write(out, ".nojekyll", "")

    return {"items": len(items), "pages": pages, "files": sum(1 for _ in out.rglob("*") if _.is_file()), "out": str(out)}