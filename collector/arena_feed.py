"""Read scored social-attitude forecasts from Social Simulation Arena."""

import math
import re
from datetime import date, datetime


ARENA = "https://social-simulation-arena.com"
REPO = "https://github.com/Social-Atoms/social-sim-arena/blob/main"
# Two recurring survey measures keep the feed focused and its volume predictable.
SERIES = {
    "civiqs_angry_share": ("Civiqs 美国选民社会情绪", "美国登记选民中对国家现状感到愤怒的比例", "%"),
    "umich_sentiment": ("密歇根大学消费者信心", "美国消费者信心指数", " 点"),
}


def _number(value):
    return type(value) in (float, int) and math.isfinite(value)


def parse_arena_results(feed, cfg, days, owner, note, *, fetch, make_item):
    payload = fetch(feed["url"], cfg).json()
    rounds, stamps, tasks = payload["rounds"], payload["stamps"], payload["tasks"]
    if not isinstance(rounds, list) or not isinstance(stamps, dict) or not isinstance(tasks, list):
        raise ValueError("Arena 的题目、封存记录或观测来源格式已变更")
    sources = {
        series: task["source"]["url"]
        for task in tasks for series in task.get("match", {}).get("series", [])
        if series in SERIES and task.get("source", {}).get("url", "").startswith("https://")
    }
    items = {}
    for row in rounds:
        series = row.get("series")
        if (series not in SERIES or row.get("status") != "resolved"
                or row.get("scoreable") is not True or row.get("target_type") != "continuous_normal"):
            continue
        rid, question = row.get("round_id"), row.get("question")
        if (not isinstance(rid, str) or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", rid)
                or not isinstance(question, str) or not question.strip()):
            continue
        res = row.get("resolution") or {}
        timestamp = res.get("resolved_at")
        observed = res.get("observed_date")
        if (res.get("series") != series or not _number(res.get("value")) or not isinstance(timestamp, str)
                or not observed or series not in sources):
            continue
        try:
            observed = date.fromisoformat(observed)
            resolved = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        except (TypeError, ValueError):
            continue
        if resolved.tzinfo is None or observed > resolved.date():
            continue

        # The public website routes all human-readable rounds through URL fragments.
        # Ingest strips fragments. The official per-round manifest gives each its own path.
        manifest = f"stamps/{rid}.json"
        stamp = stamps.get(rid, {})
        if (stamp.get("round_id") != rid or stamp.get("manifest") is not True
                or stamp.get("manifest_file") != manifest):
            continue
        forecasts, scores = row.get("forecasts") or {}, row.get("scores") or {}
        lines = []
        for key, label in (("crowd", "所有参赛预测的集合"), ("yulan-onesim", "人大 YuLan-OneSim"),
                           ("worldvac-base", "worldVac"), ("persistence", "沿用上期观测的基线")):
            mean = forecasts.get(key, {}).get("mean")
            crps = scores.get(key, {}).get("crps")
            if _number(mean) and _number(crps) and crps >= 0:
                lines.append((key, f"{label}给出的均值为 {mean:g}，CRPS 为 {crps:g}。"))
        keys = {key for key, _ in lines}
        if "persistence" not in keys or len(keys) < 2:
            continue
        label, measure, unit = SERIES[series]
        title = f"Social Simulation Arena · {label}预测与实测（{observed.isoformat()}）"
        description = [
            "Arena 在此轮社会模拟评测中，将事先封存的概率预测与实际公布的群体观测进行对照。",
            f"{observed.isoformat()}，{measure}为 {res['value']:g}{unit}。"
            "以下是该题的概率预测误差（CRPS），分数越低越好。",
            *(line for _, line in lines),
            f"原题为“{question}”",
            f"查看观测来源 {sources[series]}",
            f"查看比赛结果与全部预测 {ARENA}/#question/{rid}",
            f"Arena 于 {timestamp} 结算。原文链接为本题的预测封存凭据。",
        ]
        item = make_item(feed, owner, note, days, f"{REPO}/{manifest}", title,
                         timestamp, "\n".join(description))
        if item and (rid not in items or resolved > items[rid][0]):
            items[rid] = (resolved, item)
    return [item for _, item in items.values()]
