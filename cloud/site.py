"""把加密台账渲染成可以放到 GitHub Pages 的静态站。

只从白名单里的源取数，只输出：标题、来源、首发日期、原文链接、短摘要、未评选标记。
企业档案、竞品矩阵、图谱、盯梢名单、评分、正文全文、OCR 一律不出。

所有链接都是相对路径，页面在 `/jingtong-intel-site/` 下能直接打开、刷新、复制到新窗口。
站点不请求任何接口、不加载任何外部资源。
"""
from __future__ import annotations

import html
import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cloud.pipeline import catalog_indexes, load_catalog
from cloud.render import load_state, safe_origin

PAGE_SIZE = 40
SITE_NAME = "境瞳雷达 · 社会模拟赛道动态"
CSS = """
:root{--ink:#16181d;--muted:#6b7280;--line:#e8e9ec;--bg:#fff;--tint:#f6f7f9}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.65 -apple-system,BlinkMacSystemFont,"PingFang SC","Hiragino Sans GB","Noto Sans SC",sans-serif;-webkit-text-size-adjust:100%}
a{color:inherit;text-decoration:none}
header{position:sticky;top:0;z-index:9;background:rgba(255,255,255,.94);backdrop-filter:saturate(180%) blur(12px);border-bottom:1px solid var(--line)}
.bar{max-width:720px;margin:0 auto;padding:12px 16px;display:flex;align-items:center;gap:12px}
.brand{font-weight:700;font-size:16px;letter-spacing:-.01em}
.brand small{display:block;font-weight:400;font-size:11px;color:var(--muted);letter-spacing:0}
nav{margin-left:auto;display:flex;gap:14px;font-size:13px;color:var(--muted)}
nav a.active{color:var(--ink);font-weight:600}
main{max-width:720px;margin:0 auto;padding:18px 16px 64px}
.search{width:100%;padding:11px 14px;border:1px solid var(--line);border-radius:11px;font-size:15px;background:var(--tint);outline:none}
.search:focus{background:#fff;border-color:#c9ccd3}
.meta-line{display:flex;justify-content:space-between;align-items:baseline;color:var(--muted);font-size:12px;margin:14px 2px 6px}
ul.list{list-style:none;margin:0;padding:0}
ul.list li{padding:15px 2px;border-bottom:1px solid var(--line)}
ul.list li:last-child{border-bottom:0}
.t{display:block;font-size:16px;font-weight:600;line-height:1.45;letter-spacing:-.005em}
.s{color:var(--muted);font-size:12.5px;margin:5px 0 0}
.x{margin:6px 0 0;color:#4b5058;font-size:14px;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.pill{display:inline-block;margin-top:8px;padding:1px 8px;border:1px solid var(--line);border-radius:999px;font-size:11.5px;color:var(--muted)}
.pager{display:flex;justify-content:center;gap:10px;margin-top:26px;font-size:14px}
.pager a,.pager span{padding:7px 13px;border:1px solid var(--line);border-radius:9px;color:var(--muted)}
.pager a{color:var(--ink)}
.note{background:var(--tint);border-radius:11px;padding:12px 14px;color:#4b5058;font-size:13.5px;margin:0 0 18px}
article h1{font-size:20px;line-height:1.4;margin:6px 0 10px;letter-spacing:-.01em}
article .s{margin:0 0 16px}
article .body{font-size:15px;color:#33373d;white-space:pre-wrap;margin:0 0 20px}
.cta{display:inline-block;padding:10px 16px;border:1px solid var(--ink);border-radius:10px;font-size:14px;font-weight:600}
.back{display:inline-block;margin-top:26px;font-size:13.5px;color:var(--muted)}
footer{max-width:720px;margin:0 auto;padding:0 16px 40px;color:var(--muted);font-size:12px;line-height:1.7}
.empty{color:var(--muted);padding:40px 0;text-align:center}
"""


