"""Offline-only commands. Production queue commands never import this package."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from .build import REPORTS, pretty, run
from .verify import verify
from .challenge import CHALLENGE, write as write_challenge
from .aliases import ALIASES, write as write_aliases


def exploratory(path):
    reproduced = write_challenge(path)
    if reproduced != json.loads(CHALLENGE.read_text(encoding="utf-8")):
        raise ValueError("Exploratory checks differ from the reference")
    return {"challenge_reproduced": True, "output": str(path)}


def exclusions(path):
    restored = write_aliases(path)
    if restored != json.loads(ALIASES.read_text(encoding="utf-8")):
        raise ValueError("Alternate exclusion checks differ from the reference")
    return {"aliases_reproduced": True, "aliases_output": str(path)}


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python3 -m benchmarks")
    options = parser.add_subparsers(dest="command", required=True)
    check = options.add_parser("verify", help="重新构造排程，核对逐次事件和汇总")
    check.add_argument("--all-orders", action="store_true", help="检查全部 32 个顺序")
    check.add_argument("--dir", type=Path, default=REPORTS)
    reproduce = options.add_parser("reproduce", help="从公开表重新拟合、校准、回放并逐项比较")
    reproduce.add_argument("--out", type=Path, required=True)
    challenge = options.add_parser("challenge", help="单独复算事后对照与异常口径")
    challenge.add_argument("--out", type=Path, required=True)
    aliases = options.add_parser("aliases", help="排除与开发集同项目名的仓库并重新比较")
    aliases.add_argument("--out", type=Path, required=True)
    render = options.add_parser("render", help="生成一份可独立打开的离线回放")
    render.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "verify":
            result = verify(args.dir, all_orders=args.all_orders)
        elif args.command == "challenge":
            result = exploratory(args.out)
        elif args.command == "aliases":
            result = exclusions(args.out)
        elif args.command == "render":
            from .render import write
            write(args.out)
            result = {"html": str(args.out)}
        else:
            if (args.out/"challenge.json").exists() or (args.out/"aliases.json").exists():
                raise ValueError("Use a new output folder")
            restored = run(args.out, refit=True)
            reference = json.loads((REPORTS/"summary.json").read_text(encoding="utf-8"))
            if restored != reference:
                raise ValueError("Results differ from the reference report")
            print("Recomputing the separately reported exploratory checks…", file=sys.stderr, flush=True)
            result = {"reproduced": True, **exploratory(args.out/"challenge.json")}
            print("Excluding projects with a matching normalized name…", file=sys.stderr, flush=True)
            result.update(exclusions(args.out/"aliases.json"))
            result.update(verify(args.out))
    except (OSError, ValueError, ArithmeticError, KeyError, TypeError, IndexError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(pretty(result), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
