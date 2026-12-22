"""
Live-Check eines Modells aus dem Katalog (Governance/config.yaml models:),
z. B. Mistral 5 Flash, bevor es im Action Preparer genutzt wird.

Prüft mit echten API-Aufrufen (kostet ein paar Cent-Bruchteile):
1. Ist der API-Schlüssel da und nimmt die API den Modellnamen an?
2. Wird die Temperatur angenommen (einmal niedrig, einmal hoch)?
3. Kommt die strukturierte Antwort (PreparedAction) als gültiges JSON an,
   so wie im Action Preparer, und sind die Artikelzeilen (items) echte Objekte?
4. Welches Modell antwortet laut API wirklich, und wie viele Tokens?

Start (im Projektordner, mit aktivierter .venv):
    python -m Tests.manual.live_model_check mistral
    python -m Tests.manual.live_model_check deepseek
Optional andere Temperaturen ("default" = keine Temperatur schicken, Standard des Herstellers):
    python -m Tests.manual.live_model_check mistral 0.1 0.55 1.0
    python -m Tests.manual.live_model_check gemini default
Alle Modelle des Ensembles nacheinander (config.yaml sampling.ensemble):
    python -m Tests.manual.live_model_check all default
DeepSeek mit Thinking (so wie Planner und Replanner es nutzen) prüfen:
    python -m Tests.manual.live_model_check deepseek thinking=on
Optional eine Reasoning-Stufe ausprobieren (wird als reasoning_effort mitgeschickt,
gültige Werte hängen vom Modell ab, z. B. low / medium / high):
    python -m Tests.manual.live_model_check mistral reasoning=low
"""

import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from langchain_core.output_parsers import PydanticOutputParser  # noqa: E402

import config.load_variables  # noqa: E402,F401  (.env laden)
from Agent.models import PreparedAction  # noqa: E402
from Agent.nodes.action_preparer_node import malformed_rows  # noqa: E402
from Governance.config import get_config  # noqa: E402
from Governance.sampling import model_spec  # noqa: E402
from config.llm_connection import get_chat_model, get_deepseek, structured_client  # noqa: E402


PROMPT = """You prepare one ERPNext tool call for a bakery.
Step: create a Material Request (type Purchase) for 50 Kg of item RM-001 (Wheat Flour Type 550)
for company Masterprojekt, warehouse "Raw Materials Store - MP", schedule date 2026-12-21.
Tool: erp_create with the parameters doctype and data.
Answer only with JSON in this format:
{schema}"""


def _client(name, spec, temperature):
    if name == "deepseek" and not spec.get("api_key_env"):
        llm = get_deepseek(temperature=temperature, thinking=bool(spec.get("thinking")))
    else:
        llm = get_chat_model(spec, temperature)
    return structured_client(llm, PreparedAction, spec)


def row_errors(args: dict) -> list[str]:
    """The Material Request of the test prompt needs at least one proper item row."""
    data = args.get("data")
    if not isinstance(data, dict) or not data.get("items"):
        return ["Die Artikelzeilen (data.items) fehlen."]
    return malformed_rows(args)


