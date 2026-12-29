#!/usr/bin/env python3
"""把一轮实测结果整理成逐源清单：成功 / 零新增 / 限流 / 失败 / 暂不迁移。

不把配置条数当成上线条数：这张表里的每一行都有这一轮的实测结果。
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

STATUS_LABEL = {
    "ok": "有新增",
    "empty": "零新增",
    "failed": "失败",
}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", default="run/raw.json")
    ap.add_argument("--catalog", default="cloud/sources.json")
    ap.add_argument("--summary", default="run/summary.json")
    ap.add_argument("--out", default="docs/sources-report.md")
    args = ap.parse_args()

    catalog = json.loads(Path(args.catalog).read_text(encoding="utf-8"))
    raw = json.loads(Path(args.raw).read_text(encoding="utf-8")) if Path(args.raw).exists() else {"per_source": {}, "items": []}
    summary = json.loads(Path(args.summary).read_text(encoding="utf-8")) if Path(args.summary).exists() else {}
    ps = raw.get("per_source") or {}
    by_key = {s["key"]: s for s in catalog["sources"]}

    counts = {"ok": 0, "empty": 0, "failed": 0}
    lines = [
        "# 云端信源实测清单",
        "",
        f"生成时间：{raw.get('at', '—')}　｜　本轮采集耗时 {raw.get('elapsed_seconds', '—')} 秒",
        "",
        f"- 配置总量：{catalog['counts']['yaml_sources']} 个源 / {catalog['counts']['yaml_entries']} 个入口",
        f"- 本轮实际请求：{raw.get('feeds_attempted', 0)} 个入口，覆盖 {len(ps)} 个源",
        f"- 候选条目：{len(raw.get('items') or [])} 条；入库新增 {summary.get('added', '—')} 条",
        "",
        "## 本轮结果",
        "",
        "| 源 | 分组 | 入口 | 类型 | 结果 | 新增 | 接口 ID | 说明 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    rows = []
    for key, src in by_key.items():
        if src.get("cloud") != "enabled":
            continue
        agg = ps.get(key)
        if agg is None:
            state, new, note = "未请求", 0, "这一轮没到期"
        else:
            state = STATUS_LABEL.get(agg["status"], agg["status"])
            new = agg.get("items", 0)
            errs = agg.get("errors") or []
            note = "；".join(f"[{e['kind']}] {e['detail'][:70]}" for e in errs) if errs else ""
            counts[agg["status"]] = counts.get(agg["status"], 0) + 1
        types = "/".join(sorted({f["type"] for f in src["feeds"]}))
        rows.append(
            f"| {src['name']} | {src['group']} | {len(src['feeds'])} | {types} | {state} | {new} | {src.get('engine_id') or '—'} | {note} |"
        )
    lines += rows
    lines += [
        "",
        f"合计：有新增 {counts.get('ok', 0)} 源，零新增 {counts.get('empty', 0)} 源，失败 {counts.get('failed', 0)} 源。",
        "",
        "## 本轮跳过（不进云端）",
        "",
        "| 源 | 原因 |",
        "| --- | --- |",
    ]
    for key, src in by_key.items():
        if src.get("cloud") == "enabled":
            continue
        lines.append(f"| {src['name']} | {src['reason']} |")
    lines += [
        "",
        "## 单列：AIHOT 原生源",
        "",
        f"AIHOT 的 industry/sources.json 里有 {catalog['counts']['aihot_native_not_collcted']} 个源不在本项目采集范围，"
        "这里是清单，不是上线条目；要迁哪个另说。",
        "",
        "## 说明：\"零新增\"怎么理解",
        "",
        "零新增指的是这一轮解析器跑完、没有落在回看窗口里的新条目。"
        "和本机用的是同一套解析器：如果它会静默返回空，本机也会漏，所以这里不是云端特有的静默失败。"
        "期刊 RSS（如 JASSS 最新一期停在 2026-10-31）和多数机构博客本来就不会每 3 小时出新稿。",
        "",
    ]
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines), encoding="utf-8")
    print(f"写出 {out}（{len(rows)} 行）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
