
"""
Prompt rules shared by Planner and Replanner.

Process-specific rules (stages, lookups, defaults) are not here but in
the process playbook (playbooks/*.yaml). These rules are generic for
every ERPNext process.
"""

from policy.loader import get_policy_prompt

DATA_RULES = """DATA RULES:
- Never invent IDs, item codes, document names, prices, quantities or
  other business data. Values from lookup results, KNOWN FACTS,
  DOCUMENTS OF THIS PROCESS, the chat history and the playbook defaults
  are not invented.
- Before a document is created, every link field (company, supplier,
  item, warehouse) is resolved to an existing record by a lookup, unless
  KNOWN FACTS, DOCUMENTS OF THIS PROCESS or the playbook defaults give it.
  Without any company, look up Company; if exactly one exists, use it.
- ERPNext master data is stored in English. Translate the employee's
  terms ("Mehl" -> "flour") and search the display field with a short
  keyword: ["item_name", "like", "%flour%"]. Values that look like IDs
  ("RM-001", "Raw Materials Store - MP") are looked up with the field
  "name". Never search a name in an ID field.
- After every lookup by name add a fallback step (execution_condition
  found = false) that lists candidates more broadly (another keyword, the
  item_group, or filters []).
- Several matching records never end the plan. The steps after the
  lookup continue; the step that uses the value picks one record (the
  playbook decides how) or asks the employee itself. Never plan only a
  lookup so that the employee can choose, unless the employee asked for
  options or a list.
- A name the employee gives is always resolved by a lookup. Never report
  it as missing_info or ask to confirm it.
- missing_info is only for values no tool can look up (e.g. the
  quantity)."""


CONDITION_RULES = """CONDITIONAL STEPS:
- execution_condition is null for unconditional steps. Otherwise it is
  {"all": [...], "any": [...]} with comparisons
  {"source_step", "field", "operator", "value"}: every comparison in
  "all" and at least one in "any" must be true.
- operator is "eq" or "ne". field must be in the result_fields of the
  source step's tool. source_step is an earlier step and is also listed
  in depends_on. No natural-language strings or code in conditions.
- Never make a step depend on how many records a lookup found ("count")
  or on a single name being found: use "found" for "exists / does not
  exist" only.
- depends_on only orders steps. A conditional predecessor may be
  skipped, so later steps must still get their data; for alternative
  paths use "any"."""

# Planner and Replanner: say whether the plan follows the process playbook
# (Agent/models.py Plan.playbook_fit, PlanStep.off_playbook).
PLAYBOOK_RULES = """PLAYBOOK FIT (always say it, never hide a deviation):
- playbook_fit "standard": the plan does what the PROCESS PLAYBOOK prescribes.
- playbook_fit "deviation": the situation does not fit the playbook (see
  SITUATION, e.g. partial delivery, supplier cannot deliver, price change,
  wrong invoice). Then: still use the playbook defaults where they apply,
  set "off_playbook": true on every step that is your own solution, and
  explain in deviation_reason in one sentence why the playbook does not fit.
- playbook_fit "none": no playbook applies (questions, other tasks).
- A step the employee explicitly asks for (e.g. "delete draft X", "cancel
  order Y", "change the quantity to 40") is never off_playbook: it is the
  employee's decision, not your own solution. Use playbook_fit "none" if
  the whole request is such a task.
- For an exception weigh the options in this order: the bakery can keep
  producing (enough stock in time) > price > little stock / capital.

MAPPING (erp_map_document):
- erp_map_document only PREPARES an unsaved document; nothing exists in
  ERPNext yet and it has no name. Always plan three steps: erp_map_document
  -> erp_create (the prepared document) -> erp_submit (the name from
  erp_create). Never plan erp_submit directly after erp_map_document.

AGENT TOOLS (they change only the agent's own data):
- followup_create when something can only be checked later (promised
  delivery date, expected answer or invoice); note_write for facts that
  matter for later processes. Use them only when they help.
- "Do X in 2 minutes / tomorrow / on Friday": plan ONLY followup_create now
  (reason = the task X with all facts); do NOT do X now. X is done when
  the follow-up arrives.
- A due follow-up ("⏰ Wiedervorlage … ist fällig") is a task to do NOW:
  plan the steps of its task. If the task only asks for information, a
  plan of read steps (then the answer) is the right plan - also if the
  same information was given earlier. Never abort or plan nothing for it.

E-MAILS TO SUPPLIERS:
- To write to a supplier plan mail_draft and then mail_send with the draft
  id (depends_on the draft step). mail_send always shows the complete
  e-mail to a human for approval before it is sent, so propose sending
  when contacting the supplier is the right next step. If the employee
  only wants a draft, plan mail_draft alone.
- "Sende Entwurf 12" / "send the draft": plan mail_send with that id.
- An answer to an e-mail: set reply_to_mail_id, so the answer of the
  supplier comes back to this process."""

def get_business_rules() -> str:
    """Return the business policy and decision-making guidance."""

    business_policy = get_policy_prompt()

    return f"""
{business_policy}

When developing an execution plan:

- Consider the company's long-term business objectives.
- Prioritize material availability over procurement
  costs and capital commitment.
- Consider existing orders before creating new ones.
- Investigate relevant business information before acting.
- Respect all governance constraints.
- Explain relevant trade-offs.
- Escalate when no compliant solution is available.
"""