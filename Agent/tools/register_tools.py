"""
Tool registry: all executable ERPNext tools of the agent.

    registry = create_tool_registry()
    registry.get_specs()       # specifications for Planner / Preparer / Gate
    registry.get_executors()   # {name: adapter with invoke(args)} for the Executor

Every tool group (read, create, submit, map, buying, mail, agenda,
notes, order) has the same contract: run_x_tool(name, args) -> {"status", "result", "errors"}.
The adapter turns a failed call into an exception, which the Executor
records as a failed step.

ERPNext metadata (DocTypes, required fields, mappings) is in registry.py.
"""

from typing import Any, Callable

from Agent.tools.buying_tools import get_buying_tool_specs, run_buying_tool
from Agent.tools.erp_create import get_create_tool_specs, run_create_tool
from Agent.tools.erp_map import get_map_tool_specs, run_map_tool
from Agent.tools.erp_submit import get_submit_tool_specs, run_submit_tool
from Agent.tools.read_tools import get_read_tool_specs, run_read_tool
from Agent.tools.mail_tools import get_mail_tool_specs, run_mail_tool
from Agent.tools.agenda_tools import get_agenda_tool_specs, run_agenda_tool
from Agent.tools.notes_tools import get_notes_tool_specs, run_notes_tool
from Agent.tools.order_tools import get_order_tool_specs, run_order_tool
from Agent.tools.business_tools import get_business_tool_specs, run_business_tool
from Agent.tools.change_tools import get_change_tool_specs, run_change_tool


class ToolAdapter:
    """Adapts a Python function to the Executor's invoke interface."""

    def __init__(self, handler: Callable[[dict], dict]):
        self.handler = handler

    def invoke(self, args: dict) -> dict:
        return self.handler(args)


class ToolRegistry:
    """Executable tools and their specifications."""

    def __init__(self):
        self._executors: dict[str, ToolAdapter] = {}
        self._specifications: dict[str, dict] = {}

    def register(self, name: str, specification: dict, handler: Callable[[dict], dict]):
        if name in self._executors:
            raise ValueError(f"Tool '{name}' is already registered.")
        if specification.get("name") != name:
            raise ValueError("Tool specification name does not match.")

        self._executors[name] = ToolAdapter(handler)
        self._specifications[name] = specification.copy()

    def get_executors(self) -> dict:
        return self._executors.copy()

    def get_specs(self) -> list[dict]:
        return [spec.copy() for spec in self._specifications.values()]


def _register_group(
    registry: ToolRegistry,
    specifications: list[dict[str, Any]],
    runner: Callable[[str, dict], dict],
) -> None:
    """Register tools that use the shared status/result contract."""

    for spec in specifications:
        name = spec["name"]

        def handler(args: dict, tool_name: str = name) -> dict:
            response = runner(tool_name, args)

            if response.get("status") != "completed":
                errors = response.get("errors") or ["Tool execution failed."]
                raise RuntimeError("; ".join(map(str, errors)))

            result = response.get("result")
            if not isinstance(result, dict):
                raise TypeError("Tool returned an invalid business result.")
            return result

        registry.register(name=name, specification=spec, handler=handler)


def create_tool_registry() -> ToolRegistry:
    """Register all supported ERPNext tools."""

    registry = ToolRegistry()
    _register_group(registry, get_read_tool_specs(), run_read_tool)
    _register_group(registry, get_create_tool_specs(), run_create_tool)
    _register_group(registry, get_submit_tool_specs(), run_submit_tool)
    _register_group(registry, get_map_tool_specs(), run_map_tool)
    # Read-only helpers for purchasing decisions (item, supplier, price,
    # next invoice number / payment reference), see buying_tools.py
    _register_group(registry, get_buying_tool_specs(), run_buying_tool)
    # E-mails, follow-ups (Wiedervorlagen), notes: the agent's own data
    # (risk "read", side_effect "internal" for the writing ones)
    _register_group(registry, get_mail_tool_specs(), run_mail_tool)
    _register_group(registry, get_agenda_tool_specs(), run_agenda_tool)
    _register_group(registry, get_notes_tool_specs(), run_notes_tool)
    # Change an existing Purchase Order (risk "submit")
    _register_group(registry, get_order_tool_specs(), run_order_tool)
    # Overview: production check (recipe, shortages) and situation report
    _register_group(registry, get_business_tool_specs(), run_business_tool)
    # Change / cancel / delete documents
    _register_group(registry, get_change_tool_specs(), run_change_tool)
    return registry
