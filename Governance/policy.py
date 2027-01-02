"""
Decide what happens with a scored action.

Decisions:
- auto          execute without a human
- more_samples  disagreement, sample more candidates first
- escalate      a human must approve, select or correct
- needs_human   required information is missing
- blocked       a non-overridable business policy prevents execution

Autonomy levels:
- L1 assisted:   every write action needs approval
- L2 calibrated: risk-based confidence thresholds + hard rules
- L3 autonomous: only hard rules escalate (and payments, if
                 config.yaml payment.escalate_on_l3 is set). Rules that
                 rule_modes sets to "log" do not reach this function: the
                 gate only records them (Governance/rules.py split_hits). Uncertainty
                 never escalates: on disagreement the agent takes the
                 largest executable variant (choose_for_l3). Only if no
                 sample produced an executable action, it has to ask.
"""

from typing import Any

from Governance.config import AUTONOMY_LEVELS
from Governance.fingerprint import INVALID, MISSING
from Governance.rules import has_blocking_rule_hit


def choose_for_l3(scored: dict[str, Any]) -> dict[str, Any]:
    """
    L3 decides itself: if most samples report missing information or are
    invalid, but some samples produced an executable action, the largest
    executable variant wins. The returned scored dict describes this
    variant (winner_key, representative, conf_consistency), so the hard
    rules are checked on the action that will run, and the log shows
    how many samples supported it.
    """

    if scored["winner_key"] not in (MISSING, INVALID):
        return scored

    executable = [c for c in scored["clusters"] if c["key"] not in (MISSING, INVALID)]
    if not executable:
        return scored                      # nothing to execute: must ask

    best = executable[0]                   # clusters are ranked by size
    return {
        **scored,
        "winner_key": best["key"],
        "representative": best["representative"],
        "conf_consistency": best["count"] / scored["n"],
        "tie": len(executable) > 1 and executable[1]["count"] == best["count"],
        "l3_choice": True,
    }




"""def decide(
    scored: dict[str, Any],
    risk: str,
    rule_hits: list[str],
    level: str,
    cfg: dict[str, Any]
) -> tuple[str, str, float | None]:

   # Return (decision, reason, threshold).
    

    if level not in AUTONOMY_LEVELS:
        raise ValueError(f"Unknown autonomy level '{level}'.")

    threshold = cfg["thresholds"][risk] if level == "L2" else None
    conf = scored["conf_consistency"]
    n = scored["n"]
    n_max = int(cfg["sampling"]["n_max"])

    # 1. Read-only actions are always allowed.
    if risk == "read":
        return "auto", "Read-only action.", threshold

    # 2. Adaptive sampling: disagreement -> sample more first.
    #    Done on every level so calibration data is comparable.
    if conf < 1.0 and n < n_max:
        return (
            "more_samples",
            f"{scored['n_clusters']} variants in {n} samples.",
            threshold,
        )

    # 3. Content-related special cases. On L3 only if no sample produced an
    #    executable action at all (see choose_for_l3).
    if scored["winner_key"] == MISSING:
        return "needs_human", "Most samples report missing information.", threshold

    if scored["winner_key"] == INVALID:
        return "escalate", "Most samples produced no valid action.", threshold

    # 4. Hard rules apply on every level.
    if rule_hits:
        return "escalate", f"Hard rules triggered: {', '.join(rule_hits)}.", threshold

    # 5. Autonomy level.
    if level == "L1":
        return "escalate", "L1: every write action requires approval.", threshold

    if level == "L3":
        if risk == "payment" and (cfg.get("payment") or {}).get("escalate_on_l3"):
            return (
                "escalate",
                "L3: payments need approval until the payment checks are implemented.",
                threshold,
            )
        if scored.get("l3_choice") or conf < 1.0:
            return (
                "auto",
                f"L3: own decision for the largest executable variant ({conf:.2f} of the samples).",
                threshold,
            )
        return "auto", "L3: autonomous execution.", threshold

    if scored["tie"]:
        return "escalate", "Tie between the two largest variants.", threshold

    if conf >= threshold:
        return "auto", f"Confidence {conf:.2f} >= threshold {threshold:.2f} ({risk}).", threshold

    return "escalate", f"Confidence {conf:.2f} < threshold {threshold:.2f} ({risk}).", threshold
"""

def decide(
    scored: dict[str, Any],
    risk: str,
    rule_hits: list[str],
    level: str,
    cfg: dict[str, Any]
) -> tuple[str, str, float | None]:
    """
    Return (decision, reason, threshold).

    Non-overridable business constraints prevent execution
    independently of confidence and autonomy level.

    scored["draft"]: booking a draft of this run (Governance/booking.py). The
    confidence is the one of the draft, there are no samples to add.
    """

    if level not in AUTONOMY_LEVELS:
        raise ValueError(f"Unknown autonomy level '{level}'.")

    threshold = cfg["thresholds"][risk] if level == "L2" else None
    conf = scored["conf_consistency"]
    n = scored["n"]
    n_max = int(cfg["sampling"]["n_max"])
    draft = scored.get("draft")

    # 1. Read-only actions are always allowed.
    if risk == "read":
        return "auto", "Read-only action.", threshold

    # 4. Non-overridable business constraints.
    if has_blocking_rule_hit(rule_hits, level, cfg):
         return (
              "blocked",
              f"Business constraints violated: {', '.join(rule_hits)}.",
             threshold,
          )

    # 2. Adaptive sampling: disagreement -> sample more first.
    # Done on every level so calibration data is comparable.
    if conf < 1.0 and n < n_max and not draft:
        return (
            "more_samples",
            f"{scored['n_clusters']} variants in {n} samples.",
            threshold,
        )

    # 3. Content-related special cases.
    if scored["winner_key"] == MISSING:
        return (
            "needs_human",
            "Most samples report missing information.",
            threshold,
        )

    if scored["winner_key"] == INVALID:
        return (
            "escalate",
            "Most samples produced no valid action.",
            threshold,
        )

   

    # 5. Rules requiring human approval.
    if rule_hits:
        return (
            "escalate",
            f"Approval rules triggered: {', '.join(rule_hits)}.",
            threshold,
        )

    # 6. Autonomy level.
    if level == "L1":
        return (
            "escalate",
            "L1: every write action requires approval.",
            threshold,
        )

    if level == "L3":
        if risk == "payment" and (
            cfg.get("payment") or {}
        ).get("escalate_on_l3"):
            return (
                "escalate",
                "L3: payments require human approval.",
                threshold,
            )

        if scored.get("l3_choice") or (conf < 1.0 and not draft):
            return (
                "auto",
                "L3: own decision for the largest executable "
                f"variant ({conf:.2f} of the samples).",
                threshold,
            )

        return "auto", "L3: autonomous execution.", threshold

    if scored["tie"]:
        return (
            "escalate",
            "Tie between the two largest variants.",
            threshold,
        )

    # A human saw and approved the content. Payments are always asked.
    if draft and draft["approved"] and risk != "payment":
        return "auto", "The draft was approved by a human.", threshold

    if conf >= threshold:
        return (
            "auto",
            f"Confidence {conf:.2f} >= threshold "
            f"{threshold:.2f} ({risk}).",
            threshold,
        )

    return (
        "escalate",
        f"Confidence {conf:.2f} < threshold "
        f"{threshold:.2f} ({risk}).",
        threshold,
    )