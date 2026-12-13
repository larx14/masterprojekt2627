"""
LLM connections.

    get_deepseek(temperature)        DeepSeek (Planner, Replanner, Responder,
                                     Action Preparer in "single" mode)
    get_chat_model(spec, temperature) any model of the catalog in
                                     Governance/config.yaml (models:), used by
                                     the Action Preparer in "ensemble" mode
    LazyLLM                          creates the client on first use, so the
                                     nodes can be imported (and tested with a
                                     mock) without an API key

Providers: deepseek, openai, anthropic, openai_compatible (any API that
speaks the OpenAI protocol, e.g. OpenRouter, Mistral, Groq: base_url).
API keys come from .env (api_key_env of the model, see config.yaml).
"""

import os
from typing import Any

from langchain_deepseek import ChatDeepSeek

from config.load_variables import DEEPSEEK_API_KEY


MODEL = "deepseek-chat"

# Structured output per provider: JSON mode where the API supports it,
# otherwise tool calling (Anthropic has no JSON mode).
STRUCTURED_METHOD = {
    "deepseek": "json_mode",
    "openai": "json_mode",
    "openai_compatible": "json_mode",
    "anthropic": "function_calling",
}


def get_deepseek(temperature: float = 0) -> ChatDeepSeek:
    return ChatDeepSeek(
        model=MODEL,
        api_key=DEEPSEEK_API_KEY,
        temperature=temperature,
    )


class ModelConfigError(RuntimeError):
    pass


def _api_key(spec: dict[str, Any]) -> str:
    env = spec.get("api_key_env")
    key = os.getenv(env) if env else None
    if env and not key:
        raise ModelConfigError(f"{env} is missing in .env (model {spec.get('model')}).")
    return key or ""


def get_chat_model(spec: dict[str, Any], temperature: float = 0):
    """
    A chat model from a catalog entry: {"provider", "model", "api_key_env",
    "base_url", "supports_temperature"}. Some newer models reject the
    temperature parameter (supports_temperature: false): they are called
    with their own default sampling.
    """

    provider = spec.get("provider")
    model = spec.get("model")
    temp = {"temperature": temperature} if spec.get("supports_temperature", True) else {}

    if provider == "deepseek":
        return ChatDeepSeek(model=model or MODEL, api_key=_api_key(spec) or DEEPSEEK_API_KEY,
                            temperature=temperature)

    if provider in ("openai", "openai_compatible"):
        from langchain_openai import ChatOpenAI
        kwargs = {"model": model, "api_key": _api_key(spec), **temp}
        if spec.get("base_url"):
            kwargs["base_url"] = spec["base_url"]
        return ChatOpenAI(**kwargs)

    if provider == "anthropic":
        from langchain_anthropic import ChatAnthropic
        return ChatAnthropic(model=model, api_key=_api_key(spec), max_tokens=2048, **temp)

    raise ModelConfigError(f"Unknown provider {provider!r} (model {model}).")


def structured_method(spec: dict[str, Any]) -> str:
    return spec.get("structured_method") or STRUCTURED_METHOD.get(spec.get("provider"), "json_mode")


class LazyLLM:
    """Stands in for get_deepseek() until the first call."""

    def __init__(self, temperature: float = 0):
        self._temperature = temperature
        self._llm = None

    def __getattr__(self, name):
        if self._llm is None:
            self._llm = get_deepseek(self._temperature)
        return getattr(self._llm, name)
