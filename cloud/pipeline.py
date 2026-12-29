"""云端批处理：plan → fetch → package。

三段各自独立、有明确结束条件，可以分开重跑：

- plan：恢复归档里的源状态，算这一轮谁到期。
- fetch：只跑到期源，复用 collector/collect.py 的原解析器，逐入口记结果。
- package：去重、算增量、加密写回归档。没有增量就不产生批次文件。

不做的事：不依赖 Colima、Ego、localhost:3001、本机数据库；不访问社交平台；
不跑常驻 worker；不覆盖线上版。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import re
import sys
import time
import traceback
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
COLLECTOR_DIR = ROOT / "collector"
if str(COLLECTOR_DIR) not in sys.path:
    sys.path.insert(0, str(COLLECTOR_DIR))

from cloud import archive  # noqa: E402
from cloud.state import State, iso, now_utc, parse_iso  # noqa: E402

MAX_BATCH_BYTES = 26_000_000
MIN_BATCH_BYTES = 28
BATCH_RE = re.compile(r"^batches/20\d\d-(0[1-9]|1[0-2])/[0-9a-f]{32}\.df$")


# ---------------------------------------------------------------- 公共小工具


def load_catalog(path: Path | None = None) -> dict[str, Any]:
    path = path or (ROOT / "cloud" / "sources.json")
    return json.loads(path.read_text(encoding="utf-8"))


def catalog_indexes(catalog: dict[str, Any]) -> tuple[dict[str, dict], dict[str, str]]:
    """返回 (key → 源定义, feed_url → key)。"""
    by_key: dict[str, dict] = {}
    by_feed: dict[str, str] = {}
    for src in catalog.get("sources") or []:
        by_key[src["key"]] = src
        for feed in src.get("feeds") or []:
            by_feed[str(feed.get("url"))] = src["key"]
    return by_key, by_feed


def fingerprint(url: str, title: str) -> str:
    """稳定 ID：同一篇稿子换标题就算新稿，换域名不算新稿是做不到的，所以两者都进哈希。"""
    return hashlib.sha256(f"{url}\x00{title}".encode("utf-8")).hexdigest()[:16]


def content_digest(item: dict[str, Any]) -> str:
    parts = [
        str(item.get("title") or ""),
        str(item.get("url") or ""),
        str(item.get("summary") or ""),
        str(item.get("published_at") or item.get("date") or ""),
    ]
    return hashlib.sha256("\x00".join(parts).encode("utf-8")).hexdigest()[:16]


def _detail(record: dict[str, Any]) -> dict[str, Any]:
    """台账里留一份最小可渲染信息：标题、链接、时间、短摘要。"""
    return {
        "title": record.get("title", "")[:300],
        "url": record.get("url", ""),
        "published_at": record.get("published_at", ""),
        "published_date": record.get("published_date", ""),
        "summary": record.get("summary", "")[:200],
    }


def rel_paths(repo: Path) -> dict[str, Path]:
    return {
        "state": repo / "state" / "state.df",
        "inventory": repo / "state" / "inventory.df",
        "batches": repo / "batches",
    }


# ---------------------------------------------------------------- plan


def cmd_plan(repo: Path, catalog_path: Path, out: Path, at: datetime | None = None) -> dict[str, Any]:
    at = at or now_utc()
    catalog = load_catalog(catalog_path)
    by_key, _ = catalog_indexes(catalog)
    paths = rel_paths(repo)

    key = archive.key_from_env()
    state = State.from_dict(archive.open_file(paths["state"], key) if paths["state"].exists() else None)

    intervals = {k: int(v.get("interval_minutes") or catalog["default_interval_minutes"]) for k, v in by_key.items()}
    enabled = {k for k, v in by_key.items() if v.get("cloud") == "enabled"}
    skipped = {k: v.get("reason", "") for k, v in by_key.items() if v.get("cloud") != "enabled"}

    due = [sid for sid in state.due_sources(intervals, at) if sid in enabled]
    plan = {
        "at": iso(at),
        "lookback_days": int(catalog.get("lookback_days") or 7),
        "due": due,
        "waiting": sorted(sid for sid in enabled if sid not in due),
        "skipped": skipped,
        "known_records": len(state.records),
    }
    out.write_text(json.dumps(plan, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"plan: 到期 {len(due)} 源，未到期 {len(plan['waiting'])} 源，跳过 {len(skipped)} 源，台账 {len(state.records)} 条")
    return plan


# ---------------------------------------------------------------- fetch

ERR_RE = re.compile(r"^\s*ERR\s")


def classify_error(text: str) -> str:
    low = text.lower()
    if "429" in text or "too many requests" in low or "rate" in low:
        return "rate_limited"
    if "403" in text or "401" in text:
        return "blocked"
    if "timeout" in low or "timed out" in low:
        return "timeout"
    if "connection" in low:
        return "unreachable"
    if "404" in text:
        return "gone"
    return "failed"


def cmd_fetch(
    repo: Path,
    catalog_path: Path,
    plan_path: Path,
    out: Path,
    run_id: str = "",
    runner=None,
) -> dict[str, Any]:
    """只采 plan 里的到期源。runner 可注入，测试时不打网络。"""
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    catalog = load_catalog(catalog_path)
    by_key, by_feed = catalog_indexes(catalog)
    due = set(plan.get("due") or [])
    days = int(plan.get("lookback_days") or 7)

    # 构造一个只含到期源的 cfg，其余源不会进入 collect 的作业队列。
    import yaml

    cfg = yaml.safe_load((COLLECTOR_DIR / "sources.yaml").read_text(encoding="utf-8"))
    meta = dict(cfg.get("meta") or {})
    # 云端跨洋链路抖动比本机大，连接错误要重试一次，否则每轮都有一批源假失败。
    meta["retry_transient"] = True
    subset: dict[str, Any] = {"meta": meta, "competitors": [], "signals": []}
    for group in ("competitors", "signals"):
        for ent in cfg.get(group) or []:
            if ent.get("id") in due:
                subset[group].append(ent)

    chosen = sum(len(e.get("feeds") or []) for g in ("competitors", "signals") for e in subset[g])
    failures: list[tuple[str, str]] = []
    items: list[dict] = []
    log_text = ""

    if chosen:
        if runner is None:
            import collect as collector

            # ashby 解析器原本读采集仓库里的 data/ashby-baseline.json（本机岗位基线）。
            # 云端没有那个文件，所以把 DATA 指到本次任务的临时目录，并给每个 board
            # 写一个空基线：7 天窗口 + 台账去重已经够用，不需要把本机数据搬上来。
            data_dir = out.parent / "collector-data"
            data_dir.mkdir(parents=True, exist_ok=True)
            boards = {}
            for src in catalog.get("sources") or []:
                for f in src.get("feeds") or []:
                    if f.get("type") == "ashby":
                        boards[str(f["url"]).rstrip("/").rsplit("/", 1)[-1]] = []
            (data_dir / "ashby-baseline.json").write_text(json.dumps(boards), encoding="utf-8")
            collector.DATA = data_dir

            buf = io.StringIO()
            started = time.time()
            try:
                with redirect_stdout(buf), redirect_stderr(buf):
                    items = collector.collect(subset, days, failures)
            finally:
                log_text = buf.getvalue()
                elapsed = time.time() - started
        else:
            started = time.time()
            items, failures = runner(subset, days)
            elapsed = time.time() - started
    else:
        elapsed = 0.0

    # 入口级结果：成功条数 / 失败原因，逐项落到源上。
    per_feed: dict[str, dict[str, Any]] = {}
    for item in items:
        feed_url = str(item.get("feed") or "")
        row = per_feed.setdefault(feed_url, {"ok": 0, "error": "", "status": "ok"})
        row["ok"] += 1
    for _owner, feed_url in failures:
        row = per_feed.setdefault(feed_url, {"ok": 0, "error": "", "status": "failed"})
        row["status"] = "failed"
    # 日志格式是 "  ERR <owner 补齐38位> <type> <异常>: <详情>"，owner 里可能带空格，
    # 所以按 owner 原文在行里定位，比正则切分稳。
    err_lines = [ln for ln in log_text.splitlines() if ln.strip().startswith("ERR ")]
    for owner, feed_url in failures:
        row = per_feed.get(feed_url)
        if row is None:
            continue
        line = next((ln for ln in err_lines if owner and owner in ln), "")
        detail = line.split(owner, 1)[1].strip() if owner and owner in line else ""
        detail = re.sub(r"^\S+\s+", "", detail)  # 去掉入口类型
        row["error"] = detail[:300]
        row["kind"] = classify_error(detail)

    per_source: dict[str, dict[str, Any]] = {}
    for feed_url, row in per_feed.items():
        key = by_feed.get(feed_url)
        if not key:
            continue
        agg = per_source.setdefault(key, {"status": "empty", "items": 0, "errors": []})
        agg["items"] += row["ok"]
        if row["status"] == "failed":
            agg["errors"].append({"feed": feed_url, "kind": row.get("kind", "failed"), "detail": row["error"]})
    # 到期但一个入口都没回数据的源，也算零新增（不是失败）。
    for key in due:
        agg = per_source.setdefault(key, {"status": "empty", "items": 0, "errors": []})
        if agg["errors"]:
            agg["status"] = "failed"
        elif agg["items"] > 0:
            agg["status"] = "ok"
        else:
            agg["status"] = "empty"

    raw = {
        "at": plan.get("at"),
        "elapsed_seconds": round(elapsed, 1),
        "feeds_attempted": chosen,
        "items": items,
        "failures": [{"feed": f, "owner": o} for o, f in failures],
        "per_source": per_source,
    }
    out.write_text(json.dumps(raw, ensure_ascii=False) + "\n", encoding="utf-8")
    ok = sum(1 for v in per_source.values() if v["status"] == "ok")
    empty = sum(1 for v in per_source.values() if v["status"] == "empty")
    bad = sum(1 for v in per_source.values() if v["status"] == "failed")
    print(f"fetch: {chosen} 个入口，{len(items)} 条候选；源级 ok {ok} / 零新增 {empty} / 失败 {bad}")
    return raw


# ---------------------------------------------------------------- package


def cmd_package(repo: Path, raw_path: Path, out: Path, at: datetime | None = None, key: bytes | None = None) -> dict[str, Any]:
    """去重 → 写加密批次 → 回写 state/inventory。没有增量就不落批次。"""
    at = at or now_utc()
    raw = json.loads(raw_path.read_text(encoding="utf-8"))
    catalog = load_catalog()
    by_key, by_feed = catalog_indexes(catalog)
    paths = rel_paths(repo)
    key = key or archive.key_from_env()

    state = State.from_dict(archive.open_file(paths["state"], key) if paths["state"].exists() else None)
    at_iso = iso(at)

    added: list[dict] = []
    updated: list[dict] = []
    unchanged = 0
    rejected = 0
    new_by_source: dict[str, int] = {}

    for item in raw.get("items") or []:
        url = str(item.get("url") or "").strip()
        title = str(item.get("title") or "").strip()
        feed_url = str(item.get("feed") or "")
        if not url or not title:
            rejected += 1
            continue
        # 二次拦截：即使上游漏了，社交平台和微信原文也不进云端台账。
        from social_platform_hold import held_url

        if held_url(url):
            rejected += 1
            continue

        fp = fingerprint(url, title)
        digest = content_digest(item)
        source = by_feed.get(feed_url) or str(item.get("owner") or "unknown")
        row = state.records.get(fp)

        record = {
            "fp": fp,
            "source": source,
            "group": (by_key.get(source) or {}).get("group", ""),
            "title": title,
            "url": url,
            "published_at": str(item.get("published_at") or ""),
            "published_date": str(item.get("date") or ""),
            "summary": str(item.get("summary") or "")[:1200],
            "digest": digest,
            "status": "unrated",  # 没有获准的云端模型，不编摘要、不打分
            "first_seen": (row or {}).get("first_seen") or at_iso,
            "last_seen": at_iso,
        }
        if row is None:
            added.append(record)
            new_by_source[source] = new_by_source.get(source, 0) + 1
            state.remember(fp, first_seen=at_iso, digest=digest, source=source, status="unrated", detail=_detail(record))
        elif row.get("digest") != digest:
            updated.append(record)
            state.remember(fp, first_seen=row.get("first_seen") or at_iso, digest=digest, source=source, status=row.get("status") or "unrated", detail=_detail(record))
        else:
            unchanged += 1
            state.remember(fp, first_seen=row.get("first_seen") or at_iso, digest=digest, source=source, status=row.get("status") or "unrated", detail=_detail(record))

    # 回填源状态：零新增也是成功，让冷却往前走，避免每轮都重查同一个源。
    for source, agg in (raw.get("per_source") or {}).items():
        status = agg.get("status")
        kinds = {e.get("kind") for e in agg.get("errors") or []}
        if status == "failed":
            state.record_result(
                source,
                "failed",
                at,
                new_count=new_by_source.get(source, 0),
                detail="; ".join(f"{e.get('kind')}: {e.get('detail')}" for e in agg.get("errors") or [])[:300],
                rate_limited="rate_limited" in kinds,
            )
        else:
            state.record_result(
                source,
                "ok" if status == "ok" else "empty",
                at,
                new_count=new_by_source.get(source, 0),
                detail=f"{agg.get('items', 0)} 条候选",
            )

    pruned = state.prune(at)

    delta_payload = {"at": at_iso, "added": added, "updated": updated}
    batch_path = None
    if added or updated:
        digest_seed = f"{at_iso}|{len(added)}|{len(updated)}|{added[0]['fp'] if added else ''}"
        batch_name = hashlib.sha256(digest_seed.encode()).hexdigest()[:32]
        batch_path = paths["batches"] / at_iso[:7] / f"{batch_name}.df"
        size = archive.seal_file(batch_path, delta_payload, key)
        if size >= MAX_BATCH_BYTES:
            raise SystemExit(f"批次文件 {size} 字节超过上限，停止写入避免污染归档")
    archive.seal_file(paths["state"], state.to_dict(), key)
    archive.seal_file(paths["inventory"], {"version": 1, "records": state.records}, key)

    summary = {
        "at": at_iso,
        "added": len(added),
        "updated": len(updated),
        "unchanged": unchanged,
        "rejected": rejected,
        "pruned": pruned,
        "batch": str(batch_path.relative_to(repo)) if batch_path else None,
        "totals": {"records": len(state.records), "by_status": state.summary()},
        "per_source_new": new_by_source,
        "changed": bool(added or updated),
    }
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(
        f"package: 新增 {len(added)} / 更新 {len(updated)} / 同稿 {unchanged} / 拒收 {rejected}"
        f"；台账 {len(state.records)} 条；批次 {summary['batch'] or '无'}"
    )
    return summary


# ---------------------------------------------------------------- verify


def cmd_verify(repo: Path) -> dict[str, Any]:
    """归档完整性检查：不跟随符号链接、路径合规、大小在区间内、能被解封。"""
    key = archive.key_from_env()
    archive.refuse_symlinks(repo)
    problems: list[str] = []
    has_state = (repo / "state" / "state.df").exists()
    batch_files = list((repo / "batches").rglob("*.df")) if (repo / "batches").exists() else []
    if not has_state and not batch_files:
        # 首轮：归档分支还是空的，这不是错误。
        print("verify: 空归档（首轮），通过")
        return {"batches": 0, "problems": [], "ok": True, "empty": True}
    batches = sorted(p for p in (repo / "batches").rglob("*.df")) if (repo / "batches").exists() else []
    for p in batches:
        rel = str(p.relative_to(repo)).replace("\\", "/")
        if not BATCH_RE.match(rel):
            problems.append(f"路径不合规: {rel}")
        size = p.stat().st_size
        if not (MIN_BATCH_BYTES < size < MAX_BATCH_BYTES):
            problems.append(f"大小异常: {rel} {size}B")
        try:
            archive.open_file(p, key)
        except Exception as exc:
            problems.append(f"解封失败: {rel} {exc}")
    for name in ("state", "inventory"):
        f = repo / "state" / f"{name}.df"
        if not f.exists():
            problems.append(f"缺少 {f.relative_to(repo)}")
            continue
        try:
            archive.open_file(f, key)
        except Exception as exc:
            problems.append(f"解封失败: {f.relative_to(repo)} {exc}")
    result = {"batches": len(batches), "problems": problems, "ok": not problems}
    print(f"verify: {len(batches)} 个批次，{'通过' if not problems else f'{len(problems)} 个问题'}")
    for p in problems:
        print(f"  - {p}")
    return result
