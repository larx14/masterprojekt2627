"""
LLM connections.

    get_deepseek(temperature, thinking) DeepSeek V4.1 Flash (Planner, Replanner,
                                     Investigator, Responder, Action Preparer
                                     in "single" mode)
    get_chat_model(spec, temperature) any model of the catalog in
                                     Governance/config.yaml (models:), used by
                                     the Action Preparer in "ensemble" mode
    LazyLLM                          creates the client on first use, so the
                                     nodes can be imported (and tested with a
                                     mock) without an API key

Providers: deepseek, openai, anthropic, google (Gemini, native API),
openai_compatible (any API that speaks the OpenAI protocol, e.g. Mistral,
OpenRouter: base_url).
API keys come from .env (api_key_env of the model, see config.yaml).

Temperature None: the parameter is not sent, the model samples with the
default of its provider (sampling.temperature_mode: default).

Thinking (DeepSeek): "deepseek-flash" thinks by default, the old name
"deepseek-chat" answered without thinking. To keep that behaviour, thinking
is switched off explicitly unless a caller asks for it (Planner and
Replanner think, switch: PLANNER_THINKING in the .env). In thinking mode DeepSeek ignores the
temperature without an error.
"""

import os
from typing import Any

from langchain_core.exceptions import OutputParserException
from langchain_core.output_parsers import PydanticOutputParser
from langchain_core.runnables import RunnableLambda
from langchain_deepseek import ChatDeepSeek

from config.load_variables import DEEPSEEK_API_KEY


# DeepSeek V4.1 Flash. The old names deepseek-chat / deepseek-reasoner are
# deprecated since 24.07.2026 (DeepSeek bills them as deepseek-flash).
MODEL = "deepseek-flash"

# Structured output per provider: JSON mode where the API supports it,
# otherwise tool calling (Anthropic has no JSON mode). "json_text": JSON mode
# without a schema in the request (the schema is in the prompt). Gemini needs
# it: PreparedAction.args is a free object, and with "json_schema" Gemini
# returns item rows as text (["item_code: RM-001", "qty: 50"]), with
# "function_calling" it leaves them out (test 22.12.2026).
STRUCTURED_METHOD = {
    "deepseek": "json_mode",
    "openai": "json_mode",
    "openai_compatible": "json_mode",
    "anthropic": "function_calling",
    "google": "json_text",
}


def _thinking(on: bool) -> dict[str, Any]:
    """DeepSeek request field: thinking mode on or off."""
    return {"thinking": {"type": "enabled" if on else "disabled"}}


def get_deepseek(temperature: float | None = 0, thinking: bool = False) -> ChatDeepSeek:
    return ChatDeepSeek(
        model=MODEL,
        api_key=DEEPSEEK_API_KEY,
        temperature=temperature,
        extra_body=_thinking(thinking),
    )


class ModelConfigError(RuntimeError):
    pass


def _api_key(spec: dict[str, Any]) -> str:
    env = spec.get("api_key_env")
    key = os.getenv(env) if env else None
    if env and not key:
        raise ModelConfigError(f"{env} is missing in .env (model {spec.get('model')}).")
    return key or ""


def get_chat_model(spec: dict[str, Any], temperature: float | None = 0):
    """
    A chat model from a catalog entry: {"provider", "model", "api_key_env",
    "base_url", "supports_temperature"}. Some newer models reject the
    temperature parameter (supports_temperature: false): they are called
    with their own default sampling.
    """

    provider = spec.get("provider")
    model = spec.get("model")
    # Temperature None (temperature_mode default) or a model that rejects it:
    # nothing is sent, the provider's default applies
    send_temperature = spec.get("supports_temperature", True) and temperature is not None
    temp = {"temperature": temperature} if send_temperature else {}

    if provider == "deepseek":
        return ChatDeepSeek(model=model or MODEL, api_key=_api_key(spec) or DEEPSEEK_API_KEY,
                            extra_body=_thinking(bool(spec.get("thinking", False))), **temp)

    if provider in ("openai", "openai_compatible"):
        from langchain_openai import ChatOpenAI
        kwargs = {"model": model, "api_key": _api_key(spec), **temp}
        if spec.get("base_url"):
            kwargs["base_url"] = spec["base_url"]
        if spec.get("reasoning_effort"):
            # e.g. GPT-6 Luna "none": temperature and tool calling only without reasoning
            kwargs["reasoning_effort"] = spec["reasoning_effort"]
        if spec.get("extra_body"):
            # provider-specific request fields, e.g. Mistral's reasoning_effort
            kwargs["extra_body"] = dict(spec["extra_body"])
        return ChatOpenAI(**kwargs)

    if provider == "google":
        # Native Gemini API (key in the x-goog-api-key header). The new AI Studio
        # keys ("AQ." prefix) are refused by Google's OpenAI-compatible endpoint
        # with "Invalid Auth key" (test 18.12.2026). Without a temperature the
        # client sends none, so Gemini 3 keeps its recommended default 1.0.
        from langchain_google_genai import ChatGoogleGenerativeAI
        return ChatGoogleGenerativeAI(model=model, api_key=_api_key(spec), **temp)

    if provider == "anthropic":
        from langchain_anthropic import ChatAnthropic
        return ChatAnthropic(model=model, api_key=_api_key(spec), max_tokens=2048, **temp)

    raise ModelConfigError(f"Unknown provider {provider!r} (model {model}).")


def structured_method(spec: dict[str, Any]) -> str:
    return spec.get("structured_method") or STRUCTURED_METHOD.get(spec.get("provider"), "json_mode")


def structured_client(llm, schema, spec: dict[str, Any]):
    """
    The model with structured output (Pydantic class schema). Every method
    answers like include_raw=True: {"raw", "parsed", "parsing_error"}.
    """

    method = structured_method(spec)
    if method != "json_text":
        return llm.with_structured_output(schema, method=method, include_raw=True)

    parser = PydanticOutputParser(pydantic_object=schema)

    def parse(raw):
        try:
            return {"raw": raw, "parsed": parser.invoke(raw), "parsing_error": None}
        except OutputParserException as exc:
            return {"raw": raw, "parsed": None, "parsing_error": exc}

    return llm.bind(response_mime_type="application/json") | RunnableLambda(parse)


class LazyLLM:
    """Stands in for get_deepseek() until the first call."""

    def __init__(self, temperature: float = 0, thinking: bool = False):
        self._temperature = temperature
        self._thinking = thinking
        self._llm = None

    def __getattr__(self, name):
        if self._llm is None:
            self._llm = get_deepseek(self._temperature, thinking=self._thinking)
        return getattr(self._llm, name)
