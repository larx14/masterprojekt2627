
"""
Define structured models for planning and conditional execution.
"""

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


class Condition(BaseModel):
    """
    Compare one field from a previous step result
    with an expected value.
    """

    source_step: str = Field(                                       # This indicates which step the current step depends upon 
        description="ID of the step providing the result"
    )

    field: str = Field(                                                 #What exactly it depends upon 
        description="Field in the source step's result object"      
    )

    operator: Literal["eq", "ne"] = Field(
        description="Comparison operator"
    )

    value: Any = Field(
        description="Expected value for the comparison"
    )


class ExecutionCondition(BaseModel):
    """
    Combine conditions using AND and OR.

    All entries in 'all' must be true.
    At least one entry in 'any' must be true.

    When both groups exist, both must be satisfied.
    Empty groups do not impose a restriction.

    EXAMPLE: 'create_sales_order' should only be exceuted if ((the correct customer was created) OR (the correct customer already existed) AND (the corrrect item was selected)) 
    """

    all: list[Condition] = Field(default_factory=list)
    any: list[Condition] = Field(default_factory=list)

    @model_validator(mode="after")                      #@model_validator is a Pydatnic function  
    def require_conditions(self):
        if not self.all and not self.any:
            raise ValueError(
                "An execution condition must contain "
                "at least one comparison."
            )
        return self


class PlanStep(BaseModel):
    """
    Represent one step in a business process plan.
    """

    id: str = Field(
        description="Unique identifier of the step"
    )

    tool: str = Field(
        description="Exact name of the tool to execute"
    )

    description: str = Field(
        description="Business objective of the step"
    )

    depends_on: list[str] = Field(
        default_factory=list,
        description="IDs of prerequisite steps"
    )

    execution_condition: ExecutionCondition | None = Field(                     # Here the execution condition is applied 
        default=None,
        description=(
            "Structured condition evaluated before execution. "
            "Use null for unconditional steps."
        )
    )

    reason: str = Field(
        description="Justification for including this step"
    )

    speech: str | None = Field(
        default=None,
        description=(
            "One short sentence for the employee in the chat language, "
            "what the agent does now, e.g. 'Ich lege die Bestellung an.'"
        )
    )

    stage: str | None = Field(
        default=None,
        description=(
            "ID of the process playbook stage this step belongs to "
            "(e.g. 'order'), or null"
        )
    )

    off_playbook: bool = Field(
        default=False,
        description=(
            "true if this step is NOT what the process playbook prescribes "
            "(an own solution for an exception), false otherwise"
        )
    )


class Plan(BaseModel):
    """
    Represent the business goal and its execution plan.
    """

    goal: str = Field(
        description="Intended final business state"
    )

    steps: list[PlanStep] = Field(default_factory=list)

    missing_info: list[str] = Field(default_factory=list)

    abort_reason: str = ""

    playbook_fit: Literal["standard", "deviation", "none"] = Field(
        default="standard",
        description=(
            "standard: the plan follows the process playbook; deviation: the "
            "situation does not fit the playbook and the plan contains own "
            "steps (mark them off_playbook); none: no playbook applies "
            "(e.g. a question or a task outside the playbooks)"
        )
    )

    deviation_reason: str = Field(
        default="",
        description="If playbook_fit is deviation: why the playbook does not fit (one sentence)."
    )


class Situation(BaseModel):
    """
    The picture of the situation the Investigator found (Lagebild).
    """

    summary: str = Field(description="Two or three sentences: what is going on.")
    findings: list[str] = Field(
        default_factory=list,
        description="Facts that were checked with tools, each with its source "
                    "(e.g. 'Mail 12: supplier delivers only 300 of 500 kg')."
    )
    open_questions: list[str] = Field(
        default_factory=list,
        description="What is still unclear and could not be looked up."
    )
    is_exception: bool = Field(
        default=False,
        description="true if the situation is not a standard case of the playbook."
    )
    options: list[str] = Field(
        default_factory=list,
        description="Possible ways to handle an exception (only facts-based options)."
    )


class InvestigationStep(BaseModel):
    """
    One step of the Investigator: call a read-only tool, or finish.
    """

    thought: str = Field(description="Short: what you want to find out next and why.")
    action: Literal["tool", "finish"]
    tool: str | None = Field(default=None, description="Tool name if action is tool.")
    args: dict[str, Any] = Field(default_factory=dict, description="Arguments if action is tool.")
    situation: Situation | None = Field(default=None, description="The result if action is finish.")


class PreparedAction(BaseModel):
    """
    Represent arguments prepared for one tool invocation.
    """

    tool: str
    args: dict[str, Any] = Field(default_factory=dict)
    missing_info: list[str] = Field(default_factory=list)
    reason: str
    confidence: float = Field(ge=0.0, le=1.0)
