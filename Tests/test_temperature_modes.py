"""
Switch of the sample temperature (Governance/config.yaml sampling.temperature_mode):
fixed = every sample with sampling.temperature, monte_carlo = one temperature
per sample (Monte Carlo Temperature, Cecere et al. 2025). Plus the Mistral
entry of the model catalog. Mocked models, no API calls.

Start: python -m pytest Tests/test_temperature_modes.py
"""

from copy import deepcopy

import pytest

from Agent.models import PreparedAction
from Agent.nodes import action_preparer_node
from Agent.nodes.action_preparer_node import action_preparer
from Agent.nodes.governance_gate_node import governance_gate
from Governance import decision_log
from Governance.config import get_config
from Governance.sampling import model_spec, plan_temperatures, temperature_mode, votes_by_temperature
from config.llm_connection import get_chat_model, structured_method

from Tests.test_waiting import TOOLS

MC = [0.1, 0.325, 0.55, 0.775, 1.0]


@pytest.fixture(autouse=True)
def _modes_from_config(monkeypatch):
    # conftest sets TEMPERATURE_MODE=fixed and SAMPLING_MODE=single for all other tests
    monkeypatch.delenv("TEMPERATURE_MODE", raising=False)
    monkeypatch.delenv("SAMPLING_MODE", raising=False)


def _cfg(temperature_mode="monte_carlo", mode="single", ensemble=("deepseek", "anthropic")):
    cfg = deepcopy(get_config())
    cfg["sampling"].update(temperature_mode=temperature_mode, temperature=0.7,
                           monte_carlo_temperatures=list(MC),
                           mode=mode, single_model="deepseek", ensemble=list(ensemble))
    return cfg


# ------------------------------------------------------------ plan

def test_fixed_gives_every_sample_the_same_temperature():
    assert plan_temperatures(_cfg("fixed"), 0, 5) == [0.7] * 5


def test_monte_carlo_gives_each_sample_its_own_temperature():
    cfg = _cfg("monte_carlo")
    assert plan_temperatures(cfg, 0, 5) == MC
    assert plan_temperatures(cfg, 5, 5) == MC                    # samples 6-10 repeat the five values
    assert plan_temperatures(cfg, 0, 10) == MC + MC


def test_a_single_sample_stays_at_zero():
    assert plan_temperatures(_cfg("monte_carlo"), 0, 1) == [0.0]
    assert plan_temperatures(_cfg("fixed"), 0, 1) == [0.0]


def test_switch_names_and_environment(monkeypatch):
    assert temperature_mode(_cfg("Monte-Carlo")) == "monte_carlo"
    assert temperature_mode({"sampling": {}}) == "fixed"          # default: as before
    monkeypatch.setenv("TEMPERATURE_MODE", "fixed")
    assert temperature_mode(_cfg("monte_carlo")) == "fixed"       # the environment wins
    monkeypatch.setenv("TEMPERATURE_MODE", "random")
    with pytest.raises(ValueError):
        temperature_mode(_cfg())


def test_votes_by_temperature():
    candidates = [{"temperature": 0.1}, {"temperature": 1.0}, {"temperature": None}]
    assert votes_by_temperature(candidates, ["A", "B", "A"], "A") == {
        "0.1": {"samples": 1, "winner": 1}, "1.0": {"samples": 1, "winner": 0},
        "default": {"samples": 1, "winner": 1}}


# ------------------------------------------------------------ preparer + gate

class _Model:
    """Mocked model: the temperature decides the quantity (low: 10 kg, high: 12 kg)."""

    def __init__(self, temperature, seen):
        self.temperature = temperature
        seen.append(temperature)

    def with_structured_output(self, *a, **k):
        return self

    def batch(self, prompts, return_exceptions=False):
        qty = 10 if (self.temperature or 0) <= 0.6 else 12
        action = PreparedAction(tool="erp_create", reason="t", confidence=0.9, args={
            "doctype": "Material Request",
            "data": {"company": "Masterprojekt", "items": [{"item_code": "RM-001", "qty": qty}]}})
        return [{"parsed": action, "raw": None, "parsing_error": None} for _ in prompts]


STATE = {
    "instruction": "Beschaffe 10 kg Mehl", "goal": "Buy flour", "available_tools": TOOLS,
    "plan_valid": True, "current_step": 0, "autonomy_level": "L2", "step_results": {},
    "plan": [{"id": "s1", "tool": "erp_create", "description": "Create the Material Request",
              "depends_on": [], "execution_condition": None, "status": "pending"}],
}


