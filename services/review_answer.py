"""
Translate the employee's free chat answer to an escalation question
into the answer format of human_review (Agent/nodes/human_review_node.py):

    {"action": "approve"}
    {"action": "select", "index": 1}          # index into payload["options"]
    {"action": "reject", "comment": "..."}
    {"action": "provide_info", "info": {...}}
    {"action": "unknown", "comment": "..."}   # not understood -> asked again

Simple rules instead of an LLM: fast, free and traceable. Words are
compared as whole words, so "Japan" is not read as "ja".

Missing information (type needs_human):
- only a cancel word ("abbrechen", "cancel", "nein") -> reject
- only a number from the suggestion list            -> that value
- the ID or the name of exactly one suggestion
  ("RM-001", "1. RM-001 (Wheat Flour 550)", "rye")  -> that value
  (not with a negation: "nicht RM-001")
- anything else (also "nicht 10, sondern 15 kg")    -> the text as information

Escalation:
- a cancel word anywhere                            -> reject
- a pure choice ("2", "Option 2", "nimm 2", "ja 2") -> select the option with
  that number AS SHOWN IN THE CHAT (only executable options are numbered,
  see Governance.chat_format.executable_options)
- negation before an approval ("nicht freigeben")   -> reject
- approval before a negation ("ja, aber nicht ...") -> ask again
- an approval ("ja", "passt", "ok"); other numbers in the sentence
  (e.g. "ja passt, 10 kg") are ignored              -> approve
- anything else                                     -> ask again

An answer that is not understood is not an error: human_review asks
again (max. 3 times, then the step counts as rejected without a label).
"""

import re
from typing import Any

from Governance.chat_format import executable_options, numbered_suggestions


CANCEL_WORDS = frozenset({
    "cancel", "reject", "abort", "stop", "no", "nope",
    "abbrechen", "abbruch", "ablehnen", "nein", "stopp",
})

NEGATION_WORDS = frozenset({"not", "don't", "dont", "never", "nicht", "nie"})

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


def parse_review_answer(text: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Answer for human_review from the chat text (see module doc)."""

    words = _words(text or "")

    # Missing information: approve is not allowed (human_review),
    # the answer is passed on as information and the step is prepared again.
    if payload.get("type") == "needs_human":
        if words and all(w in CANCEL_WORDS or w in FILLER_WORDS for w in words) \
                and any(w in CANCEL_WORDS for w in words):
            return {"action": "reject", "comment": text}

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
    if any(w in CANCEL_WORDS for w in words):
        return {"action": "reject", "comment": text}

    number = _choice(words)
    if number is not None:
        options = executable_options(payload)
        if 1 <= number <= len(options):
            option = options[number - 1]
            index = option.get("index")
            if not isinstance(index, int):
                index = (payload.get("options") or []).index(option)
            return {"action": "select", "index": index}
        return {"action": "unknown", "comment": text}

    negation = _first(words, lambda w: w in NEGATION_WORDS)
    approval = _first(words, _is_approval)

    if negation is not None:
        if approval is None or negation < approval:
            return {"action": "reject", "comment": text}
        return {"action": "unknown", "comment": text}

    if approval is not None:
        return {"action": "approve"}

    return {"action": "unknown", "comment": text}
