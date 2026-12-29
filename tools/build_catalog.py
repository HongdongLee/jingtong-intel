#!/usr/bin/env python3
"""生成云端源清单 cloud/sources.json。

只在准备阶段跑一次（本机），产物进仓库；云端运行时不读 AIHOT 或原采集仓库。

三份输入交叉核对：
1. collector/sources.yaml —— 真正决定采什么（competitors / signals 的 feeds）
2. ../jingtong-intel/push_sites.py 的 SOURCE_MAP —— yaml id → AIHOT sourceId
3. AIHOT/industry/sources.json —— 拿到每个 sourceId 的 interval_minutes，并单列 AIHOT 原生源

判定规则（宁严不宽）：
- 任一入口命中社交平台或微信原文域名 → hold，云端不访问
- 需要 OPENALEX_API_KEY 而当前没配 → needs_key，单列跳过
- 其余 → enabled

用法：
    python3 tools/build_catalog.py \
        --yaml collector/sources.yaml \
        --push-sites ~/Projects/jingtong-intel/push_sites.py \
        --aihot-sources ~/Projects/AIHOT/industry/sources.json \
        --out cloud/sources.json
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

import yaml

DEFAULT_INTERVAL = 180  # 分钟。DF-Rank 是每 3 小时看一次到期源，没写明频率的按这个走。

SOCIAL_DOMAINS = (
    "x.com", "twitter.com", "twimg.com", "t.co",
    "xiaohongshu.com", "xhslink.com", "xhslink.cn", "xhscdn.com",
    "okjike.com", "ruguoapp.com", "jellow.club", "jellow.site",
)
WECHAT_HOST = "mp.weixin.qq.com"
KEYED_TYPES = {"openalex_works"}


def host_of(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def is_social(host: str) -> bool:
    return any(host == d or host.endswith("." + d) for d in SOCIAL_DOMAINS)


def load_source_map(path: Path) -> dict[str, str]:
    src = path.read_text(encoding="utf-8")
    m = re.search(r"SOURCE_MAP\s*=\s*\{(.*?)\n\}", src, re.S)
    if not m:
        raise SystemExit(f"在 {path} 里找不到 SOURCE_MAP")
    return dict(re.findall(r'"([^"]+)"\s*:\s*"([^"]+)"', m.group(1)))


def classify(feeds: list[dict], has_key: bool) -> tuple[str, str]:
    hosts = [host_of(str(f.get("url") or "")) for f in feeds]
    if any(is_social(h) for h in hosts):
        return "hold", "入口落在 X / 即刻 / 小红书，云端一律不访问"
    if any(h == WECHAT_HOST for h in hosts):
        return "hold", "入口是微信原文，云端一律不访问"
    keyed = sorted({str(f.get("type")) for f in feeds} & KEYED_TYPES)
    if keyed and not has_key:
        return "needs_key", f"{'/'.join(keyed)} 需要专用密钥，当前未配置，单列跳过"
    return "enabled", ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--yaml", default="collector/sources.yaml")
    ap.add_argument("--push-sites", default=str(Path.home() / "Projects/jingtong-intel/push_sites.py"))
    ap.add_argument("--aihot-sources", default=str(Path.home() / "Projects/AIHOT/industry/sources.json"))
    ap.add_argument("--out", default="cloud/sources.json")
    args = ap.parse_args()

    cfg = yaml.safe_load(Path(args.yaml).read_text(encoding="utf-8"))
    smap = load_source_map(Path(args.push_sites))
    aihot = json.loads(Path(args.aihot_sources).read_text(encoding="utf-8"))
    intervals = {s["id"]: int(s.get("interval_minutes") or DEFAULT_INTERVAL) for s in aihot["sources"]}

    import os

    has_openalex_key = bool(os.environ.get("OPENALEX_API_KEY", "").strip())

    sources: list[dict] = []
    for group in ("competitors", "signals"):
        for ent in cfg.get(group) or []:
            feeds = ent.get("feeds") or []
            key = str(ent["id"])
            engine_id = smap.get(key)
            state, reason = classify(feeds, has_openalex_key)
            sources.append(
                {
                    "key": key,
                    "name": str(ent.get("name") or key),
                    "group": group,
                    "engine_id": engine_id,
                    "interval_minutes": intervals.get(engine_id, DEFAULT_INTERVAL) if engine_id else DEFAULT_INTERVAL,
                    "cloud": state,
                    "reason": reason,
                    "feeds": [
                        {"type": str(f.get("type")), "url": str(f.get("url"))} for f in feeds
                    ],
                }
            )

    # AIHOT 侧有、本仓库不采的原生源。只做清单，不迁移。
    covered = {s["engine_id"] for s in sources if s["engine_id"]}
    native = [
        {
            "id": s["id"],
            "name": s.get("name"),
            "kind": s.get("kind"),
            "interval_minutes": s.get("interval_minutes"),
            "note": "AIHOT 原生源，不由本仓库采集",
        }
        for s in aihot["sources"]
        if s["id"] not in covered
    ]

    entries = sum(len(s["feeds"]) for s in sources)
    counts = {
        "yaml_sources": len(sources),
        "yaml_entries": entries,
        "enabled": sum(1 for s in sources if s["cloud"] == "enabled"),
        "needs_key": sum(1 for s in sources if s["cloud"] == "needs_key"),
        "hold": sum(1 for s in sources if s["cloud"] == "hold"),
        "mapped_to_engine": sum(1 for s in sources if s["engine_id"]),
        "aihot_native_not_collcted": len(native),
    }
    out = {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "default_interval_minutes": DEFAULT_INTERVAL,
        "counts": counts,
        "sources": sources,
        "aihot_native": native,
    }
    dest = Path(args.out)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")

    print(json.dumps(counts, ensure_ascii=False, indent=1))
    print(f"写出 {dest}")
    for state in ("enabled", "needs_key", "hold"):
        names = [s["key"] for s in sources if s["cloud"] == state]
        if names:
            print(f"  {state} ({len(names)}): {', '.join(names)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