def check(name: str, temperatures: list[float | None], reasoning: str | None = None,
          thinking: bool = False) -> bool:
    spec = model_spec(get_config(), name)
    if thinking:
        spec["thinking"] = True
        print("thinking: an (im Thinking wirkt die Temperatur bei DeepSeek nicht)")
    if reasoning:
        spec["extra_body"] = {**(spec.get("extra_body") or {}), "reasoning_effort": reasoning}
        print(f"reasoning_effort: {reasoning}")
    print(f"\nModell '{name}': {spec.get('provider')} / {spec.get('model')}"
          f"{' (' + spec['base_url'] + ')' if spec.get('base_url') else ''}")
    if spec.get("supports_temperature") is False:
        print("Hinweis: supports_temperature ist false, die Temperatur wird nicht mitgeschickt "
              "(beide Läufe mit der Standard-Streuung des Modells).")

    schema = PydanticOutputParser(pydantic_object=PreparedAction).get_format_instructions()
    prompt = PROMPT.format(schema=schema)
    all_ok = True

    for temperature in temperatures:
        print(f"\n--- Temperatur {'Standard des Herstellers' if temperature is None else temperature} ---")
        started = time.time()
        try:
            result = _client(name, spec, temperature).invoke(prompt)
        except Exception as exc:
            all_ok = False
            print(f"FEHLER beim Aufruf: {type(exc).__name__}: {str(exc)[:600]}")
            # Some providers (e.g. Google) send the reason in a format the OpenAI
            # SDK does not show in the message: print the raw answer as well
            details = getattr(exc, "body", None)
            response = getattr(exc, "response", None)
            if not details and response is not None:
                try:
                    details = response.text
                except Exception:
                    details = None
            if details:
                print(f"Details vom Anbieter: {str(details)[:800]}")
            continue

        seconds = time.time() - started
        raw = result.get("raw")
        meta = getattr(raw, "response_metadata", {}) or {}
        usage = getattr(raw, "usage_metadata", None) or meta.get("token_usage")
        parsed = result.get("parsed")

        print(f"Antwortendes Modell laut API: {meta.get('model_name') or meta.get('model') or '?'}")
        print(f"Dauer: {seconds:.1f} s, Tokens: {usage}")
        reasoning_text = (getattr(raw, "additional_kwargs", {}) or {}).get("reasoning_content")
        token_details = (usage or {}).get("output_token_details") if isinstance(usage, dict) else None
        reasoning_tokens = (token_details or {}).get("reasoning") or 0
        content = getattr(raw, "content", None)
        thinking_chunks = isinstance(content, list) and any(
            isinstance(c, dict) and c.get("type") == "thinking" for c in content)
        thinking_seen = bool(reasoning_text or reasoning_tokens or thinking_chunks)
        print(f"Thinking aktiv: {'ja' if thinking_seen else 'nein'}"
              + (f" ({reasoning_tokens} Denk-Tokens)" if reasoning_tokens else ""))
        if parsed is None:
            all_ok = False
            print(f"FEHLER: keine gültige Struktur ({result.get('parsing_error')})")
            content = getattr(raw, "content", None)
            print(f"Rohantwort (Anfang): {str(content)[:600]}")
        else:
            problems = row_errors(parsed.args)
            if problems:
                all_ok = False
                print(f"FEHLER: {' '.join(problems)}")
            print(f"{'Antwort' if problems else 'OK'}: tool={parsed.tool}, confidence={parsed.confidence}")
            print(f"args={parsed.args}")
            if parsed.missing_info:
                print(f"missing_info={parsed.missing_info}")

    print("\n---------- ERGEBNIS ----------")
    print(f"{name}: {'OK, im Action Preparer nutzbar' if all_ok else 'FEHLER, siehe oben'}")
    return all_ok


if __name__ == "__main__":
    model_name = sys.argv[1] if len(sys.argv) > 1 else "mistral"
    rest = sys.argv[2:]
    effort = next((a.split("=", 1)[1] for a in rest if a.startswith("reasoning=")), None)
    think = any(a.lower() in ("thinking=on", "thinking=true") for a in rest)
    temps = [None if t.lower() == "default" else float(t)
             for t in rest if "=" not in t] or [0.1, 1.0]
    if model_name == "all":
        names = list(get_config()["sampling"].get("ensemble") or [])
        results = {name: check(name, temps, effort, think and name == "deepseek") for name in names}
        print("\n========== ALLE MODELLE ==========")
        for name, ok in results.items():
            print(f"{name:10s} {'OK' if ok else 'FEHLER'}")
        sys.exit(0 if all(results.values()) else 1)
    sys.exit(0 if check(model_name, temps, effort, think) else 1)
