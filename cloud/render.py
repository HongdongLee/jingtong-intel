"""把台账渲染成两样东西：给人看的私有预览，和等待批准的公开候选清单。

公开清单默认是空的——这里只生产"候选"，不生产"已批准"。
approve 由人来做（改 cloud/public-approved.json），render 不会自己把候选变成公开。
"""
from __future__ import annotations

import html
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from cloud import archive
from cloud.pipeline import catalog_indexes, load_catalog, rel_paths
from cloud.state import State, parse_iso

# 公开产物里绝对不能出现的字段。原文全文、正文 HTML、令牌、评分细节都在内。
FORBIDDEN_FIELDS = {
    "body_text", "content", "html", "raw", "ocr", "score", "scores", "rank", "ranking",
    "relevance", "assessment", "judgement", "token", "access_token", "cookie", "trace",
}


def safe_origin(url: str) -> tuple[str, bool]:
    """原文链接必须是 http(s)，且不带任何凭证或查询里的令牌。"""
    try:
        parts = urlsplit(url)
    except ValueError:
        return "", False
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return "", False
    if parts.username or parts.password:
        return "", False
    host = parts.hostname.lower()
    allowed = ("x.com", "twitter.com", "xiaohongshu.com", "okjike.com", "mp.weixin.qq.com")
    if host == allowed[0] or host.endswith("." + allowed[0]) or any(host == a or host.endswith("." + a) for a in allowed[1:]):
        return "", False
    query = parts.query.lower()
    if any(k in query for k in ("token=", "access_token=", "cookie=", "session=", "sig=", "signature=")):
        return "", False
    clean = parts._replace(query="", fragment="").geturl()
    return clean, True


def load_state(repo: Path, key: bytes | None = None) -> State:
    key = key or archive.key_from_env()
    f = rel_paths(repo)["state"]
    return State.from_dict(archive.open_file(f, key) if f.exists() else None)


def build_candidates(
    repo: Path,
    catalog: dict[str, Any] | None = None,
    key: bytes | None = None,
    approved_sources: set[str] | None = None,
) -> dict[str, Any]:
    """approved_sources 只在试算预览时传；生产路径永远读 public-approved.json。"""
    catalog = catalog or load_catalog()
    by_key, _ = catalog_indexes(catalog)
    state = load_state(repo, key)

    if approved_sources is None:
        f = Path(__file__).parent / "public-approved.json"
        approved_sources = set(json.loads(f.read_text(encoding="utf-8")).get("sources") or []) if f.exists() else set()

    approved: list[dict] = []
    blocked: dict[str, int] = {}
    for fp, row in state.records.items():
        src = by_key.get(row.get("source", ""), {})
        url, ok = safe_origin(row.get("url", "")) if row.get("url") else ("", False)
        if not ok:
            blocked["原文链接不合规"] = blocked.get("原文链接不合规", 0) + 1
            continue
        if row.get("source") not in approved_sources:
            blocked["信源未批准"] = blocked.get("信源未批准", 0) + 1
            continue
        item = {
            "id": fp,
            "source": row.get("source"),
            "source_name": src.get("name", row.get("source")),
            "title": row.get("title", ""),
            "url": url,
            "published_at": row.get("published_at") or row.get("published_date") or "",
            "first_seen": row.get("first_seen", ""),
            "summary": (row.get("summary") or "")[:200],
            "status": "unrated",
        }
        for bad in FORBIDDEN_FIELDS & set(item):
            item.pop(bad, None)
        approved.append(item)

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "approved_sources": sorted(approved_sources),
        "records": len(state.records),
        "candidates": len(approved),
        "blocked": blocked,
        "items": approved,
    }


def _fmt(dt_text: str) -> str:
    dt = parse_iso(dt_text)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if dt else "—"


