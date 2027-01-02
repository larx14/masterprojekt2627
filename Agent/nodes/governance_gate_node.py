"""
LangGraph node: governance gate.

Runs after the action preparer and before the executor.
Deterministic, no LLM call. Clusters the sampled candidates,
computes the confidence, classifies the risk, checks hard
rules and decides according to the autonomy level.
"""

from datetime import datetime, timezone
from typing import Any, Literal

from langchain_core.runnables import RunnableConfig

from Governance import decision_log, rule_context
from Governance.booking import draft_note
from Governance.chat_format import document_content
from Governance.confidence import score
from Governance.config import get_config
from Governance.fingerprint import INVALID, MISSING, current_dependencies, find_reference, fingerprint
from Governance.sampling import (
    distribution_by_model, sampling_mode, temperature_mode, votes_by_model, votes_by_temperature,
)
from Agent.draft_completion import complete_from_draft
from Governance.labels import EMPLOYEE_CHANGE
from Governance.policy import choose_for_l3, decide
from Governance.risk import classify_risk
from Governance.units import with_unit_factors
from Governance.rules import check_rules,  check_business_rules, describe_hits, invoice_as_billed , get_business_warnings, NO_VIOLATION, split_hits, with_level_limits
from policy.loader import (
    load_rules,
    PolicyConfigurationError,
)



def off_playbook_escalates(rules_cfg: dict, level: str | None) -> bool:
    """rules.escalate_off_playbook: true/false for every level, or a list of
    levels (e.g. [L1, L2]: on L3 the agent solves exceptions itself)."""
    value = rules_cfg.get("escalate_off_playbook", True)
    if isinstance(value, (list, tuple, set)):
        return str(level) in {str(v) for v in value}
    return bool(value)

def changed_by_employee(state: dict[str, Any], step_id: str | None) -> bool:
    """
    The employee wanted the last proposal of this step changed (human_review:
    revise). The new proposal is shown on every level, also if all samples
    agree: only the employee knows whether the change was understood.
    """
    last = state.get("governance") or {}
    if not step_id or last.get("step_id") != step_id:
        return False
    # provide_info: the agent had to ask something about the change first
    return last.get("human_action") == "revise" or (
        last.get("human_action") == "provide_info" and EMPLOYEE_CHANGE in (last.get("rule_hits") or []))


def _mapped_reference(state: dict[str, Any], candidates: list[dict[str, Any]]) -> dict[str, Any] | None:
    """
    The draft ERPNext prepared for this DocType in an earlier step (erp_map),
    e.g. the Purchase Invoice prepared from the Purchase Receipt. The
    fingerprint compares the samples against it (see strip_reference).
    """

    doctype = next(
        ((c.get("args") or {}).get("doctype") for c in candidates if isinstance(c.get("args"), dict)),
        None,
    )
    return find_reference(state.get("step_results"), doctype, current_dependencies(state))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _action(candidate: dict[str, Any], step_id: str | None) -> dict[str, Any]:
    """Shape of prepared_action as the executor expects it."""
    return {
        "step_id": step_id,
        "tool": candidate.get("tool"),
        "args": candidate.get("args", {}),
        "reason": candidate.get("reason", ""),
        "confidence": candidate.get("confidence"),
    }


