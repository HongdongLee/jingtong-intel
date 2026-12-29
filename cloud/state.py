"""每轮的源冷却与记录台账。

两个东西必须分开记：
- 源的状态：上次什么时候查、连败几次、限流冷却到什么时候。决定这一轮查谁。
- 条目的台账：稳定 ID → 首次发现时间、内容摘要。决定一条是不是新稿。

台账是判断"新稿 / 同稿"的唯一依据，所以它跟加密归档一起持久化，
不能只放在当次运行的磁盘或临时 artifact 里。
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timedelta, timezone
from typing import Any

STATE_VERSION = 1

# 连败退避（分钟）：1→30、2→60、3→180、之后封顶 360。限流单独给 240。
BACKOFF = {1: 30, 2: 60, 3: 180}
BACKOFF_MAX = 360
RATE_LIMIT_HOLD = 240

# 台账保留天数。超过这个天数没再出现的条目只留 fingerprint，避免无限膨胀。
RECORD_TTL_DAYS = 180


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime | None) -> str | None:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds") if dt else None


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


@dataclass
class SourceState:
    last_check: str | None = None
    last_success: str | None = None
    fail_streak: int = 0
    hold_until: str | None = None
    last_new: int = 0
    last_status: str = "unknown"  # ok / empty / rate_limited / failed / skipped
    last_detail: str = ""

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "SourceState":
        known = {k: d[k] for k in cls.__dataclass_fields__ if k in d}
        return cls(**known)


@dataclass
class State:
    sources: dict[str, SourceState] = field(default_factory=dict)
    records: dict[str, dict[str, Any]] = field(default_factory=dict)
    version: int = STATE_VERSION

    # ---------- 序列化 ----------

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "sources": {k: asdict(v) for k, v in self.sources.items()},
            "records": self.records,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "State":
        if not d:
            return cls()
        sources = {k: SourceState.from_dict(v) for k, v in (d.get("sources") or {}).items()}
        return cls(
            sources=sources,
            records=dict(d.get("records") or {}),
            version=int(d.get("version") or STATE_VERSION),
        )

    # ---------- 到期判断 ----------

    def source(self, source_id: str) -> SourceState:
        return self.sources.setdefault(source_id, SourceState())

    def is_due(self, source_id: str, interval_minutes: int, at: datetime) -> bool:
        st = self.sources.get(source_id)
        if st is None:
            return True
        hold = parse_iso(st.hold_until)
        if hold and hold > at:
            return False
        last = parse_iso(st.last_check)
        if last is None:
            return True
        return at - last >= timedelta(minutes=interval_minutes)

    def due_sources(self, intervals: dict[str, int], at: datetime) -> list[str]:
        return [sid for sid in intervals if self.is_due(sid, intervals[sid], at)]

    # ---------- 回填结果 ----------

    def record_result(
        self,
        source_id: str,
        status: str,
        at: datetime,
        new_count: int = 0,
        detail: str = "",
        rate_limited: bool = False,
    ) -> SourceState:
        st = self.source(source_id)
        st.last_check = iso(at)
        st.last_new = new_count
        st.last_status = status
        st.last_detail = detail[:300]
        if status in ("ok", "empty"):
            st.last_success = iso(at)
            st.fail_streak = 0
            st.hold_until = None
        elif rate_limited:
            st.fail_streak += 1
            st.hold_until = iso(at + timedelta(minutes=RATE_LIMIT_HOLD))
        else:
            st.fail_streak += 1
            wait = BACKOFF.get(st.fail_streak, BACKOFF_MAX)
            st.hold_until = iso(at + timedelta(minutes=wait))
        return st

    # ---------- 台账 ----------

    def seen(self, fingerprint: str) -> bool:
        return fingerprint in self.records

    def remember(self, fingerprint: str, *, first_seen: str, digest: str, source: str, status: str, detail: dict | None = None) -> None:
        """台账要能独立重建预览，所以标题和原文链接必须一起存。"""
        row = self.records.get(fingerprint)
        if row:
            row["digest"] = digest
            row["last_seen"] = first_seen
            row["status"] = status
            if detail:
                row.update({k: v for k, v in detail.items() if v})
            return
        self.records[fingerprint] = {
            "first_seen": first_seen,
            "last_seen": first_seen,
            "digest": digest,
            "source": source,
            "status": status,
            **(detail or {}),
        }

    def prune(self, at: datetime, ttl_days: int = RECORD_TTL_DAYS) -> int:
        cutoff = at - timedelta(days=ttl_days)
        drop = [
            fp
            for fp, row in self.records.items()
            if (parse_iso(row.get("last_seen") or row.get("first_seen")) or at) < cutoff
        ]
        for fp in drop:
            self.records.pop(fp, None)
        return len(drop)

    def summary(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for row in self.records.values():
            counts[row.get("status", "unknown")] = counts.get(row.get("status", "unknown"), 0) + 1
        return counts