def render_preview(repo: Path, out_dir: Path, key: bytes | None = None, catalog: dict[str, Any] | None = None) -> dict[str, Path]:
    """私有预览：白底黑字，按源列出条目和这一轮的运行状态。"""
    catalog = catalog or load_catalog()
    by_key, _ = catalog_indexes(catalog)
    state = load_state(repo, key)
    cand = build_candidates(repo, catalog, key)

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "candidates.json").write_text(json.dumps(cand, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")

    rows = []
    for key_name, st in sorted(state.sources.items()):
        src = by_key.get(key_name, {})
        rows.append(
            "<tr>"
            f"<td>{html.escape(src.get('name', key_name))}</td>"
            f"<td>{html.escape(src.get('engine_id') or '—')}</td>"
            f"<td>{st.last_status}</td>"
            f"<td>{st.last_new}</td>"
            f"<td>{_fmt(st.last_check or '')}</td>"
            f"<td>{st.fail_streak}</td>"
            f"<td>{_fmt(st.hold_until or '')}</td>"
            f"<td class='muted'>{html.escape(st.last_detail or '')}</td>"
            "</tr>"
        )

    recent = sorted(
        state.records.items(),
        key=lambda kv: kv[1].get("first_seen") or "",
        reverse=True,
    )[:200]
    items_html = []
    for fp, row in recent:
        url, ok = safe_origin(row.get("url", "")) if row.get("url") else ("", False)
        link = f"<a href='{html.escape(url)}' rel='noopener noreferrer nofollow' target='_blank'>原文</a>" if ok else "<span class='muted'>链接不可直出</span>"
        items_html.append(
            "<tr>"
            f"<td>{html.escape(row.get('title', '')[:120])}</td>"
            f"<td>{html.escape(row.get('source', ''))}</td>"
            f"<td>{html.escape(row.get('published_date') or '—')}</td>"
            f"<td>{_fmt(row.get('first_seen') or '')}</td>"
            f"<td>{link}</td>"
            "</tr>"
        )

    stats = state.summary()
    doc = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow">
<title>境瞳雷达 · 云端预览（私有）</title>
<style>
body{{background:#fff;color:#111;font:15px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC","Noto Sans SC",sans-serif;margin:0;padding:28px 20px 60px;}}
main{{max-width:1080px;margin:0 auto}}
h1{{font-size:22px;margin:0 0 6px}} h2{{font-size:16px;margin:34px 0 10px;padding-bottom:6px;border-bottom:1px solid #e5e5e5}}
p.lead{{color:#555;margin:0 0 4px}}
table{{width:100%;border-collapse:collapse;font-size:13px}}
th,td{{text-align:left;padding:6px 8px;border-bottom:1px solid #eee;vertical-align:top}}
th{{background:#fafafa;font-weight:600}}
.muted{{color:#888}} .tag{{display:inline-block;padding:1px 7px;border:1px solid #ddd;border-radius:999px;font-size:12px;color:#555}}
.kpi{{display:flex;gap:18px;flex-wrap:wrap;margin:14px 0 0}} .kpi div{{border:1px solid #e5e5e5;border-radius:8px;padding:8px 14px}}
.kpi b{{display:block;font-size:20px}}
</style></head><body><main>
<h1>境瞳雷达 · 云端预览</h1>
<p class="lead">私有预览，仅供本人核对。所有条目状态为 <span class="tag">未评选</span>：没有获准的云端模型，不生成摘要、不打分。</p>
<p class="lead">生成时间 {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}</p>
<div class="kpi">
<div><b>{len(state.records)}</b>台账条目</div>
<div><b>{len(state.sources)}</b>有记录的源</div>
<div><b>{cand['candidates']}</b>公开候选</div>
<div><b>{stats.get('unrated', 0)}</b>未评选</div>
</div>
<h2>源运行状态</h2>
<table><thead><tr><th>源</th><th>引擎 ID</th><th>上次结果</th><th>新增</th><th>上次检查</th><th>连败</th><th>冷却至</th><th>说明</th></tr></thead>
<tbody>{''.join(rows) or '<tr><td colspan="8" class="muted">还没有任何源记录</td></tr>'}</tbody></table>
<h2>最近入账（前 200 条）</h2>
<table><thead><tr><th>标题</th><th>源</th><th>首发</th><th>首次发现</th><th>原文</th></tr></thead>
<tbody>{''.join(items_html) or '<tr><td colspan="5" class="muted">暂无</td></tr>'}</tbody></table>
</main></body></html>
"""
    index = out_dir / "index.html"
    index.write_text(doc, encoding="utf-8")
    return {"index": index, "candidates": out_dir / "candidates.json"}
