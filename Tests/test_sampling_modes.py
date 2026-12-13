"""
Switch of the confidence measurement (Governance/config.yaml sampling.mode):
single = n samples from one model, ensemble = samples from several models
in turn. Mocked models, no API calls.

Start: python -m pytest Tests/test_sampling_modes.py
"""

from copy import deepcopy

import pytest

from Agent.models import PreparedAction
from Agent.nodes import action_preparer_node
from Agent.nodes.action_preparer_node import action_preparer
from Agent.nodes.governance_gate_node import governance_gate
from Governance import decision_log
from Governance.config import get_config
from Governance.sampling import distribution_by_model, model_spec, plan_models, votes_by_model
from config import llm_connection
from config.llm_connection import ModelConfigError, get_chat_model, structured_method

from Tests.test_waiting import TOOLS


@pytest.fixture(autouse=True)
def _mode_from_config(monkeypatch):
    # conftest sets SAMPLING_MODE=single for all other tests
    monkeypatch.delenv("SAMPLING_MODE", raising=False)


def _cfg(mode="ensemble", ensemble=("deepseek", "openai", "anthropic")):
    cfg = deepcopy(get_config())
    cfg["sampling"].update(mode=mode, ensemble=list(ensemble), single_model="deepseek")
    return cfg


# ------------------------------------------------------------ plan

def test_single_mode_uses_one_model():
    assert plan_models(_cfg("single"), start=0, n=5) == ["deepseek"] * 5


def test_ensemble_rotates_and_continues_when_more_samples_are_needed():
    cfg = _cfg()
    assert plan_models(cfg, 0, 5) == ["deepseek", "openai", "anthropic", "deepseek", "openai"]
    assert plan_models(cfg, 5, 5) == ["anthropic", "deepseek", "openai", "anthropic", "deepseek"]


def test_config_errors():
    with pytest.raises(ValueError):
        plan_models(_cfg(mode="random"), 0, 1)
    with pytest.raises(ValueError):
        model_spec(_cfg(), "gpt-99")
    assert model_spec(get_config(), "anthropic")["provider"] == "anthropic"