def governance_gate(
    state: dict[str, Any],
    config: RunnableConfig | None = None,
    cfg: dict[str, Any] | None = None,
) -> dict:
    """
    config: LangGraph RunnableConfig (passed automatically, holds thread_id).
    cfg:    governance configuration (defaults to config.yaml).
    """

    cfg = cfg or get_config()
    thread_id = ((config or {}).get("configurable") or {}).get("thread_id")
    candidates = state.get("candidates") or []

    plan = state.get("plan", [])
    current = state.get("current_step", 0)
    step = plan[current] if isinstance(current, int) and 0 <= current < len(plan) else {}
    step_id = step.get("id")

    if not candidates:
        return {
            "prepared_action": {},
            "status": "governance_error",
            "history": [{
                "event": "governance_error",
                "step_id": step_id,
                "reason": "No candidates to evaluate.",
                "timestamp": _now(),
            }],
        }

    # Fields a sample left out are taken from the ERPNext draft (erp_map),
    # so the executed action is complete (e.g. received_amount of a Payment
    # Entry). Values a sample set itself are kept. See Agent/draft_completion.py.
    reference = _mapped_reference(state, candidates)
    candidates = [complete_from_draft(c, reference) for c in candidates]

    # Conversion factor of every item row: the samples are compared in stock
    # units (25 Kg = 1 Bag, but 25 Kg != 25 Bag).
    candidates = with_unit_factors(candidates, rule_context.get_source().get_doc)

    scored = score(candidates, cfg.get("ignore_fields", []), reference)

    # Booking a draft of this run: nothing was sampled, the confidence of the
    # draft counts (Governance/booking.py).
    draft = candidates[0].get("draft")
    if draft:
        scored = {**scored, "conf_consistency": draft["confidence"], "n": 0, "draft": draft}
    level = state.get("autonomy_level") or cfg["default_autonomy_level"]

    # L3 decides itself: the largest executable variant instead of a
    # question, when some samples report missing information.
    if level == "L3" and (scored["n"] >= int(cfg["sampling"]["n_max"]) or scored["conf_consistency"] >= 1.0):
        scored = choose_for_l3(scored)
    representative = scored["representative"]

    tool_spec = next(
        (t for t in state.get("available_tools", [])
         if isinstance(t, dict) and t.get("name") == representative.get("tool")),
        {"name": representative.get("tool")},
    )

    risk = classify_risk(tool_spec, representative.get("args", {}), cfg)

    """# Data for the hard rules from ERPNext (known supplier, last prices, the
    # document of a submit). Used here only, not written to state["facts"].
    rules_cfg = cfg.get("rules", {})
    ctx = rule_context.build(representative, risk, state, cfg)
    rule_hits = [] if ctx.checked_at_creation else check_rules(ctx.action, risk, ctx.facts, rules_cfg)
    if ctx.error and rules_cfg.get("fail_closed", True):
        rule_hits.append("rule_data_unavailable")""" 

    rules_cfg, _ = with_level_limits(cfg.get("rules", {}), None, level, cfg)
    business_warnings = []

    business_policy_enabled = (
        cfg.get("business_policy_enabled", False)
        and risk != "read"
    )

    if business_policy_enabled:

        try:
            _, business_cfg = with_level_limits({}, load_rules(), level, cfg)

        except PolicyConfigurationError as exc:

            ctx = rule_context.RuleContext(
                action=representative,
                error=str(exc),
            )

            rule_hits = ["business_policy_unavailable"]

        else:

            ctx = rule_context.build(
                representative,
                risk,
                state,
                cfg,
                business_cfg=business_cfg,
            )

            if ctx.error:

                rule_hits = ["business_rule_data_unavailable"]

            else:

                # Legacy rules may have been checked at creation.
                rule_hits = (
                    []
                    if ctx.checked_at_creation
                    else check_rules(
                        ctx.action,
                        risk,
                        ctx.facts,
                        rules_cfg,
                    )
                )

                # Always evaluate dynamic business constraints.
                rule_hits.extend(
                    check_business_rules(
                        action=ctx.action,
                        risk=risk,
                        facts=ctx.facts,
                        cfg=business_cfg,
                        raw_action=representative,
                    )
                )
                # Remove duplicate policy violations.
                rule_hits = list(dict.fromkeys(rule_hits))
                
                business_warnings = get_business_warnings(
                    action=ctx.action,
                    risk=risk,
                    facts=ctx.facts,
                    cfg=business_cfg,
                )


    else:

        # Preserve the existing governance behaviour.
        ctx = rule_context.build(
            representative,
            risk,
            state,
            cfg,
        )

        rule_hits = (
            []
            if ctx.checked_at_creation
            else check_rules(
                ctx.action,
                risk,
                ctx.facts,
                rules_cfg,
            )
        )

        if ctx.error and rules_cfg.get("fail_closed", True):
            rule_hits.append("rule_data_unavailable")

    
    # A step outside the process playbook (own solution for an exception,
    # Planner: off_playbook) is not tried and tested: a human approves it.
    if step.get("off_playbook") and risk != "read" and off_playbook_escalates(rules_cfg, level):
        rule_hits.append("off_playbook")
    if risk != "read" and changed_by_employee(state, step_id):
        rule_hits.append(EMPLOYEE_CHANGE)
    # Violations that do not stop the action on this level (config.yaml rule_modes)
    all_hits = rule_hits
    rule_hits, logged_hits = split_hits(all_hits, level, cfg)
    rule_facts = {**ctx.facts, "rule_data_error": ctx.error}
    decision, reason, threshold = decide(scored, risk, rule_hits, level, cfg)
    # An approval shows the human every violation. If the action runs through,
    # the agent names them in its answer (business_warnings).
    rule_details = describe_hits(
        rule_hits if decision == "blocked" else [*rule_hits, *logged_hits] if rule_hits else [],
        ctx.action, rule_facts, rules_cfg)
    if decision == "auto":
        business_warnings = [*business_warnings, *describe_hits(
            [h for h in logged_hits if h not in NO_VIOLATION], ctx.action, rule_facts, rules_cfg)]
    if logged_hits:
        reason = f"{reason} Logged only: {', '.join(logged_hits)}."
    if draft:
        reason = f"{reason} {draft_note(draft)}"

    # Adaptive sampling: ask the preparer for more candidates.
    if decision == "more_samples":
        return {
            "n_requested": int(cfg["sampling"]["n_max"]) - scored["n"],
            "status": "sampling",
            "history": [{
                "event": "governance_more_samples",
                "step_id": step_id,
                "n": scored["n"],
                "conf_consistency": scored["conf_consistency"],
                "reason": reason,
                "timestamp": _now(),
            }],
        }

    # Supplier invoice does not match (three-way match): the employee
    # decides about the invoice as billed, never about another amount.
    billed_only = "invoice_mismatch" in rule_hits and isinstance(ctx.facts.get("invoice"), dict)
    if billed_only:
        representative = invoice_as_billed(representative, ctx.facts["invoice"])

    chosen = _action(representative, step_id)
    options = [{
        "index": 0, "key": scored["winner_key"], "executable": True,
        "votes": None if draft else f"{scored['clusters'][0]['count']}/{scored['n']}",
        "action": chosen, "missing_info": [],
    }] if billed_only else [
        {
            "index": i,
            "key": c["key"],
            "executable": c["key"] not in (MISSING, INVALID),
            "votes": None if draft else f"{c['count']}/{scored['n']}",
            "action": _action(c["representative"], step_id),
            "missing_info": c["representative"].get("missing_info", []),
        }
        for i, c in enumerate(scored["clusters"][: int(cfg.get("max_options", 3))])
    ]
    # Do not offer executable options for blocked actions.
    if decision == "blocked":
        options = []


    # Fingerprint per sample: which model proposed which variant (dashboard)
    keys = [fingerprint(c, cfg.get("ignore_fields", []), reference) for c in candidates]

    record = decision_log.to_json({
        "process_id": state.get("process_id"),
        "thread_id": thread_id,
        "scenario_id": state.get("scenario_id"),
        "step_id": step_id,
        "tool": representative.get("tool"),
        "risk": risk,
        "autonomy_level": level,
        "trigger": state.get("trigger"),
        # Context for labelling (Governance/label_tool.py), see sql/003
        "instruction": state.get("instruction"),
        "step_description": step.get("description"),
        "n_samples": scored["n"],
        # Booking a draft of this run: no measurement of its own (n_samples 0,
        # no votes, no confidence), the reason names the one of the draft
        "distribution": [] if draft else distribution_by_model(scored["distribution"], candidates, keys),
        # Switch single / ensemble (config.yaml sampling.mode) and which
        # model voted for the winning action, for comparing calibration
        "sampling_mode": sampling_mode(cfg),
        "sample_models": None if draft else votes_by_model(candidates, keys, scored["winner_key"]),
        # Switch fixed / monte_carlo (config.yaml sampling.temperature_mode) and
        # which temperature voted for the winning action, see sql/013
        "temperature_mode": temperature_mode(cfg),
        "sample_temperatures": None if draft else votes_by_temperature(candidates, keys, scored["winner_key"]),
        # In or outside the process playbook (Planner), for the evaluation
        "playbook_fit": state.get("playbook_fit") or None,
        "off_playbook": bool(step.get("off_playbook")),
        "conf_consistency": None if draft else scored["conf_consistency"],
        "conf_verbal": scored["conf_verbal"],
        "threshold": threshold,
        "rule_hits": rule_hits,
        "decision": decision,
        "reason": reason,
        "chosen_action": chosen,
        "final_action": chosen if decision == "auto" else None,
    })

    # The decision itself must not fail because of the log.
    try:
        # The log gets every violation, also those that did not stop the action
        log_id, log_error = decision_log.write({**record, "rule_hits": all_hits}), None
    except Exception as exc:
        log_id, log_error = None, f"{type(exc).__name__}: {exc}"

    missing = representative.get("missing_info", []) if decision == "needs_human" else []

    return {
        "prepared_action": chosen if decision == "auto" else {},
        "governance": {
            **record,
            "log_id": log_id,
            "log_error": log_error,
            "proposal": chosen,
            "winner_key": scored["winner_key"],   # for the label in human_review
            "options": options,
            "step_description": step.get("description"),
            "rule_details": rule_details,
            "logged_hits": logged_hits,
            "rule_data_error": ctx.error,
            "rules_checked_at_creation": ctx.checked_at_creation,
            "business_warnings": business_warnings,
            # For the approval: what is booked and how sure the draft was
            "draft": draft,
            "document": document_content(ctx.document) if draft and ctx.document else None,
        },
        "missing_info": missing,
        "n_requested": 0,
        "status": decision,
        "history": [{"event": "governance_decision", **record,
                     "logged_hits": logged_hits,
                     "log_id": log_id, "log_error": log_error,
                     "rule_data_error": ctx.error,
                     "rules_checked_at_creation": ctx.checked_at_creation,
                     "business_warnings": business_warnings,
                     "timestamp": _now()}],
    }


