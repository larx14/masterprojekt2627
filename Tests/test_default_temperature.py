"""
Temperature mode "default" (no temperature is sent, every model samples with
the default of its provider), the model catalog of the five-model ensemble and
the DeepSeek thinking switch. Offline: the clients are only built, not called.
"""

from types import SimpleNamespace

import pytest

from config import llm_connection
from config.llm_connection import MODEL, LazyLLM, get_chat_model, get_deepseek
from Governance.config import get_config
from Governance.sampling import model_spec, plan_temperatures, temperature_mode


def _cfg(mode):
    return {"sampling": {"temperature": 0.7, "temperature_mode": mode,
                         "monte_carlo_temperatures": [0.1, 0.325, 0.55, 0.775, 1.0]}}


def test_default_mode_sends_no_temperature(monkeypatch):
    monkeypatch.delenv("TEMPERATURE_MODE", raising=False)
    cfg = _cfg("default")
    assert temperature_mode(cfg) == "default"
    assert plan_temperatures(cfg, start=0, n=5) == [None] * 5
    assert plan_temperatures(cfg, start=5, n=5) == [None] * 5      # re-sampling
    assert plan_temperatures(cfg, start=0, n=1) == [0.0]           # read step: 0 as before


def test_environment_switches_to_default(monkeypatch):
    monkeypatch.setenv("TEMPERATURE_MODE", "default")
    assert plan_temperatures(_cfg("fixed"), start=0, n=3) == [None] * 3


def test_chat_model_without_temperature(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    spec = {"provider": "openai_compatible", "model": "some-model", "api_key_env": "GEMINI_API_KEY",
            "base_url": "https://example.invalid/v1"}
    assert get_chat_model(spec, None).temperature is None
    assert get_chat_model(spec, 0.7).temperature == 0.7


def test_reasoning_effort_from_catalog(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    spec = {"provider": "openai", "model": "gpt-6-luna", "api_key_env": "OPENAI_API_KEY",
            "reasoning_effort": "none"}
    assert get_chat_model(spec, None).reasoning_effort == "none"


def test_deepseek_flash_without_thinking(monkeypatch):
    monkeypatch.setattr(llm_connection, "DEEPSEEK_API_KEY", "test")
    assert MODEL == "deepseek-flash"
    llm = get_deepseek(0)
    assert llm.model_name == "deepseek-flash"
    assert llm.extra_body == {"thinking": {"type": "disabled"}}
    assert get_deepseek(None, thinking=True).extra_body == {"thinking": {"type": "enabled"}}


def test_lazy_llm_passes_thinking(monkeypatch):
    calls = []

    def fake(temperature=0, thinking=False):
        calls.append(thinking)
        return SimpleNamespace(invoke=lambda prompt: "ok")

    monkeypatch.setattr(llm_connection, "get_deepseek", fake)
    assert LazyLLM(thinking=True).invoke("x") == "ok"
    assert LazyLLM().invoke("x") == "ok"
    assert calls == [True, False]


def test_ensemble_catalog_builds_all_five(monkeypatch):
    for env in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "MISTRAL_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.setenv(env, "test")
    monkeypatch.setattr(llm_connection, "DEEPSEEK_API_KEY", "test")
    cfg = get_config()
    names = cfg["sampling"]["ensemble"]
    assert names[0] == "deepseek"            # read steps use the first model
    assert {"deepseek", "openai", "anthropic", "mistral"} <= set(names)
    assert model_spec(cfg, "gemini")["provider"] == "google"   # native API, see config.yaml
    for name in dict.fromkeys([*names, "gemini"]):
        spec = model_spec(cfg, name)
        if spec["provider"] == "google":
            pytest.importorskip("langchain_google_genai")
        llm = get_chat_model(spec, None)
        assert getattr(llm, "temperature", None) is None, name
