"""
Shared pytest setup. The test suite runs without ERPNext, Supabase
and DeepSeek:

- hard-rule data (Governance/rule_context.py): an empty static source;
  tests that need rule data set their own StaticSource
- decision log, process documents, invoice inbox, e-mails, follow-ups,
  notes: in-memory backends instead of the Supabase tables
- the Investigator is off (INVESTIGATOR=off), except in its own tests

Live tests against the real systems are in Tests/manual (run by hand).
"""

import os


from datetime import datetime, timezone
from unittest.mock import Mock

import pytest

from autonomy import kill_switch

# The test suite does not depend on the switch in Governance/config.yaml
# (Tests/test_sampling_modes.py tests "ensemble" explicitly).
os.environ["SAMPLING_MODE"] = "single"
# Same for the temperature switch (Tests/test_temperature_modes.py tests
# "monte_carlo" explicitly).
os.environ["TEMPERATURE_MODE"] = "fixed"
# The graph tests mock Planner & Co.; the Investigator (an extra LLM loop)
# is tested on its own (Tests/test_investigator.py).
os.environ["INVESTIGATOR"] = "off"

from Governance import decision_log, rule_context
from Mail import invoice_inbox, mail_store
from autonomy import agenda
from services import agent_notes, portal_service, process_documents, warehouse_service


@pytest.fixture(autouse=True)
def _empty_caches():
    from services.cache import clear_all
    clear_all()
    yield
    clear_all()


@pytest.fixture(autouse=True)
def _no_erpnext_for_rule_data():
    old = rule_context.get_source()
    rule_context.set_source(rule_context.StaticSource())
    yield
    rule_context.set_source(old)


@pytest.fixture(autouse=True)
def _decision_log_in_memory():
    old = decision_log.get_backend()
    decision_log.set_backend(decision_log.MemoryBackend())
    yield
    decision_log.set_backend(old)


@pytest.fixture(autouse=True)
def _process_documents_in_memory():
    old = process_documents.get_backend()
    process_documents.set_backend(process_documents.MemoryBackend())
    yield
    process_documents.set_backend(old)


@pytest.fixture(autouse=True)
def _invoice_inbox_in_memory():
    old = invoice_inbox.get_backend()
    invoice_inbox.set_backend(invoice_inbox.MemoryBackend())
    yield
    invoice_inbox.set_backend(old)


@pytest.fixture(autouse=True)
def _agent_data_in_memory():
    """E-mails, follow-ups and notes of the agent (sql/006) in memory."""
    old = (mail_store.get_backend(), agenda.get_backend(), agent_notes.get_backend(),
           portal_service.get_backend())
    portal_service.set_backend(portal_service.MemoryBackend())
    old_reports = portal_service.get_report_backend()
    old_warehouse = warehouse_service.get_backend()
    warehouse_service.set_backend(warehouse_service.MemoryBackend())
    portal_service.set_report_backend(portal_service.ReportMemoryBackend())
    mail_store.set_backend(mail_store.MemoryBackend())
    agenda.set_backend(agenda.MemoryBackend())
    agent_notes.set_backend(agent_notes.MemoryBackend())
    yield
    mail_store.set_backend(old[0])
    agenda.set_backend(old[1])
    agent_notes.set_backend(old[2])
    portal_service.set_backend(old[3])
    portal_service.set_report_backend(old_reports)
    warehouse_service.set_backend(old_warehouse)

@pytest.fixture(autouse=True)
def mock_agent_control(
    monkeypatch,
    request,
):

    if request.node.path.name.endswith("_live.py"):
        return

    database = Mock()

    database.execute.return_value = [
        (
            False,
            "Unit test",
            datetime.now(timezone.utc),
        )
    ]

    monkeypatch.setattr(
        kill_switch,
        "db",
        database,
    )


@pytest.fixture(autouse=True)
def _real_clock(monkeypatch):
    """Tests never read the simulated clock from the database (SIM_CLOCK in .env)."""
    monkeypatch.setenv("SIM_CLOCK", "off")


@pytest.fixture(autouse=True)
def _no_business_time_column(monkeypatch):
    """Tests never ask the database for business_at (sql/016): SELECTs keep created_at."""
    from config import business_time
    monkeypatch.setattr(business_time, "has_column", lambda table: False)

import pytest


@pytest.fixture
def legacy_workflow_config(monkeypatch, request):
    """Isolate legacy workflow tests from dynamic business policies."""

    from Governance import config as governance_config

    from Agent.nodes import (
        executor_node,
        governance_gate_node,
    )

    original_get_config = governance_config.get_config

    def get_test_config(*args, **kwargs):

        cfg = original_get_config(*args, **kwargs)

        cfg["business_policy_enabled"] = False

        return cfg

    monkeypatch.setattr(
        governance_config,
        "get_config",
        get_test_config,
    )

    monkeypatch.setattr(
        executor_node,
        "get_config",
        get_test_config,
    )

    monkeypatch.setattr(
        governance_gate_node,
        "get_config",
        get_test_config,
    )

    # Also handle direct imports in the requesting test module.
    if (
        getattr(request.module, "get_config", None)
        is original_get_config
    ):

        monkeypatch.setattr(
            request.module,
            "get_config",
            get_test_config,
        )