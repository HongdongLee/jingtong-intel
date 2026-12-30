#!/usr/bin/env python3
"""境瞳雷达云端批处理入口。

每一段都是"跑完就退出"的一次性任务，没有常驻进程：

    plan     恢复归档 → 算到期源 → plan.json
    fetch    只采到期源 → raw.json（逐入口记成功/零新增/限流/失败）
    package  去重 → 加密批次 + 回写 state/inventory → summary.json
    enrich   白名单条目翻译（Hunyuan-MT-7B）+ 评分（gpt-4o-mini）→ 回写加密台账
    backfill 把 cloud/backfill-seed.json 的历史公开条目回填进加密台账（走 package 同一套去重与拦截）
    preview  出私有预览 HTML 和公开候选清单（候选不自动转公开）
    verify   归档完整性（无软链、路径合规、可解封）
    run      上面四步串一次

密钥只从 JTG_ARCHIVE_KEY 读；没有密钥就直接失败，绝不降级明文写盘。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cloud import archive, pipeline  # noqa: E402


def _at(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None


def main(argv: list[str] | None = None) -> int:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--repo", default="run/archive", help="加密归档工作目录（df-input 分支的 checkout）")
    common.add_argument("--catalog", default=str(ROOT / "cloud" / "sources.json"))
    common.add_argument("--work", default="run", help="中间产物目录")

    ap = argparse.ArgumentParser(prog="jingtong-cloud", description="境瞳雷达云端批处理", parents=[common])
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_plan = sub.add_parser("plan", help="算这一轮到期的源", parents=[common])
    p_plan.add_argument("--at")

    p_fetch = sub.add_parser("fetch", help="采到期源", parents=[common])
    p_fetch.add_argument("--plan", default=None)

    p_pkg = sub.add_parser("package", help="去重并写加密批次", parents=[common])
    p_pkg.add_argument("--raw", default=None)
    p_pkg.add_argument("--at")

    p_prev = sub.add_parser("preview", help="生成私有预览与公开候选", parents=[common])
    p_prev.add_argument("--out", default=None)

    p_enr = sub.add_parser("enrich", help="翻译并评分白名单条目", parents=[common])
    p_enr.add_argument("--limit", type=int, default=None)

    p_bf = sub.add_parser("backfill", help="回填历史公开条目", parents=[common])
    p_bf.add_argument("--seed", default=None)

    sub.add_parser("verify", help="校验归档完整性", parents=[common])

    p_run = sub.add_parser("run", help="plan + fetch + package (+ preview)", parents=[common])
    p_run.add_argument("--preview", action="store_true")
    p_run.add_argument("--at")

    args = ap.parse_args(argv)
    repo = Path(args.repo)
    work = Path(args.work)
    work.mkdir(parents=True, exist_ok=True)
    repo.mkdir(parents=True, exist_ok=True)
    catalog_path = Path(args.catalog)

    if args.cmd == "plan":
        pipeline.cmd_plan(repo, catalog_path, work / "plan.json", _at(args.at))
        return 0

    if args.cmd == "fetch":
        plan = Path(args.plan) if args.plan else work / "plan.json"
        pipeline.cmd_fetch(repo, catalog_path, plan, work / "raw.json", run_id=str(work))
        return 0

    if args.cmd == "package":
        raw = Path(args.raw) if args.raw else work / "raw.json"
        pipeline.cmd_package(repo, raw, work / "summary.json", _at(args.at))
        return 0

    if args.cmd == "preview":
        from cloud import render

        out = Path(args.out) if args.out else work / "preview"
        paths = render.render_preview(repo, out)
        print(f"preview: {paths['index']} / {paths['candidates']}")
        return 0

    if args.cmd == "enrich":
        from cloud import enrich as enrich_mod

        limit = args.limit if args.limit is not None else enrich_mod.DEFAULT_LIMIT
        enrich_mod.enrich(repo, work / "enrich.json", limit=limit)
        return 0

    if args.cmd == "backfill":
        from cloud import backfill

        backfill.cmd_backfill(repo, work / "backfill.json", seed_path=Path(args.seed) if args.seed else None, key=archive.key_from_env())
        return 0

    if args.cmd == "verify":
        return 0 if pipeline.cmd_verify(repo)["ok"] else 1

    if args.cmd == "run":
        plan = pipeline.cmd_plan(repo, catalog_path, work / "plan.json", _at(args.at))
        if not plan["due"]:
            print("没有到期的源，本轮结束（不产生批次）")
            summary = {"added": 0, "updated": 0, "unchanged": 0, "changed": False, "skipped": True}
            (work / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        else:
            pipeline.cmd_fetch(repo, catalog_path, work / "plan.json", work / "raw.json")
            summary = pipeline.cmd_package(repo, work / "raw.json", work / "summary.json", _at(args.at))
        if args.preview:
            from cloud import render

            paths = render.render_preview(repo, work / "preview")
            print(f"preview: {paths['index']}")
        return 0

    return 2


if __name__ == "__main__":
    sys.exit(main())
