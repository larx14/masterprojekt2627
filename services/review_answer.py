"""
Translate the employee's free chat answer to an escalation question
into the answer format of human_review (Agent/nodes/human_review_node.py):

    {"action": "approve"}
    {"action": "select", "index": 1}          # index into payload["options"]
    {"action": "revise", "change": "50 Kg"}   # the content is wrong
    {"action": "reject", "comment": "..."}    # the proposal is wrong
    {"action": "cancel", "comment": "..."}    # just stop, no judgement
    {"action": "provide_info", "info": {...}}
    {"action": "unknown", "comment": "..."}   # not understood -> asked again

Simple rules instead of an LLM: fast, free and traceable. Words are
compared as whole words, so "Japan" is not read as "ja".

Missing information (type needs_human):
- only a stop word ("abbrechen", "cancel")          -> cancel
- only "nein", "ablehnen", "reject"                 -> reject
- only a number from the suggestion list            -> that value
- the ID or the name of exactly one suggestion
  ("RM-001", "1. RM-001 (Wheat Flour 550)", "rye")  -> that value
  (not with a negation: "nicht RM-001")
- anything else (also "nicht 10, sondern 15 kg")    -> the text as information

Escalation: every answer is also a data point of the correction rate, so
only clear answers count. Everything mixed is asked again, nothing runs.
- "change: 50 kg", "ändern: 50 kg", "ändere die Menge auf 50 kg" -> revise
- "cancel ...", "abbrechen ...", only "stop"         -> cancel
- "reject ...", "ablehnen ...", only "nein"          -> reject
- a pure choice ("2", "Option 2", "nimm 2", "ja 2") -> select the option with
  that number AS SHOWN IN THE CHAT (only executable options are numbered,
  see Governance.chat_format.executable_options)
- negation before an approval ("nicht freigeben")   -> reject
- only an approval ("ja", "passt", "ok, mach das so") -> approve
- anything else, above all an approval with a condition or a value
  ("ja, aber 50 kg", "50 kg statt 25", "nein, 50 kg") -> ask again

An answer that is not understood is not an error: human_review asks
again (max. 3 times, then the step counts as rejected without a label).
"""

import re
from typing import Any

from Governance.chat_format import approvable, executable_options, numbered_suggestions


# Just stop: no judgement of the proposal
STOP_WORDS = frozenset({"cancel", "abort", "stop", "stopp", "abbrechen", "abbruch"})

# The proposal is wrong
REJECT_WORDS = frozenset({"reject", "rejected", "no", "nope", "ablehnen", "abgelehnt", "nein", "nee"})

CANCEL_WORDS = STOP_WORDS | REJECT_WORDS
WRONG_WORDS = frozenset({"falsch", "wrong"})

# Clear also with a reason behind them ("ablehnen, falscher Lieferant")
COMMANDS = {
    "cancel": "cancel", "abort": "cancel", "abbrechen": "cancel", "abbruch": "cancel",
    "reject": "reject", "rejected": "reject", "ablehnen": "reject", "abgelehnt": "reject",
}

# "change: 50 kg", "bitte anpassen: 50 kg", "nein, ändern: 50 kg"
CHANGE = re.compile(
    r"^\W*(?:(?:bitte|please|nein|no|ja|yes|ok|okay)\W+)*"
    r"(änder\w*|aender\w*|anpass\w*|korrektur|korrigier\w*|change|adjust|edit|correction)\b"
    r"\s*(:?)\s*(.*)$",
    re.IGNORECASE | re.DOTALL)

NEGATION_WORDS = frozenset({"not", "don't", "dont", "never", "nicht", "nie", "kein", "keine", "keinen",
                            "nichts", "nothing"})

APPROVE_WORDS = frozenset({
    "approve", "approved", "yes", "yep", "ok", "okay", "go", "confirm", "confirmed", "sure",
    "freigeben", "freigabe", "ja", "jo", "jep", "passt", "mach",
    "darfst", "einverstanden", "klar", "genehmigt", "bestätigen", "bestätige",
})

# Words that may stand next to the number of a pure choice ("nimm Option 2 bitte")
CHOICE_WORDS = frozenset({
    "option", "opt", "nr", "nummer", "number", "variante", "variant",
    "nimm", "take", "die", "the", "bitte", "please",
})

# Polite words that may stand next to a cancel word ("abbrechen bitte")
FILLER_WORDS = frozenset({"bitte", "please", "danke", "thanks", "einfach"})

# Words that change nothing about an approval or a rejection ("ja, mach das so")
HARMLESS_WORDS = FILLER_WORDS | frozenset({
    "das", "es", "so", "dann", "alles", "gut", "super", "perfekt", "prima", "gerne", "gern", "du", "kannst",
    "ich", "bin", "damit", "für", "mich", "von", "mir", "aus", "stimmt", "sieht", "ist", "leider",
    "machen", "tun", "bestellen", "buchen", "ausführen", "der", "die", "den", "vorschlag", "bestellung",
    "it", "that", "this", "the", "is", "do", "all", "good", "great", "fine", "right", "looks", "ahead",
    "proposal", "order",
})

# Phrases that contain a cancel/negation word but mean the opposite
APPROVING_PHRASES = ("no problem", "no worries", "kein problem")


def _words(text: str) -> list[str]:
    lowered = text.lower()
    for phrase in APPROVING_PHRASES:
        lowered = lowered.replace(phrase, " ok ")
    return re.findall(r"[\wäöüß']+", lowered)