def test_providers(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    cfg = get_config()
    assert type(get_chat_model(model_spec(cfg, "openai"))).__name__ == "ChatOpenAI"
    assert type(get_chat_model(model_spec(cfg, "anthropic"))).__name__ == "ChatAnthropic"
    assert structured_method(model_spec(cfg, "anthropic")) == "function_calling"
    # supports_temperature: false -> no temperature parameter is sent
    assert get_chat_model(model_spec(cfg, "anthropic"), 0.7).temperature is None
    assert get_chat_model(model_spec(cfg, "openai"), 0.7).temperature == 0.7
    monkeypatch.delenv("OPENAI_API_KEY")
    with pytest.raises(ModelConfigError, match="OPENAI_API_KEY"):
        get_chat_model(model_spec(cfg, "openai"))


def test_votes_by_model():
    candidates = [{"model": "deepseek"}, {"model": "openai"}, {"model": "deepseek"}]
    assert votes_by_model(candidates, ["A", "B", "A"], "A") == {
        "deepseek": {"samples": 2, "winner": 2}, "openai": {"samples": 1, "winner": 0}}


# ------------------------------------------------------------ preparer + gate

class _Model:
    """A mocked model: every sample gives the same Material Request, with its quantity."""

    def __init__(self, qty, calls):
        self.qty, self.calls = qty, calls

    def with_structured_output(self, *a, **k):
        self.calls.append(k.get("method"))
        return self

    def batch(self, prompts, return_exceptions=False):
        action = PreparedAction(tool="erp_create", reason="t", confidence=0.9, args={
            "doctype": "Material Request",
            "data": {"company": "Masterprojekt", "items": [{"item_code": "RM-001", "qty": self.qty}]}})
        return [{"parsed": action, "raw": None, "parsing_error": None} for _ in prompts]


STATE = {
    "instruction": "Beschaffe 10 kg Mehl", "goal": "Buy flour", "available_tools": TOOLS,
    "plan_valid": True, "current_step": 0, "autonomy_level": "L2", "step_results": {},
    "plan": [{"id": "s1", "tool": "erp_create", "description": "Create the Material Request",
              "depends_on": [], "execution_condition": None, "status": "pending"}],
}


@pytest.fixture
def ensemble(monkeypatch):
    cfg = _cfg()
    calls = []
    monkeypatch.setattr(action_preparer_node, "get_config", lambda: cfg)
    # DeepSeek and OpenAI agree on 10 kg, Anthropic says 12 kg
    monkeypatch.setattr(action_preparer_node, "get_deepseek", lambda temperature=0: _Model(10, calls))
    monkeypatch.setattr(action_preparer_node, "get_chat_model",
                        lambda spec, temperature=0: _Model(12 if spec["provider"] == "anthropic" else 10, calls))
    import Agent.nodes.governance_gate_node as gate_node
    monkeypatch.setattr(gate_node, "get_config", lambda: cfg)
    return cfg, calls


def test_ensemble_samples_are_tagged_and_logged(ensemble):
    cfg, calls = ensemble
    prepared = action_preparer(deepcopy(STATE))
    candidates = prepared["candidates"]

    assert [c["model"] for c in candidates] == ["deepseek", "openai", "anthropic", "deepseek", "openai"]
    assert calls == ["json_mode", "json_mode", "function_calling"]     # Anthropic: tool calling
    assert prepared["history"][0]["models"] == [c["model"] for c in candidates]

    # disagreement -> the gate asks for 5 more; the rotation continues
    state = {**deepcopy(STATE), **prepared}
    state.update(governance_gate(state))
    assert state["status"] == "sampling" and state["n_requested"] == 5
    state.update(action_preparer(state))
    assert [c["model"] for c in state["candidates"]][5:] == [
        "anthropic", "deepseek", "openai", "anthropic", "deepseek"]

    gated = governance_gate(state)
    record = decision_log.get_backend().records[gated["governance"]["log_id"]]
    assert gated["governance"]["conf_consistency"] == 0.7               # 7 of 10 agree
    assert record["sampling_mode"] == "ensemble"
    assert record["sample_models"] == {
        "deepseek": {"samples": 4, "winner": 4},
        "openai": {"samples": 3, "winner": 3},
        "anthropic": {"samples": 3, "winner": 0},                      # the outlier
    }
    # per variant: which model proposed it (dashboard)
    assert record["distribution"][0]["models"] == {"deepseek": 4, "openai": 3}
    assert record["distribution"][1]["models"] == {"anthropic": 3}


def test_missing_api_key_only_invalidates_that_model(monkeypatch):
    cfg = _cfg()
    monkeypatch.setattr(action_preparer_node, "get_config", lambda: cfg)
    monkeypatch.setattr(action_preparer_node, "get_deepseek", lambda temperature=0: _Model(10, []))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(action_preparer_node, "get_chat_model",
                        lambda spec, temperature=0: llm_connection.get_chat_model(spec, temperature)
                        if spec["provider"] == "openai" else _Model(10, []))

    candidates = action_preparer(deepcopy(STATE))["candidates"]
    openai = [c for c in candidates if c["model"] == "openai"]
    assert openai and all(not c["valid"] for c in openai)
    assert all(c["valid"] for c in candidates if c["model"] != "openai")


def test_decision_log_without_migration_005():
    class Db:
        def __init__(self):
            self.calls = []

        def execute(self, query, params):
            self.calls.append(query)
            if "sampling_mode" in query:
                raise RuntimeError('column "sampling_mode" of relation "decision_log" does not exist')
            return [("id-1",)]

    backend, db = decision_log.PostgresBackend(), Db()
    backend._db = lambda: db
    assert backend.write({"step_id": "s1", "sampling_mode": "single", "sample_models": {}}) == "id-1"
    assert len(db.calls) == 2 and "sampling_mode" not in db.calls[1]


def test_distribution_by_model():
    candidates = [{"model": "deepseek"}, {"model": "anthropic"}, {"model": "anthropic"}, {}]
    distribution = [{"key": "A", "count": 3}, {"key": "B", "count": 1}]
    assert distribution_by_model(distribution, candidates, ["A", "A", "A", "B"]) == [
        {"key": "A", "count": 3, "models": {"deepseek": 1, "anthropic": 2}},
        {"key": "B", "count": 1, "models": {"unknown": 1}},
    ]
