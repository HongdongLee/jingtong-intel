#!/usr/bin/env python3
"""试算：如果批准这些源，公开站会长什么样。不修改白名单，只生成预览。"""
import sys, json, html
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from cloud import render

SUGGESTED = ["arxiv", "journal-jasss", "openreview-social-sim", "microsoft-tinytroupe",
             "expectedparrot-edsl", "nvidia-user-simulation", "humansand", "simile"]

def main():
    repo = Path(sys.argv[1] if len(sys.argv) > 1 else "run/archive")
    out = Path(sys.argv[2] if len(sys.argv) > 2 else "run/public-preview")
    out.mkdir(parents=True, exist_ok=True)
    cand = render.build_candidates(repo, approved_sources=set(SUGGESTED))
    (out / "candidates-trial.json").write_text(json.dumps(cand, ensure_ascii=False, indent=1), encoding="utf-8")
    rows = "".join(
        f"<li><a href='{html.escape(i['url'])}' target='_blank' rel='noopener noreferrer nofollow'>{html.escape(i['title'])}</a>"
        f"<span class='meta'>{html.escape(i['source_name'])} · {html.escape(i['published_at'][:10] or '—')}</span>"
        f"<p>{html.escape(i['summary'][:160])}</p><span class='tag'>未评选</span></li>"
        for i in cand["items"]
    )
    doc = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>公开站试算预览</title>
<style>body{{background:#fff;color:#111;font:16px/1.65 -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;margin:0;padding:26px 18px 60px}}
main{{max-width:680px;margin:0 auto}}h1{{font-size:21px;margin:0 0 4px}}p.lead{{color:#666;font-size:14px;margin:0 0 18px}}
ul{{list-style:none;padding:0}}li{{border-bottom:1px solid #eee;padding:14px 0}}
a{{color:#111;text-decoration:none;font-weight:600;display:block;margin-bottom:4px}}
.meta{{color:#888;font-size:13px}}p{{margin:6px 0;color:#444;font-size:14px}}
.tag{{font-size:12px;color:#666;border:1px solid #ddd;border-radius:999px;padding:1px 8px}}</style></head>
<body><main><h1>境瞳雷达 · 社会模拟赛道动态</h1>
<p class="lead">试算预览：按建议白名单生成，共 {cand['candidates']} 条；未批准前不会发布任何内容。</p>
<ul>{rows or "<li>没有符合白名单的条目</li>"}</ul></main></body></html>"""
    (out / "index.html").write_text(doc, encoding="utf-8")
    print(f"候选 {cand['candidates']} 条；受阻 {cand['blocked']}；写出 {out/'index.html'}")

if __name__ == "__main__":
    main()