def _patch(monkeypatch, cfg):
    seen = []
    monkeypatch.setattr(action_preparer_node, "get_config", lambda: cfg)
    monkeypatch.setattr(action_preparer_node, "get_deepseek", lambda temperature=0: _Model(temperature, seen))
    monkeypatch.setattr(action_preparer_node, "get_chat_model",
                        lambda spec, temperature=0: _Model(temperature, seen))
    import Agent.nodes.governance_gate_node as gate_node
    monkeypatch.setattr(gate_node, "get_config", lambda: cfg)
    return seen


def test_monte_carlo_samples_are_tagged_resampled_and_logged(monkeypatch):
    seen = _patch(monkeypatch, _cfg("monte_carlo"))

    prepared = action_preparer(deepcopy(STATE))
    assert [c["temperature"] for c in prepared["candidates"]] == MC
    assert sorted(seen) == MC                                    # one client per temperature
    assert prepared["history"][0]["temperatures"] == MC

    # 3 of 5 say 10 kg (0.1 / 0.325 / 0.55) -> the gate asks for 5 more
    state = {**deepcopy(STATE), **prepared}
    state.update(governance_gate(state))
    assert state["status"] == "sampling" and state["n_requested"] == 5
    state.update(action_preparer(state))
    assert [c["temperature"] for c in state["candidates"]] == MC + MC

    gated = governance_gate(state)
    record = decision_log.get_backend().records[gated["governance"]["log_id"]]
    assert gated["governance"]["conf_consistency"] == 0.6        # 6 of 10
    assert record["temperature_mode"] == "monte_carlo"
    assert record["sample_temperatures"]["0.1"] == {"samples": 2, "winner": 2}
    assert record["sample_temperatures"]["1.0"] == {"samples": 2, "winner": 0}


def test_fixed_mode_is_unchanged(monkeypatch):
    seen = _patch(monkeypatch, _cfg("fixed"))

    prepared = action_preparer(deepcopy(STATE))

    assert seen == [0.7]                                         # one client, one batch, as before
    assert [c["temperature"] for c in prepared["candidates"]] == [0.7] * 5
    gated = governance_gate({**deepcopy(STATE), **prepared})
    record = decision_log.get_backend().records[gated["governance"]["log_id"]]
    assert record["temperature_mode"] == "fixed"
    assert record["sample_temperatures"] == {"0.7": {"samples": 5, "winner": 5}}


def test_model_without_temperature_is_logged_as_default(monkeypatch):
    _patch(monkeypatch, _cfg("monte_carlo", mode="ensemble", ensemble=("deepseek", "anthropic")))

    prepared = action_preparer(deepcopy(STATE))

    assert [(c["model"], c["temperature"]) for c in prepared["candidates"]] == [
        ("deepseek", 0.1), ("anthropic", None), ("deepseek", 0.55), ("anthropic", None), ("deepseek", 1.0)]


# ------------------------------------------------------------ Mistral

def test_mistral_is_in_the_catalog(monkeypatch):
    monkeypatch.setenv("MISTRAL_API_KEY", "test-key")
    spec = model_spec(get_config(), "mistral")

    assert spec["provider"] == "openai_compatible" and spec["model"].startswith("mistral-5-")
    assert structured_method(spec) == "json_mode"
    model = get_chat_model(spec, 0.55)
    assert type(model).__name__ == "ChatOpenAI"
    assert model.temperature is None         # Mistral 5: temperature is set by reasoning_effort
    assert "api.mistral.ai" in str(model.openai_api_base)


def test_extra_body_is_sent(monkeypatch):
    monkeypatch.setenv("MISTRAL_API_KEY", "test-key")
    spec = {**model_spec(get_config(), "mistral"), "extra_body": {"reasoning_effort": "low"}}

    assert get_chat_model(spec, 0.1).extra_body == {"reasoning_effort": "low"}


# ------------------------------------------------------------ decision log without sql/013

class _DB:
    def __init__(self, missing):
        self.missing, self.inserts = set(missing), []

    def execute(self, sql, values):
        columns = sql.split("(")[1].split(")")[0].split(", ")
        for column in columns:
            if column in self.missing:
                raise RuntimeError(f'column "{column}" of relation "decision_log" does not exist')
        self.inserts.append(columns)
        return [("id-1",)]


def test_log_without_sql_013_keeps_the_other_columns(monkeypatch):
    backend = decision_log.PostgresBackend()
    db = _DB(missing={"temperature_mode", "sample_temperatures"})
    monkeypatch.setattr(backend, "_db", lambda: db)

    backend.write({"step_id": "s1", "sampling_mode": "single", "temperature_mode": "fixed",
                   "sample_temperatures": None})

    assert db.inserts == [["step_id", "sampling_mode"]]          # sampling_mode (sql/005) is kept
