"""Read-only explanations of decisions and the source of repeat reservations."""
from __future__ import annotations

from typing import Optional
from .live import _config, _cursor, _option, _transaction
from .profile import contrast
from .schema import Evidence, key, parse


def inspect_queue(path):
    with _transaction(path, write=False) as db:
        _config(db)
        return contrast(Evidence.read(parse(row[0])) for row in db.execute("SELECT evidence FROM candidates"))


def _choice(db, rule, issue):
    row = db.execute("SELECT * FROM pools WHERE issue=?", (issue,)).fetchone()
    if row is None:
        raise ValueError("Unknown issue")
    cursor = _cursor(row)
    if cursor.solved:
        return None, {"issue": issue, "reason": "retired", "explanation": "已有一份通过，余下候选不再消耗额度。"}
    if cursor.attempted >= row["n"]:
        return None, {"issue": issue, "reason": "drained", "explanation": "本题没有未验证的候选。"}
    active = db.execute("SELECT * FROM candidates WHERE issue=? AND position=?",
                        (issue, cursor.attempted)).fetchone()
    choice = rule.head(cursor, _option(active))
    info = choice.describe()
    info.pop("evidence")
    info["errors_before"] = cursor.attempted - cursor.failed
    if rule.policy == "shared":
        info["viable_mass_before_checks"] = round(cursor.initial, 8)
        info["viable_mass_now"] = round(cursor.viable, 8)
    return choice, info


def _comparison(p, leader, runner):
    if runner is None:
        return "one", "只剩这一题可请求验证。"
    if leader.phase < runner.phase:
        return "earlier_round", "先让请求次数更少的问题获得一次验证，再开始下一轮。"
    if p == "random":
        return "draw", "按种子打乱候选顺序，跳过已通过的问题。"
    if p in ("round-random", "round-ranked"):
        return "round_tie", "两题的请求次数相同，按固定种子的题间顺序选定。"
    if leader.priority == runner.priority:
        return "score_tie", "两题优先值相等，由固定种子打破平局。"
    return "higher", {
        "frontier": "本轮剩余问题中，这一份初始得分最高。",
        "static": "优先选择初始得分最高的候选，不调整同题失败的影响。",
        "discount": "按同题失败次数打固定折扣后，这一份的优先值更高。",
        "shared": "按各题已有失败更新后，这一份的优先值更高。",
    }[p]


def explain(path, issue: Optional[str] = None):
    """Preview without charging. If a ticket is pending, its identity takes precedence."""
    with _transaction(path, write=False) as db:
        cfg, rule = _config(db)
        meta = {"policy": rule.policy, "remaining": cfg["budget"]-cfg["issued"]}
        pending = db.execute("SELECT request FROM tickets WHERE result IS NULL").fetchone()
        active, details = None, {}
        if issue is not None:
            active, details = _choice(db, rule, key(issue, "issue"))
            if active is None:
                return {**meta, **details}
        if pending:
            req = parse(pending[0])
            same = issue is None or req["issue"] == issue
            return {
                **meta, "reason": "pending" if same else "waiting",
                "explanation": ("上次预留的票还没结算，再次 next 会返回同一张票，额度不变。" if same
                                else "先结算另一题的未结票，随后才能发新票。"),
                "reserved": req, **({"asked": details} if details else {}),
            }
        if not meta["remaining"]:
            return {**meta, "reason": "budget_exhausted", "explanation": "本批额度已用完。"}
        heads = [row[0] for row in db.execute("""
            SELECT issue FROM pools WHERE phase IS NOT NULL
            ORDER BY phase,negative_priority,tie,issue LIMIT 2
        """)]
        if not heads:
            return {**meta, "reason": "no_candidates", "explanation": "所有题已通过或已用完候选。"}
        leader, pick = _choice(db, rule, heads[0])
        if issue is not None and issue != heads[0]:
            runner, other = active, details
        elif len(heads) > 1:
            runner, other = _choice(db, rule, heads[1])
        else:
            runner, other = None, None
        reason, message = _comparison(rule.policy, leader, runner)
        return {
            **meta, "reason": reason, "explanation": message,
            "within_issue": ("题内按固定种子打乱。" if rule.policy in ("round-random", "random")
                             else "同一题先送验初始得分较高的候选，平分时按固定种子选取。"),
            "selected": pick, "compared_with": other,
        }
