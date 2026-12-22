"""Gemini answers as JSON text, and item rows that are not objects are no valid vote."""

import json
from types import SimpleNamespace

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from Agent.models import PreparedAction
from Agent.nodes.action_preparer_node import to_candidate, validate_arguments
from Governance.config import get_config
from Governance.sampling import model_spec
from Tests.manual.live_model_check import row_errors
from config.llm_connection import get_chat_model, structured_client, structured_method

PARAMETERS = {"doctype": "str", "data": "dict"}
GOOD = [{"item_code": "RM-001", "qty": 50}]
BROKEN = ["item_code: RM-001", "qty: 50"]          # the real answer of Gemini, 22.12.2026


def args(items):
    return {"doctype": "Material Request", "data": {"company": "Masterprojekt", "items": items}}


def answer(items):
    return json.dumps({"tool": "erp_create", "args": args(items), "missing_info": [],
                       "reason": "test", "confidence": 1.0})


def client(*contents):
    llm = GenericFakeChatModel(messages=iter([AIMessage(content=c) for c in contents]))
    return structured_client(llm, PreparedAction, {"provider": "google"})


@pytest.mark.parametrize("content", [
    answer(GOOD),
    [{"type": "text", "text": answer(GOOD)}],      # Gemini 3 answers in content blocks
])
def test_json_text_is_parsed(content):
    result = client(content).invoke("x")
    assert result["parsing_error"] is None
    assert result["parsed"].args["data"]["items"] == GOOD
    assert to_candidate(result, "erp_create", PARAMETERS)["valid"] is True


def test_broken_json_is_one_invalid_sample_the_others_count():
    results = client("no json", answer(GOOD)).batch(["x", "x"], config={"max_concurrency": 1},
                                                    return_exceptions=True)
    valid = [to_candidate(r, "erp_create", PARAMETERS)["valid"] for r in results]
    assert valid == [False, True]


def test_gemini_request_has_json_mode_without_schema(monkeypatch):
    pytest.importorskip("langchain_google_genai")
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    spec = model_spec(get_config(), "gemini")
    assert structured_method(spec) == "json_text"
    bound = structured_client(get_chat_model(spec, None), PreparedAction, spec).first
    assert bound.kwargs == {"response_mime_type": "application/json"}


def test_other_providers_keep_with_structured_output():
    calls = []
    llm = SimpleNamespace(with_structured_output=lambda schema, **kw: calls.append(kw))
    for provider in ("deepseek", "openai", "openai_compatible", "anthropic"):
        structured_client(llm, PreparedAction, {"provider": provider})
    assert [c["method"] for c in calls] == ["json_mode"] * 3 + ["function_calling"]
    assert all(c["include_raw"] is True for c in calls)


@pytest.mark.parametrize("items", [BROKEN, [GOOD[0], "qty: 50"], "RM-001", {"item_code": "RM-001"}, None])
def test_broken_rows_are_not_valid(items):
    assert validate_arguments(args(items), PARAMETERS) == ["'items' in 'data' must be a list of objects."]
    assert row_errors(args(items))


def test_good_rows_and_search_filters_stay_valid():
    assert validate_arguments(args(GOOD), PARAMETERS) == []
    assert row_errors(args(GOOD)) == []
    filters = {"doctype": "Item", "filters": [["item_name", "like", "%flour%"]]}
    assert validate_arguments(filters, {"doctype": "str", "filters": "list"}) == []


def test_live_check_reports_missing_rows():
    assert row_errors({"doctype": "Material Request"}) == ["Die Artikelzeilen (data.items) fehlen."]