def replan_on_blocked(state: dict[str, Any], cfg: dict[str, Any] | None = None) -> bool:
    """
    A blocked action (non-overridable business policy, e.g. delivery
    capacity) goes to the Replanner instead of ending the run, on the
    levels in config.yaml replan_on_blocked (default: L3). The Replanner
    looks for a compliant alternative (other delivery day, packaging unit,
    smaller quantity); the policy itself is never bypassed - the new plan
    runs through the Governance gate again. After MAX_REPLANS revisions the
    run ends and a human decides.
    """

    if state.get("status") != "blocked":
        return False
    if cfg is None:
        try:
            from Governance.config import get_config
            cfg = get_config()
        except Exception:
            cfg = {}
    levels = cfg.get("replan_on_blocked", ["L3"])
    if levels is True:
        levels = ["L1", "L2", "L3"]
    level = (state.get("governance") or {}).get("autonomy_level") or state.get("autonomy_level")
    if not levels or level not in levels:
        return False
    from Agent.nodes.replanner_node import MAX_REPLANS
    return int(state.get("replan_count") or 0) < MAX_REPLANS


def route_after_governance(
    state: dict[str, Any]
) -> Literal["sample", "execute", "review", "replan", "stop"]:

    status = state.get("status")

    if status == "sampling":
        return "sample"
    if status == "auto":
        return "execute"
    if status in ("escalate", "needs_human"):
        return "review"
    if replan_on_blocked(state):
        return "replan"
    return "stop"
