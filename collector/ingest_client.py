"""把宿主机采集结果按批写入本机 AIHOT。"""

import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ENV_PATH = Path.home() / "Projects" / "AIHOT" / ".env"
INGEST_URL = "http://127.0.0.1:3001/api/ingest/items"
PARTIAL_INGEST_URL = "http://127.0.0.1:3001/api/ingest/partial-items"
SOURCE_STATUS_URL = "http://127.0.0.1:3001/api/ingest/source-status"
MAX_ITEMS = 50
MAX_SOURCE_RESULTS = 50


def read_env_var(name: str) -> str | None:
    if ENV_PATH.exists():
        prefix = f"{name}="
        for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if stripped.startswith(prefix):
                val = stripped[len(prefix):].strip()
                if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
                    val = val[1:-1].strip()
                return val or None
    val = os.environ.get(name, "").strip()
    return val or None


def read_ingest_token() -> str:
    if not ENV_PATH.exists():
        sys.exit(f"找不到 {ENV_PATH}")
    token = read_env_var("INGEST_TOKEN")
    if token:
        return token
    sys.exit("AIHOT/.env 里没有 INGEST_TOKEN")


def post_json(url, payload, token, label, *, retry_rate_limit=True):
    req = urllib.request.Request(
        url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST",
    )
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=30) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            if exc.code != 429 or attempt or not retry_rate_limit:
                raise
            delay = exc.headers.get("Retry-After", "60")
            if not delay.isascii() or not delay.isdecimal():
                delay = "60"
            exc.close()
            print(f"{label} 达到推送限流，{delay} 秒后重试该批次", file=sys.stderr, flush=True)
            time.sleep(int(delay))


def push_batches(source_id, source_name, items, token, *, partial=False):
    """逐批返回 API 已确认的条数和新建数，后续批次失败时保留已确认的计数。"""
    for start in range(0, len(items), MAX_ITEMS):
        batch = items[start : start + MAX_ITEMS]
        payload = {"sourceId": source_id, "sourceName": source_name, "items": batch}
        result = (post_json(PARTIAL_INGEST_URL, payload, token, source_id, retry_rate_limit=False)
                  if partial else post_json(INGEST_URL, payload, token, source_id))
        if result.get("ok") is not True or not isinstance(result.get("created"), int):
            raise ValueError("入库接口未确认该批次")
        if partial and result.get("received") != len(batch):
            raise ValueError("部分入库接口未逐条确认该批次")
        yield len(batch), result["created"]


def report_source_status(started_at, results, token):
    results = list(results)
    started_at = started_at.isoformat()
    recorded = 0
    for start in range(0, len(results), MAX_SOURCE_RESULTS):
        batch = results[start : start + MAX_SOURCE_RESULTS]
        payload = {"startedAt": started_at, "results": batch}
        try:
            result = post_json(SOURCE_STATUS_URL, payload, token, "采集状态")
            count = result.get("recorded") if isinstance(result, dict) and result.get("ok") is True else None
            if type(count) is not int or not 0 <= count <= len(batch):
                raise ValueError("采集状态未收到确认")
        except (OSError, ValueError) as error:
            print(f"采集状态已记 {recorded} 个信源，第 {start + 1}–{start + len(batch)} 条上报失败：{error}",
                  file=sys.stderr)
            raise
        recorded += count
    print(f"采集状态已记 {recorded} 个信源")