def _is_approval(word: str) -> bool:
    # startswith("freig") also catches typos like "freigebe"
    return word in APPROVE_WORDS or word.startswith("freig")


def _first(words: list[str], test) -> int | None:
    return next((i for i, w in enumerate(words) if test(w)), None)


def _choice(words: list[str]) -> int | None:
    """The number of a pure choice ("2", "Option 2", "ja, 2"), else None."""

    numbers = [w for w in words if w.isdigit()]
    if len(numbers) != 1:
        return None
    if all(w.isdigit() or w in CHOICE_WORDS or _is_approval(w) for w in words):
        return int(numbers[0])
    return None


def _change(text: str) -> str | None:
    """
    What should be different ("change: 50 kg" -> "50 kg"), None if this is
    no request for a change, "" if it does not say what.
    """

    match = CHANGE.match(text)
    if not match:
        return None
    word, colon, rest = match[1], match[2], match[3].strip()
    if colon:
        return rest

    # Without a colon it has to be a whole request: "ändere die Menge auf 50 kg",
    # but not "ändern", "Änderung passt" or "nichts ändern"
    words = _words(rest)
    if any(w in NEGATION_WORDS or _is_approval(w) for w in words):
        return ""
    said = [w for w in words if w not in HARMLESS_WORDS]
    return f"{word} {rest}" if len(said) > 1 or any(c.isdigit() for c in rest) else ""


def _label(value: dict[str, Any]) -> str:
    """Display name of a suggestion: 'RM-001 (Wheat Flour 550)' -> 'Wheat Flour 550'."""

    if value.get("label"):
        return str(value["label"])
    match = re.search(r"\((.+?)\)", str(value.get("text") or ""))
    return match.group(1) if match else ""


def _named_suggestion(text: str, words: list[str],
                      suggestions: list[dict[str, Any]] | None) -> tuple[str, str] | None:
    """
    (field, id) of the one suggestion the answer names by its ID or by its
    name, else None. Several matches or a negation -> None.
    """

    if any(w in NEGATION_WORDS for w in words):
        return None

    lowered = (text or "").strip().lower()
    answer = lowered.strip(" .!?,;:")
    by_id, by_name = set(), set()

    for suggestion in suggestions or []:
        for value in suggestion.get("values") or []:
            vid = str(value.get("id") or "")
            if not vid:
                continue
            if re.search(rf"(?<![\w-]){re.escape(vid.lower())}(?![\w-])", lowered):
                by_id.add((suggestion["field"], vid))
            label = _label(value).lower()
            if (label and len(answer) >= 3 and re.search(r"[a-zäöüß]", answer)
                    and (answer in label or label in lowered)):
                by_name.add((suggestion["field"], vid))

    for found in (by_id, by_name):
        if len(found) == 1:
            return next(iter(found))
        if found:
            return None
    return None


def _refusal(words: list[str], refusing: frozenset[str], harmless: frozenset[str]) -> str | None:
    """'cancel' or 'reject' if the answer is nothing but that, else None."""

    if not any(w in refusing for w in words) or not all(w in refusing or w in harmless for w in words):
        return None
    return "cancel" if any(w in STOP_WORDS for w in words) else "reject"


def parse_review_answer(text: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Answer for human_review from the chat text (see module doc)."""

    text = text or ""
    words = _words(text)
    unknown = {"action": "unknown", "comment": text}

    # Missing information: approve is not allowed (human_review),
    # the answer is passed on as information and the step is prepared again.
    if payload.get("type") == "needs_human":
        refusal = _refusal(words, CANCEL_WORDS, FILLER_WORDS)
        if refusal:
            return {"action": refusal, "comment": text}

        choices = numbered_suggestions(payload.get("suggestions"))
        if len(words) == 1 and words[0].isdigit() and 1 <= int(words[0]) <= len(choices):
            field, value = choices[int(words[0]) - 1]
            return {"action": "provide_info", "info": {field: value}}

        named = _named_suggestion(text, words, payload.get("suggestions"))
        if named:
            field, value = named
            return {"action": "provide_info", "info": {field: value}}

        return {"action": "provide_info", "info": {"answer": text}}

    # Escalation
    change = _change(text)
    if change is not None:
        return {"action": "revise", "change": change} if change else unknown

    command = next((COMMANDS.get(w) for w in words if w not in FILLER_WORDS), None)
    refusal = command or _refusal(words, CANCEL_WORDS | WRONG_WORDS, HARMLESS_WORDS)
    if refusal:
        return {"action": refusal, "comment": text}

    number = _choice(words)
    if number is not None:
        options = executable_options(payload)
        if 1 <= number <= len(options):
            option = options[number - 1]
            index = option.get("index")
            if not isinstance(index, int):
                index = (payload.get("options") or []).index(option)
            return {"action": "select", "index": index}
        return unknown

    # From here on only plain answers: any other word or number ("ja, aber
    # nur 10 kg") could be a condition the proposal does not fulfil.
    if not all(_is_approval(w) or w in NEGATION_WORDS or w in HARMLESS_WORDS for w in words):
        return unknown

    negation = _first(words, lambda w: w in NEGATION_WORDS)
    approval = _first(words, _is_approval)

    if negation is not None:
        if approval is None or negation < approval:
            return {"action": "reject", "comment": text}
        return unknown

    if approval is None:
        return unknown

    # Most samples were invalid, but one option is shown as the proposal
    option = approvable(payload)
    if option and option is not payload["options"][0]:
        return {"action": "select", "index": option["index"]}
    return {"action": "approve"}
