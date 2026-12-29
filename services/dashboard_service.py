"""
Data for the dashboard of the chat page (GET /dashboard, GET /dashboard/process/{id}).

Reads public.process_list, public.decision_log, public.process_documents,
public.inbound_invoices and public.chat_messages (read only) and the live
state of every chat (ActivityService). Aggregation in Python: the tables
are small, and the logic stays testable without a database.

    DashboardService.overview(days=30, level=None)   KPIs, processes, charts
                             tests=True              only the test cases T01, T02 ...
                                                     (Governance/scenario.py)
    DashboardService.process_detail(process_id)      one process: decisions,
                                                     documents, invoices, log
"""

import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from config import clock
from config.business_time import column, select_list
from config.db_connection import db
from Governance.scenario import split_name


DECISION_FIELDS = (
    "id", "created_at", "process_id", "step_id", "tool", "risk", "autonomy_level",
    "n_samples", "conf_consistency", "threshold", "rule_hits", "decision", "reason",
    "chosen_action", "human_action", "corrected", "correct", "step_description",
    "sampling_mode", "sample_models", "distribution", "conf_verbal",
    "final_action",
)
SPECIAL_KEYS = {"MISSING": "missing", "INVALID": "invalid"}   # Governance/fingerprint.py
MAX_VARIANTS = 6
ESCALATED = ("escalate", "needs_human")


# ------------------------------------------------------------ helpers

