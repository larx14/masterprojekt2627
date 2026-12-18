"""Start autonomous processes for detected goal deviations."""

import logging

from autonomy import kill_switch, event_queue
from autonomy.monitor import StockFinding, scan_inventory
from Governance.config import get_config
from services.process_service import ProcessService
from services.trigger_context import build_trigger_context
from services.activity_service import ActivityService


logger = logging.getLogger(__name__)


def goal_description(finding: StockFinding) -> str:
    """Describe the initial goal deviation."""

    return (
        f"Company: {finding.company}\n"
        f"Item: {finding.item_code}\n"
        f"Stock unit: {finding.stock_uom}\n"
        f"Finding: {finding.kind}\n"
        f"Actual stock: {finding.actual_qty}\n"
        f"Outstanding orders: {finding.ordered_qty}\n"
        f"Inventory position: {finding.inventory_position}\n"
        f"Daily consumption: {finding.per_day}\n"
        f"Safety stock: {finding.safety_stock}\n"
        f"Reorder point: {finding.reorder_point}\n"
        f"Reason: {finding.reason}"
    )


def goal_instruction(finding: StockFinding) -> str:
    """Build a stable instruction for a stock availability goal."""

    return (
        f"Investigate the material availability of "
        f"{finding.item_code} at company {finding.company}. "
        "An inventory goal deviation was detected. "
        "First use erp_inventory_goal to verify the current "
        "stock and forecast situation. "
        "If requires_action is false, report that no "
        "intervention is necessary and do not write documents. "
        "If relevant information is unavailable, stop and "
        "escalate. "
        "Consider existing purchase orders, expected delivery "
        "dates, supplier options, prices and packaging units. "
        "Determine an appropriate solution that preserves "
        "material availability while respecting all business "
        "and governance constraints. "
        "Do not create a duplicate order. "
        "Take appropriate action or escalate if no compliant "
        "solution is available."
    )


def queue_finding(
    finding: StockFinding,
    *,
    autonomy_level: str = "L1",
) -> str:
    """Create or recover a goal process and queue its initial event."""

    claim = ProcessService.create_goal_process(
        process_name=(
            f"Material availability: {finding.item_code}"
        ),
        goal_key=finding.goal_key,
        description=goal_description(finding),
        autonomy_level=autonomy_level,
    )

    context = build_trigger_context(
        "goal",
        event_type="goal_deviation",
        event_id=f"goal-process:{claim.process_id}",
        channel="inventory_monitor",
    )

    result = event_queue.enqueue_event(
        process_id=claim.process_id,
        message=goal_instruction(finding),
        trigger_context=context,
    )

    if result.created:
        return "queued"

    return "already_open"

def resolve_healthy_goal(
    company: str,
    item_code: str,
) -> str | None:
    """Resolve an existing goal after verified recovery."""

    from services.agent_service import AgentService

    goal_key = f"stock:{company}:{item_code}"

    process_id = ProcessService.get_open_goal_process(
        goal_key
    )

    if process_id is None:

        return None

    process_id = str(process_id)

    waiting = ActivityService.get(
        process_id
    ).get("waiting")

    if not ActivityService.try_start(
        process_id,
        "Checking goal completion.",
    ):

        return "still_open"

    try:

        if not AgentService.has_completed_run(
            process_id
        ):

            waiting = AgentService.pending_wait(
                process_id
            )

            return "still_open"

        waiting = None

        if ProcessService.resolve_goal_process(
            process_id
        ):

            return "resolved"

        return "still_open"

    finally:

        ActivityService.finish(
            process_id,
            waiting,
        )



def run_goal_monitor(
    company: str,
    item_codes: list[str],
    *,
    autonomy_level: str = "L1",
) -> dict[str, str]:
    """Detect goal deviations and initiate autonomous processes."""

    if autonomy_level not in ("L1", "L2", "L3"):

        raise ValueError("Invalid autonomy level.")

    if kill_switch.is_stopped():

        return {
            "skipped": "emergency stop active"
        }

    if get_config().get("business_policy_enabled") is not True:

        return {
            "skipped": "business policies are disabled"
        }

    result = scan_inventory(
        company=company,
        item_codes=item_codes,
    )

    outcomes = {}

    for item_code, error in result.errors.items():

        logger.error(
            "Goal monitoring failed for %s: %s",
            item_code,
            error,
        )

        outcomes[item_code] = f"error: {error}"

    for finding in result.findings:

        if kill_switch.is_stopped():
            break

        if finding.item_code in result.errors:
            continue

        try:

            outcomes[finding.item_code] = queue_finding(
                finding,
                autonomy_level=autonomy_level,
            )

        except Exception as exc:

            logger.exception(
                "Goal process creation failed for %s.",
                finding.item_code,
            )

            outcomes[finding.item_code] = (
                f"error: {type(exc).__name__}: {exc}"
            )

        # Only resolve goals for successfully checked items
    # without any current inventory deviation.

    affected_items = {
        finding.item_code
        for finding in result.findings
    }

    healthy_items = (
        set(item_codes)
        - affected_items
        - set(result.errors)
    )

    for item_code in sorted(healthy_items):

        if kill_switch.is_stopped():
            break

        try:

            outcome = resolve_healthy_goal(
                company,
                item_code,
            )

            if outcome is not None:

                outcomes[item_code] = outcome

        except Exception as exc:

            logger.exception(
                "Goal resolution failed for %s.",
                item_code,
            )

            outcomes[item_code] = (
                f"error: {type(exc).__name__}: {exc}"
            )

    return outcomes

   # return outcomes




