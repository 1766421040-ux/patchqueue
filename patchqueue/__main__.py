"""A CLI that does not execute tools, read verifier files, or call any service."""
from __future__ import annotations

import argparse
from contextlib import nullcontext
from pathlib import Path
import sqlite3
import sys

from . import live
from .inspect_queue import explain, inspect_queue
from .policy import POLICIES, Rule
from .ranker import Model, WEIGHTS
from .schema import OUTCOMES, canonical, stream


def parser():
    cli = argparse.ArgumentParser(prog="patchqueue", description="用有限次数验证已经生成的修复候选")
    commands = cli.add_subparsers(dest="operation", required=True)
    definitions = (
        ("init", "从 JSONL 文件创建预算队列"), ("add", "补充整组新问题，不改旧候选"),
        ("next", "保留一份候选或取回同一张未结票"), ("feedback", "确认一次独立验收的结果"),
        ("status", "当前预算与已通过题数"), ("events", "按 JSONL 导出已请求的验证"),
        ("explain", "只读查看下一张票的理由，或检查某一题"), ("inspect", "用无标签特征检查候选池分布"),
    )
    for op, help_text in definitions:
        cmd = commands.add_parser(op, help=help_text)
        cmd.add_argument("db", type=Path, help="SQLite 文件")
        if op == "explain":
            cmd.add_argument("--issue", help="与下一张票比较的题目编号")
        if op in ("init", "add"):
            cmd.add_argument("--input", required=True, help="JSONL 路径或 - 读取标准输入")
        if op == "init":
            cmd.add_argument("--budget", type=int, required=True)
            cmd.add_argument("--policy", choices=POLICIES, default="round-ranked")
            cmd.add_argument("--seed", type=int, default=0)
            cmd.add_argument("--model", type=Path, default=WEIGHTS)
        if op == "feedback":
            cmd.add_argument("ticket")
            cmd.add_argument("result", choices=OUTCOMES)
    return cli


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        if args.operation in ("init", "add"):
            reader = (nullcontext(sys.stdin) if args.input == "-" else
                      Path(args.input).open(encoding="utf-8"))
            with reader as lines:
                if args.operation == "init":
                    rule = Rule(Model.load(args.model), args.policy, args.seed)
                    response = live.create(args.db, stream(lines), args.budget, rule)
                else:
                    response = live.add(args.db, stream(lines))
        elif args.operation == "next":
            response = live.reserve(args.db)
        elif args.operation == "feedback":
            response = live.feedback(args.db, args.ticket, args.result)
        elif args.operation == "explain":
            response = explain(args.db, args.issue)
        elif args.operation == "inspect":
            response = inspect_queue(args.db)
        elif args.operation == "events":
            for event in live.events(args.db):
                print(canonical(event))
            return 0
        else:
            response = live.status(args.db)
    except (OSError, ValueError, sqlite3.Error, RecursionError) as exc:
        print(canonical({"error": str(exc)}), file=sys.stderr)
        return 2
    print(canonical(response))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