def _json(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:                  # chat_messages: timestamp without time zone
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat()
    return str(value)


def _table_exists(name: str) -> bool:
    rows = db.execute("SELECT to_regclass(%s) IS NOT NULL", (name,)) or []
    return bool(rows and rows[0][0])


def _rows(query: str, params: tuple = (), table: str | None = None) -> list[tuple]:
    if table and not _table_exists(table):
        return []
    return db.execute(query, params or None) or []


def _decision(row: tuple, with_variants: bool = False) -> dict[str, Any]:
    d = dict(zip(DECISION_FIELDS, row))
    for key in ("id", "process_id"):
        d[key] = str(d[key]) if d.get(key) is not None else None
    d["created_at"] = _iso(d["created_at"])
    for key in ("rule_hits", "chosen_action", "final_action", "sample_models"):
        d[key] = _json(d.get(key))
    d["sampling_mode"] = d.get("sampling_mode") or "single"
    distribution = _json(d.pop("distribution", None))
    if with_variants:
        d["variants"] = _variants(distribution, d.get("autonomy_level"), d.get("n_samples"))
    return d


# ------------------------------------------------------------ variants

def _flatten(value: Any, prefix: str = "") -> dict[str, Any]:
    """{"data": {"items": [{"qty": 20}]}} -> {"data.items[0].qty": 20}"""

    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key in sorted(value):
            out.update(_flatten(value[key], f"{prefix}.{key}" if prefix else str(key)))
        return out
    if isinstance(value, list) and value and any(isinstance(v, (dict, list)) for v in value):
        out = {}
        for i, item in enumerate(value):
            out.update(_flatten(item, f"{prefix}[{i}]"))
        return out
    return {prefix or "value": value}


def _variants(distribution: Any, level: str | None, n_samples: Any) -> list[dict[str, Any]]:
    """
    All variants of a decision (decision_log.distribution) for the dashboard:
    share, which model proposed it, fields of the action and the fields
    in which it differs from the chosen variant.

    Chosen = the largest variant; on L3 the largest executable one
    (same rule as Governance/policy.py choose_for_l3).
    """

    if not isinstance(distribution, list) or not distribution:
        return []

    n = sum(int(e.get("count") or 0) for e in distribution if isinstance(e, dict)) or int(n_samples or 0) or 1
    variants = []
    for entry in distribution:
        if not isinstance(entry, dict):
            continue
        key = entry.get("key")
        kind = SPECIAL_KEYS.get(key, "action")
        parsed = _json(key) if kind == "action" else None
        tool, fields = None, {}
        if isinstance(parsed, dict):
            tool = parsed.get("tool")
            fields = _flatten(parsed.get("args") or {})
        variants.append({
            "count": int(entry.get("count") or 0),
            "share": round(int(entry.get("count") or 0) / n, 3),
            "kind": kind,
            "tool": tool,
            "models": entry.get("models") if isinstance(entry.get("models"), dict) else None,
            "fields": {k: v for k, v in fields.items()},
            "chosen": False,
            "diff": [],
        })

    if not variants:
        return []

    chosen = variants[0]
    if level == "L3" and chosen["kind"] != "action":
        chosen = next((v for v in variants if v["kind"] == "action"), chosen)
    chosen["chosen"] = True

    for v in variants:
        if v is chosen or v["kind"] != "action":
            continue
        names = sorted(set(v["fields"]) | set(chosen["fields"]))
        v["diff"] = [k for k in names if v["fields"].get(k, "∅") != chosen["fields"].get(k, "∅")]

    return variants[:MAX_VARIANTS]


def _action_summary(action: Any) -> str:
    """'erp_create Purchase Order · RM-001 × 20 · Rhineland Mill GmbH'"""

    if not isinstance(action, dict):
        return ""
    args = action.get("args") or {}
    data = args.get("data") if isinstance(args.get("data"), dict) else args
    parts = [action.get("tool") or "", args.get("doctype") or args.get("name") or ""]
    items = data.get("items") if isinstance(data, dict) else None
    if isinstance(items, list) and items:
        first = items[0] if isinstance(items[0], dict) else {}
        text = f"{first.get('item_code', '')} × {first.get('qty', '')}"
        parts.append(text + (f" (+{len(items) - 1})" if len(items) > 1 else ""))
    for key in ("supplier", "party", "name"):
        if isinstance(data, dict) and data.get(key) and key != "name":
            parts.append(str(data[key]))
            break
    if args.get("name") and args.get("doctype"):
        parts.append(str(args["name"]))
    return " · ".join(p for p in parts if p)


def calibration_bins(decisions: list[dict[str, Any]], bins: int = 5) -> list[dict[str, Any]]:
    """Accuracy per confidence bin (labelled decisions only): the calibration curve."""

    width = 1 / bins
    result = []
    for i in range(bins):
        low, high = i * width, (i + 1) * width
        inside = [d for d in decisions
                  if d.get("correct") is not None and isinstance(d.get("conf_consistency"), (int, float))
                  and (low <= d["conf_consistency"] < high or (i == bins - 1 and d["conf_consistency"] >= high))]
        result.append({
            "bin": f"{low:.1f}–{high:.1f}",
            "n": len(inside),
            "confidence": round(sum(d["conf_consistency"] for d in inside) / len(inside), 3) if inside else None,
            "accuracy": round(sum(1 for d in inside if d["correct"]) / len(inside), 3) if inside else None,
        })
    return result


def calibration_curve(records: list[dict[str, Any]], key: str, field: str = "conf_consistency",
                      threshold: float | None = None) -> dict[str, Any]:
    """
    One panel of the calibration card: the same numbers as Governance/plot.py
    (consistency at its exact values, self-assessment in tenth bins), with a
    95 % interval (low, high) per point.
    """

    from Governance.calibration import auroc, binning_for, bins_for, brier, ece, wilson

    labelled = [d for d in records if d.get("correct") is not None
                and isinstance(d.get(field), (int, float))]
    rounded = lambda v: round(v, 3) if v is not None else None
    points = []
    for b in bins_for(labelled, field):
        low, high = wilson(b["accuracy"], b["count"])
        points.append({"confidence": rounded(b["mean_confidence"]), "accuracy": rounded(b["accuracy"]),
                       "n": b["count"], "low": rounded(low), "high": rounded(high)})
    return {
        "key": key,
        "n": len(labelled),
        "accuracy": _rate(sum(1 for d in labelled if d["correct"]), len(labelled)),
        "ece": rounded(ece(labelled, field, binning=binning_for(field))),
        "brier": rounded(brier(labelled, field)),
        "auroc": rounded(auroc(labelled, field)),
        "threshold": threshold if threshold is not None and 0 < threshold <= 1 else None,
        "points": points,
    }


def calibration_views(writes: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """The views of the calibration card: all decisions, per risk class, per sampling mode."""

    from Governance.config import get_config

    thresholds = get_config()["thresholds"]
    return {
        "all": [calibration_curve(writes, "conf_consistency"),
                calibration_curve(writes, "conf_verbal", "conf_verbal")],
        "risk": [calibration_curve([d for d in writes if d.get("risk") == risk], risk,
                                   threshold=thresholds.get(risk))
                 for risk in ("draft", "submit", "payment")],
        "mode": [calibration_curve([d for d in writes if d.get("sampling_mode") == mode], mode)
                 for mode in ("single", "ensemble")],
    }


def correction_view(writes: list[dict[str, Any]]) -> dict[str, Any]:
    """
    The card "Correction Rate": the same numbers as python -m Governance.report
    (definition there), in total and per autonomy level. writes: newest first.
    """

    from Governance.report import corrected_fields, corrections

    return {
        "all": corrections(writes),
        "by_level": {lvl: corrections([d for d in writes if d.get("autonomy_level") == lvl]) for lvl in LEVELS},
        "fields": corrected_fields(writes[::-1]),            # needs the order they were made in
    }


# ------------------------------------------------------------ analysis (tab "Auswertung")
# RQ1: Is the confidence a reliable indicator of correctness?
# RQ2: How do the autonomy levels affect success and human intervention?

LEVELS = ("L1", "L2", "L3")
DOCTYPE_ORDER = ("Material Request", "Purchase Order", "Purchase Receipt", "Purchase Invoice", "Payment Entry")


def escalation_reason(d: dict[str, Any]) -> str | None:
    """Why the human had to step in (from decision, rule hits and reason of Governance/policy.py)."""

    if d.get("decision") == "needs_human":
        return "missing_info"
    if d.get("decision") != "escalate":
        return None
    reason = d.get("reason") or ""
    if d.get("rule_hits") == ["employee_change"]:
        return "employee_change"
    if d.get("rule_hits"):
        return "hard_rule"
    if reason.startswith("L1"):
        return "level_l1"
    if "payment" in reason.lower():
        return "payment"
    if reason.startswith("Tie"):
        return "tie"
    if reason.startswith("Confidence"):
        return "low_confidence"
    if "no valid action" in reason:
        return "invalid"
    return "other"


def _doctype(d: dict[str, Any]) -> str:
    action = d.get("chosen_action")
    args = action.get("args") if isinstance(action, dict) else None
    return (args or {}).get("doctype") or d.get("tool") or "?"


def _metrics(records: list[dict[str, Any]]) -> dict[str, Any]:
    from Governance.calibration import auroc, brier, ece

    labelled = [d for d in records if d.get("correct") is not None
                and isinstance(d.get("conf_consistency"), (int, float))]
    rounded = lambda v: round(v, 3) if v is not None else None
    return {
        "decisions": len(records),
        "labelled": len(labelled),
        "accuracy": _rate(sum(1 for d in labelled if d["correct"]), len(labelled)),
        "avg_confidence": _avg([d.get("conf_consistency") for d in records]),
        "ece": rounded(ece(labelled, binning="value")),
        "brier": rounded(brier(labelled)),
        "auroc": rounded(auroc(labelled)),
    }


def _avg(values: list[Any]) -> float | None:
    nums = [v for v in values if isinstance(v, (int, float)) and not isinstance(v, bool)]
    return round(sum(nums) / len(nums), 3) if nums else None


def _models_agree(d: dict[str, Any]) -> bool | None:
    """Ensemble: did every model mostly propose the chosen variant?"""

    models = d.get("sample_models")
    if d.get("sampling_mode") != "ensemble" or not isinstance(models, dict) or len(models) < 2:
        return None
    return all((m.get("winner") or 0) * 2 > (m.get("samples") or 0)
               for m in models.values() if isinstance(m, dict) and m.get("samples"))


def analysis(writes: list[dict[str, Any]]) -> dict[str, Any]:
    labelled = [d for d in writes if d.get("correct") is not None
                and isinstance(d.get("conf_consistency"), (int, float))]

    # RQ1 ----------------------------------------------------------
    hist = []
    for i in range(5):
        low, high = i / 5, (i + 1) / 5
        inside = [d for d in writes if isinstance(d.get("conf_consistency"), (int, float))
                  and (low <= d["conf_consistency"] < high or (i == 4 and d["conf_consistency"] >= high))]
        hist.append({
            "bin": f"{low:.1f}–{high:.1f}",
            "correct": sum(1 for d in inside if d.get("correct") is True),
            "wrong": sum(1 for d in inside if d.get("correct") is False),
            "unlabelled": sum(1 for d in inside if d.get("correct") is None),
        })

    # If every decision >= t ran automatically: how many would run, how many of them wrong?
    thresholds = []
    for i in range(11):
        t = i / 10
        covered = [d for d in labelled if d["conf_consistency"] >= t - 1e-9]
        thresholds.append({
            "threshold": t,
            "coverage": _rate(len(covered), len(labelled)),
            "error": _rate(sum(1 for d in covered if not d["correct"]), len(covered)),
        })

    agreement = {}
    for key, flag in (("agree", True), ("disagree", False)):
        group = [d for d in writes if _models_agree(d) is flag]
        group_labelled = [d for d in group if d.get("correct") is not None]
        agreement[key] = {
            "decisions": len(group),
            "labelled": len(group_labelled),
            "accuracy": _rate(sum(1 for d in group_labelled if d["correct"]), len(group_labelled)),
            "avg_confidence": _avg([d.get("conf_consistency") for d in group]),
            "escalated": sum(1 for d in group if d.get("decision") in ESCALATED),
        }

    # RQ2 ----------------------------------------------------------
    by_level = {}
    for lvl in LEVELS:
        own = [d for d in writes if d.get("autonomy_level") == lvl]
        own_labelled = [d for d in own if d.get("correct") is not None]
        auto = [d for d in own if d.get("decision") == "auto"]
        # Without the drafts a human judged when they were booked (Governance/booking.py)
        auto_labelled = [d for d in auto if d.get("correct") is not None and not d.get("human_action")]
        escalated = [d for d in own if d.get("decision") in ESCALATED]
        procs = {d.get("process_id") for d in own}
        procs_with_human = {d.get("process_id") for d in escalated}
        by_level[lvl] = {
            "decisions": len(own),
            "processes": len(procs),
            "auto_rate": _rate(len(auto), len(own)),
            "escalated": len(escalated),
            "interventions_per_process": round(len(escalated) / len(procs), 2) if procs else None,
            "processes_with_intervention": _rate(len(procs_with_human), len(procs)),
            "accuracy": _rate(sum(1 for d in own_labelled if d["correct"]), len(own_labelled)),
            "labelled": len(own_labelled),
            "auto_wrong": sum(1 for d in auto_labelled if not d["correct"]),
            "auto_error_rate": _rate(sum(1 for d in auto_labelled if not d["correct"]), len(auto_labelled)),
            "avg_confidence": _avg([d.get("conf_consistency") for d in own]),
        }

    reasons = Counter(r for r in (escalation_reason(d) for d in writes) if r)
    human = Counter((d.get("human_action") or "open") for d in writes if d.get("decision") in ESCALATED)

    steps: dict[str, Counter] = {}
    for d in writes:
        steps.setdefault(_doctype(d), Counter())[
            "auto" if d.get("decision") == "auto" else d.get("decision") or "?"] += 1
    order = {name: i for i, name in enumerate(DOCTYPE_ORDER)}
    by_step = [{"doctype": k, **dict(v)} for k, v in sorted(steps.items(), key=lambda kv: (order.get(kv[0], 99), kv[0]))]

    by_risk = {risk: dict(Counter(d.get("decision") for d in writes if (d.get("risk") or "?") == risk))
               for risk in sorted({d.get("risk") or "?" for d in writes})}

    return {
        "metrics": {
            "all": _metrics(writes),
            "single": _metrics([d for d in writes if d.get("sampling_mode") == "single"]),
            "ensemble": _metrics([d for d in writes if d.get("sampling_mode") == "ensemble"]),
        },
        "confidence_hist": hist,
        "thresholds": thresholds,
        "agreement": agreement,
        "by_level": by_level,
        "escalation_reasons": dict(reasons.most_common()),
        "human_actions": dict(human.most_common()),
        "by_step": by_step,
        "by_risk": by_risk,
    }


def _rate(part: int, total: int) -> float | None:
    return round(part / total, 3) if total else None


def _origin(row: tuple) -> dict[str, str]:
    """origin + started_by (agent / human / request / unknown) of a process row."""
    from services.process_service import started_by
    origin = (row[6] if len(row) > 6 else None) or "unknown"
    return {"origin": origin, "started_by": started_by(origin)}


def _state(process_id: str) -> str:
    from services.agent_service import AgentService
    try:
        activity = AgentService.activity(process_id)
    except Exception:
        return "unknown"
    waiting = activity.get("waiting") or {}
    if activity.get("running"):
        return "running"
    if waiting.get("auto") == "email":
        return "waiting_email"
    if waiting:
        return "waiting_user"
    return "idle"


# ------------------------------------------------------------ service

class DashboardService:

    @staticmethod
    def overview(days: int = 30, level: str | None = None, tests: bool = False) -> dict[str, Any]:
        # period in business time (simulated clock); mails arrive in real time
        since = clock.now() - timedelta(days=max(1, days))
        real_since = clock.real_now() - timedelta(days=max(1, days))

        processes = [{
            "id": str(r[0]), "name": r[1], "description": r[2],
            "status": (r[3] or "INACTIVE").upper(), "created_at": _iso(r[4]),
            "autonomy_level": r[5] or "L1", **_origin(r),
        } for r in _rows(
            f"SELECT id, name, description, status, {column('process_list')}, autonomy_level, origin "
            "FROM public.process_list ORDER BY created_at DESC")]
        if level:
            processes = [p for p in processes if p["autonomy_level"] == level]
        if tests:
            processes = [p for p in processes if (split_name(p["name"])[0] or "").startswith("T")]
        ids = {p["id"] for p in processes}

        decisions = [d for d in (_decision(r) for r in _rows(
            f"SELECT {select_list(DECISION_FIELDS, 'decision_log')} FROM public.decision_log "
            f"WHERE {column('decision_log')} >= %s {'AND scenario_id LIKE %s ' if tests else ''}"
            "ORDER BY created_at DESC LIMIT 5000", (since, "T%") if tests else (since,)))
            if not level or d.get("autonomy_level") == level]

        documents = defaultdict(list)
        for process_id, doctype, docname, created in _rows(
                f"SELECT process_id, doctype, docname, {column('process_documents')} "
                "FROM public.process_documents ORDER BY created_at", table="public.process_documents"):
            documents[str(process_id)].append({"doctype": doctype, "docname": docname,
                                               "created_at": _iso(created)})

        last_message = {str(pid): {"at": _iso(at), "role": role, "content": (content or "")[:160]}
                        for pid, at, role, content in _rows(
                            f"SELECT DISTINCT ON (process_id) process_id, {column('chat_messages')}, role, content "
                            "FROM public.chat_messages ORDER BY process_id, created_at DESC, id DESC")}

        invoices = Counter(r[0] for r in _rows(
            "SELECT status FROM public.inbound_invoices WHERE received_at >= %s"
            + (" AND process_id::text = ANY(%s)" if tests else ""),
            (real_since, list(ids)) if tests else (real_since,),
            table="public.inbound_invoices"))

        # per process
        by_process = defaultdict(list)
        for d in decisions:
            by_process[d.get("process_id")].append(d)

        for p in processes:
            own = [d for d in by_process.get(p["id"], []) if d.get("risk") != "read"]
            confs = [d["conf_consistency"] for d in own if isinstance(d.get("conf_consistency"), (int, float))]
            p.update(
                state=_state(p["id"]),
                decisions=len(own),
                auto=sum(1 for d in own if d.get("decision") == "auto"),
                escalated=sum(1 for d in own if d.get("decision") in ESCALATED),
                avg_confidence=round(sum(confs) / len(confs), 3) if confs else None,
                documents=documents.get(p["id"], []),
                last_message=last_message.get(p["id"]),
                last_activity=max(filter(None, [
                    (last_message.get(p["id"]) or {}).get("at"),
                    own[0]["created_at"] if own else None, p["created_at"]]), default=None),
            )

        writes = [d for d in decisions if d.get("risk") != "read"]
        labelled = [d for d in writes if d.get("correct") is not None]
        confs = [d["conf_consistency"] for d in writes if isinstance(d.get("conf_consistency"), (int, float))]

        per_day = Counter((d["created_at"] or "")[:10] for d in writes)
        day_list = [(since + timedelta(days=i + 1)).date().isoformat() for i in range(max(1, days))]

        states = Counter(p["state"] for p in processes)
        return {
            "filters": {"days": days, "level": level, "tests": tests},
            "kpis": {
                "processes": len(processes),
                "active": sum(1 for p in processes if p["status"] == "ACTIVE"),
                "running": states.get("running", 0),
                "waiting_user": states.get("waiting_user", 0),
                "waiting_email": states.get("waiting_email", 0),
                "decisions": len(writes),
                "auto_rate": _rate(sum(1 for d in writes if d.get("decision") == "auto"), len(writes)),
                "escalation_rate": _rate(sum(1 for d in writes if d.get("decision") in ESCALATED), len(writes)),
                "avg_confidence": round(sum(confs) / len(confs), 3) if confs else None,
                "accuracy": _rate(sum(1 for d in labelled if d["correct"]), len(labelled)),
                "labelled": len(labelled),
                "documents": sum(len(v) for k, v in documents.items() if k in ids),
                "invoices": dict(invoices),
            },
            "charts": {
                "decisions_per_day": [{"day": day, "n": per_day.get(day, 0)} for day in day_list],
                "by_decision": dict(Counter(d.get("decision") or "?" for d in writes)),
                "by_risk": dict(Counter(d.get("risk") or "?" for d in writes)),
                "by_level": {lvl: dict(Counter(d.get("decision") for d in writes
                                               if d.get("autonomy_level") == lvl))
                             for lvl in ("L1", "L2", "L3")},
                "rule_hits": dict(Counter(hit for d in writes for hit in (d.get("rule_hits") or []))),
                "calibration": {mode: calibration_bins([d for d in writes if d["sampling_mode"] == mode])
                                for mode in ("single", "ensemble")},
                "calibration_views": calibration_views(writes),
                "corrections": correction_view(writes),
            },
            "analysis": analysis(writes),
            "processes": processes,
            "recent_decisions": [{**d, "summary": _action_summary(d.get("chosen_action"))}
                                 for d in writes[:30]],
        }

    @staticmethod
    def process_detail(process_id: str) -> dict[str, Any] | None:
        from services.log_service import LogService

        rows = _rows(f"SELECT id, name, description, status, {column('process_list')}, autonomy_level, "
                     "origin FROM public.process_list WHERE id = %s", (process_id,))
        if not rows:
            return None
        r = rows[0]
        process = {"id": str(r[0]), "name": r[1], "description": r[2],
                   "status": (r[3] or "INACTIVE").upper(), "created_at": _iso(r[4]),
                   "autonomy_level": r[5] or "L1", **_origin(r), "state": _state(process_id)}

        decisions = [_decision(r, with_variants=True) for r in _rows(
            f"SELECT {select_list(DECISION_FIELDS, 'decision_log')} FROM public.decision_log "
            "WHERE process_id = %s ORDER BY created_at", (process_id,))]
        for d in decisions:
            d["summary"] = _action_summary(d.get("chosen_action"))

        documents = [{"doctype": dt, "docname": dn, "created_at": _iso(at)} for dt, dn, at in _rows(
            f"SELECT doctype, docname, {column('process_documents')} FROM public.process_documents "
            "WHERE process_id = %s ORDER BY created_at", (process_id,), table="public.process_documents")]

        invoices = [{"received_at": _iso(at), "sender": s, "status": st, "invoice": _json(inv), "error": err}
                    for at, s, st, inv, err in _rows(
                        "SELECT received_at, sender, status, invoice, error FROM public.inbound_invoices "
                        "WHERE process_id = %s ORDER BY received_at", (process_id,),
                        table="public.inbound_invoices")]

        # E-mails of the process: incoming, drafts and sent ones (sql/006)
        mails = [{"id": str(i), "direction": d, "at": _iso(at), "sender": s, "recipient": r,
                  "subject": subj, "body": body, "status": st}
                 for i, d, at, s, r, subj, body, st in _rows(
                     "SELECT id, direction, received_at, sender, recipient, subject, body, status "
                     "FROM public.mail_messages WHERE process_id = %s AND status <> 'ignored' "
                     "ORDER BY received_at", (process_id,), table="public.mail_messages")]

        messages = (_rows("SELECT count(*) FROM public.chat_messages WHERE process_id = %s",
                          (process_id,)) or [(0,)])[0][0]

        try:
            log = LogService.get_log(process_id)["lines"]
        except Exception:
            log = []

        writes = [d for d in decisions if d.get("risk") != "read"]
        confs = [d["conf_consistency"] for d in writes if isinstance(d.get("conf_consistency"), (int, float))]
        return {
            "process": process,
            "kpis": {
                "decisions": len(writes),
                "auto": sum(1 for d in writes if d.get("decision") == "auto"),
                "escalated": sum(1 for d in writes if d.get("decision") in ESCALATED),
                "avg_confidence": round(sum(confs) / len(confs), 3) if confs else None,
                "documents": len(documents),
                "messages": messages,
            },
            "decisions": decisions,
            "documents": documents,
            "invoices": invoices,
            "mails": mails,
            "log": log,
        }