def _page(title: str, body: str, depth: int, active: str = "") -> str:
    up = "../" * depth
    lex = f"{up}index.html"
    nav = "".join(
        f'<a href="{lex}" class="{"active" if k == active else ""}">{label}</a>'
        for k, label in (("all", "全部动态"), ("search", "搜索"))
    )
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>{html.escape(title)}</title>
<meta name="robots" content="index,follow">
<meta name="description" content="境瞳雷达：社会模拟、合成受访者与 AI 人群仿真赛道的公开动态汇总。">
<style>{CSS}</style></head><body>
<header><div class="bar"><a class="brand" href="{lex}">{html.escape(SITE_NAME)}<small>公开动态 · 未评选</small></a>
<nav>{nav}</nav></div></header>
<main>{body}</main>
<script src="{up}data/search.js"></script>
<footer>本站只汇总公开发布的标题、来源、首发日期和原文链接。条目未经模型评选，摘要取自信源自身描述。
所有内容版权归原作者，点开标题到原文阅读。</footer>
</body></html>"""


def _item_li(item: dict, depth: int) -> str:
    href = f"{'../' * depth}item/{item['id']}.html"
    summary = html.escape(item["summary"][:150]) if item.get("summary") else ""
    return (
        f'<li><a class="t" href="{href}">{html.escape(item["title"])}</a>'
        f'<div class="s">{html.escape(item["source_name"])} · {html.escape(item["published_at"][:10] or "日期未知")}</div>'
        + (f'<p class="x">{summary}</p>' if summary else "")
        + '<span class="pill">未评选</span></li>'
    )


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
        out.append(
            {
                "id": fp,
                "title": (row.get("title") or "").strip(),
                "source": row["source"],
                "source_name": src.get("name", row["source"]),
                "published_at": row.get("published_at") or row.get("published_date") or "",
                "first_seen": row.get("first_seen") or "",
                "url": url,
                "summary": row.get("summary") or "",
            }
        )
    out.sort(key=lambda i: (i["published_at"] or "", i["first_seen"] or ""), reverse=True)
    return out


def build_site(repo: Path, out_dir: Path, key: bytes | None = None, catalog: dict[str, Any] | None = None) -> dict[str, Any]:
    catalog = catalog or load_catalog()
    items = _collect_items(repo, catalog, key)
    out = Path(out_dir)
    if out.exists():
        for p in sorted(out.rglob("*"), reverse=True):
            p.unlink() if p.is_file() else p.rmdir()
    (out / "item").mkdir(parents=True, exist_ok=True)
    (out / "page").mkdir(parents=True, exist_ok=True)
    (out / "data").mkdir(parents=True, exist_ok=True)

    pages = max(1, math.ceil(len(items) / PAGE_SIZE))
    for n in range(1, pages + 1):
        chunk = items[(n - 1) * PAGE_SIZE : n * PAGE_SIZE]
        lis = "".join(_item_li(i, 1 if n > 1 else 0) for i in chunk) or '<li class="empty">还没有公开动态</li>'
        pager = ""
        if pages > 1:
            prev = "index.html" if n == 2 else (f"{n-1}.html" if n > 2 else "")
            nxt = f"{n+1}.html" if n < pages else ""
            back = "../index.html" if n > 1 else ""
            bits = []
            if back:
                bits.append(f'<a href="{back}">首页</a>')
            if n > 2:
                bits.append(f'<a href="page/{n-1}.html">上一页</a>')
            if nxt:
                bits.append(f'<a href="page/{nxt}">下一页</a>' if n > 1 else f'<a href="page/{nxt}">下一页</a>')
            pager = f'<div class="pager">{"".join(bits) or f"<span>{n} / {pages}</span>"}</div>'
        body = (
            '<input class="search" id="q" type="search" placeholder="搜标题、来源、摘要" autocomplete="off">'
            f'<div class="meta-line"><span>共 {len(items)} 条公开动态</span><span id="cnt"></span></div>'
            f'<ul class="list" id="list">{lis}</ul>{pager}'
        )
        doc = _page(SITE_NAME if n == 1 else f"{SITE_NAME} · 第 {n} 页", body, 1 if n > 1 else 0, "all")
        target = out / "index.html" if n == 1 else out / "page" / f"{n}.html"
        target.write_text(doc, encoding="utf-8")

    for item in items:
        rel = "../"
        body = f"""<article>
<h1>{html.escape(item['title'])}</h1>
<div class="s">{html.escape(item['source_name'])} · {html.escape(item['published_at'][:10] or '日期未知')}</div>
{f'<p class="body">{html.escape(item["summary"][:600])}</p>' if item['summary'] else ''}
<a class="cta" href="{html.escape(item['url'])}" target="_blank" rel="noopener noreferrer nofollow">去原文阅读 →</a>
<div class="s" style="margin-top:18px">未评选：本条未经模型评分或摘要改写，仅汇总公开信息。</div>
<a class="back" href="{rel}index.html">← 返回全部动态</a>
</article>"""
        (out / "item" / f"{item['id']}.html").write_text(_page(item["title"], body, 1), encoding="utf-8")

    # 搜索索引与数据清单：只含公开字段
    slim = [
        {"id": i["id"], "t": i["title"], "s": i["source_name"], "d": i["published_at"][:10], "x": i["summary"][:200]}
        for i in items
    ]
    # 更新时间的取法：用数据本身（最新一条的发布日期）而不是构建时刻。
    # 原因是 publish job 靠 git diff 判断“有没有变化”，如果用 now() 每次重建都会产生 diff，
    # 就会每轮都推一个只改了时间戳的空提交，等于“无变化也重复发布”。
    as_of = max((i.get("published_at") or "" for i in items), default="")[:10] or "unknown"
    (out / "data" / "items.json").write_text(
        json.dumps({"generated_at": as_of, "count": len(slim), "items": slim},
                   ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    (out / "search.json").write_text(json.dumps(slim, ensure_ascii=False) + "\n", encoding="utf-8")
    (out / ".nojekyll").write_text("", encoding="utf-8")

    # 搜索：纯本地过滤，不请求任何接口
    js = """
(function(){var q=document.getElementById('q'),list=document.getElementById('list'),cnt=document.getElementById('cnt');if(!q||!list)return;
var rows=[].slice.call(list.querySelectorAll('li'));var data=null;
function norm(s){return (s||'').toLowerCase();}
q.addEventListener('input',function(){var v=norm(q.value.trim());if(!v){rows.forEach(function(r){r.style.display='';});if(cnt)cnt.textContent='';return;}
var shown=0;rows.forEach(function(r){var hit=norm(r.textContent).indexOf(v)>=0;r.style.display=hit?'':'none';if(hit)shown++;});
if(cnt)cnt.textContent='命中 '+shown+' 条';});
})();
"""
    (out / "data" / "search.js").write_text(js, encoding="utf-8")

    return {"items": len(items), "pages": pages, "files": sum(1 for _ in out.rglob("*") if _.is_file()), "out": str(out)}
