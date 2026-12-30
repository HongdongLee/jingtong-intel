"""历史回填：把旧雷达（本机 AIHOT 库 + 旧简报）里白名单 8 源的历史条目灌回云端台账。

种子 `cloud/backfill-seed.json` 只含公开字段：源、标题、原文链接、日期、信源摘要，
全部来自公开网页。回填不另开路径，还是走 `pipeline.cmd_package`：同样的指纹去重、
社交硬拦（`held_url`）、加密批次和台账回写，与日常采集完全一致。
"""
from __future__ import annotations

import json
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

from cloud import pipeline

SEED = Path(__file__).resolve().parent / "backfill-seed.json"


def load_seed(path: Path | None = None) -> list[dict[str, str]]:
    raw = json.loads((path or SEED).read_text(encoding="utf-8"))
    rows: list[dict[str, str]] = []
    for r in raw:
        url = str(r.get("url") or "").strip()
        title = str(r.get("title") or "").strip()
        source = str(r.get("source") or "").strip()
        if not (url and title and source):
            continue
        rows.append(
            {
                "source": source,
                "title": title[:300],
                "url": url,
                "summary": str(r.get("summary") or "").strip()[:1200],
                "published_at": str(r.get("published_at") or "").strip(),
                "date": str(r.get("date") or "").strip(),
            }
        )
    return rows


def cmd_backfill(repo: Path, out: Path, seed_path: Path | None = None, at: datetime | None = None, key: bytes | None = None) -> dict[str, Any]:
    seed = load_seed(seed_path)
    catalog = pipeline.load_catalog()
    by_key, _ = pipeline.catalog_indexes(catalog)
    items = []
    skipped = 0
    for row in seed:
        src = by_key.get(row["source"])
        if not src:
            skipped += 1
            continue
        feeds = src.get("feeds") or []
        items.append(
            {
                "owner": src.get("name", row["source"]),
                "title": row["title"],
                "url": row["url"],
                "summary": row["summary"],
                "date": row["date"],
                "published_at": row["published_at"],
                "feed": str(feeds[0]["url"]) if feeds else "",
            }
        )
    with tempfile.TemporaryDirectory() as td:
        raw = Path(td) / "backfill-raw.json"
        raw.write_text(json.dumps({"at": None, "items": items, "per_source": {}}, ensure_ascii=False), encoding="utf-8")
        summary = pipeline.cmd_package(repo, raw, out, at=at, key=key)
    summary["seed"] = len(seed)
    summary["seed_skipped"] = skipped
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"backfill: 种子 {len(seed)} 条，新增 {summary['added']} / 已存在 {summary['unchanged']} / 拒收 {summary['rejected']}")
    return summary
