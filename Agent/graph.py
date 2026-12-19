"""
The LangGraph graph of the agent.

    investigator -> planner -> plan_validator -> condition_evaluator
        -> skip_step (condition false) -> condition_evaluator
        -> event_wait (pauses before goods receipt / invoice)
        -> action_preparer -> governance_gate
             -> action_preparer (more samples)
             -> executor (auto)
             -> human_review (escalate / needs_human) -> executor | action_preparer
             -> replanner (blocked by a business policy, L3: compliant alternative)
        -> executor -> evaluator -> condition_evaluator (next step) | replanner
    replanner -> plan_validator
    every stop -> finalizer -> responder -> END

LLM nodes: investigator (read-only tool loop), planner, action_preparer,
replanner, responder.
Deterministic: validator, conditions, event_wait, gate, executor,
evaluator, finalizer. Pauses (interrupt): event_wait, human_review.

The graph used by the API is built on first use (get_graph), so this
module can be imported without a database (tests build their own graph
with an in-memory checkpointer).
"""

from functools import partial
from pathlib import Path
from typing import Any, Literal

from langgraph.graph import END, START, StateGraph

from Agent.nodes.action_preparer_node import action_preparer
from Agent.nodes.condition_evaluator_node import condition_evaluator
from Agent.nodes.evaluator_node import evaluator
from Agent.nodes.event_wait_node import event_wait, route_after_wait
from Agent.nodes.executor_node import executor
from Agent.nodes.finalizer_node import finalizer
from Agent.nodes.governance_gate_node import governance_gate, route_after_governance
from Agent.nodes.human_review_node import human_review, route_after_review
from Agent.nodes.investigator_node import investigator
from Agent.nodes.plan_validator_node import plan_validator
from Agent.nodes.planner_node import planner
from Agent.nodes.replanner_node import replanner, route_after_replanner
from Agent.nodes.responder_node import responder
from Agent.nodes.skip_step_node import skip_step
from Agent.state import PlanningState
from Agent.tools.register_tools import create_tool_registry


tool_registry = create_tool_registry()


# --------------------------------------------------
# Routing functions
# --------------------------------------------------

def route_after_planner(state: PlanningState) -> Literal["validate", "stop"]:
    return "validate" if state.get("status") == "planned" else "stop"


def route_after_validation(state: PlanningState) -> Literal["conditions", "replan", "stop"]:
    if state.get("plan_valid") is True:
        return "conditions"
    # A revised plan that is invalid gets one more revision.
    if (state.get("replan_count") or 0) > 0 and state.get("status") == "plan_invalid":
        return "replan"
    return "stop"


def route_after_condition(state: PlanningState) -> Literal["prepare", "skip", "stop"]:
    result = state.get("condition_result")
    if result == "true":
        return "prepare"
    if result == "false":
        return "skip"
    return "stop"


def route_after_evaluator(state: PlanningState) -> Literal["next", "replan", "stop"]:
    result = state.get("evaluation_result")
    if result in ("next", "replan"):
        return result
    return "stop"          # "completed" and "stop" both end in the Finalizer


# --------------------------------------------------
# Graph construction
# --------------------------------------------------

def build_planning_graph(checkpointer=None, registry: dict[str, Any] | None = None):
    """
    Build and compile the graph.

    checkpointer: required for pauses (event_wait, human_review).
    registry:     executable tools {name: tool with invoke()}; default:
                  the ERPNext tools. Tests pass mock tools.
    """

    builder = StateGraph(PlanningState)

    executors = registry if registry is not None else tool_registry.get_executors()

    builder.add_node("investigator", partial(investigator, registry=executors))
    builder.add_node("planner", planner)
    builder.add_node("plan_validator", plan_validator)
    builder.add_node("condition_evaluator", condition_evaluator)
    builder.add_node("skip_step", skip_step)
    builder.add_node("event_wait", event_wait)
    builder.add_node("action_preparer", action_preparer)
    builder.add_node("governance_gate", governance_gate)
    builder.add_node("human_review", human_review)
    builder.add_node(
        "executor",
        partial(executor, registry=executors),
    )
    builder.add_node("evaluator", evaluator)
    builder.add_node("replanner", replanner)
    builder.add_node("finalizer", finalizer)
    builder.add_node("responder", responder)

    builder.add_edge(START, "investigator")
    builder.add_edge("investigator", "planner")

    builder.add_conditional_edges("planner", route_after_planner, {
        "validate": "plan_validator",
        "stop": "finalizer",
    })
    builder.add_conditional_edges("plan_validator", route_after_validation, {
        "conditions": "condition_evaluator",
        "replan": "replanner",
        "stop": "finalizer",
    })
    builder.add_conditional_edges("condition_evaluator", route_after_condition, {
        "prepare": "event_wait",
        "skip": "skip_step",
        "stop": "finalizer",
    })
    builder.add_edge("skip_step", "condition_evaluator")

    builder.add_conditional_edges("event_wait", route_after_wait, {
        "prepare": "action_preparer",
        "stop": "finalizer",
    })
    builder.add_edge("action_preparer", "governance_gate")

    builder.add_conditional_edges("governance_gate", route_after_governance, {
        "execute": "executor",
        "review": "human_review",
        "sample": "action_preparer",
        "replan": "replanner",          # blocked on L3: compliant alternative
        "stop": "finalizer",
    })
    builder.add_conditional_edges("human_review", route_after_review, {
        "execute": "executor",
        "prepare": "action_preparer",
        "wait": "event_wait",           # supplier invoice disputed: wait for a corrected one
        "stop": "finalizer",
    })

    builder.add_edge("executor", "evaluator")
    builder.add_conditional_edges("evaluator", route_after_evaluator, {
        "next": "condition_evaluator",
        "replan": "replanner",
        "stop": "finalizer",
    })
    builder.add_conditional_edges("replanner", route_after_replanner, {
        "validate": "plan_validator",
        "stop": "finalizer",
    })

    builder.add_edge("finalizer", "responder")
    builder.add_edge("responder", END)

    return builder.compile(checkpointer=checkpointer)


_graph = None


def get_graph():
    """The graph of the API, with the Postgres checkpointer (built once)."""

    global _graph
    if _graph is None:
        from config.db_connection import get_checkpointer
        _graph = build_planning_graph(checkpointer=get_checkpointer())
    return _graph


if __name__ == "__main__":
    # python -m Agent.graph  -> draws the graph as PNG (needs internet for mermaid.ink)
    output_path = Path("planning_graph_full.png")
    build_planning_graph().get_graph().draw_mermaid_png(output_file_path=str(output_path))
    print(f"Graph saved to: {output_path.resolve()}")
