"""
Which model prepares which sample (switch in Governance/config.yaml):

    sampling.mode: single    every sample from sampling.single_model
    sampling.mode: ensemble  samples in turn from the models in
                             sampling.ensemble (the 6th sample after five
                             continues the rotation)

    plan_models(cfg, start=0, n=5) -> ["deepseek", "openai", "anthropic", "deepseek", "openai"]
    model_spec(cfg, "openai")      -> {"provider": "openai", "model": ..., ...}

The rest of the governance (fingerprint, consistency confidence, gate,
decision log) is the same in both modes: a sample is a sample.
"""

import os
from collections import Counter
from typing import Any


DEFAULT_MODEL = "deepseek"


def sampling_mode(cfg: dict[str, Any]) -> str:
    """config.yaml sampling.mode; the environment variable SAMPLING_MODE wins
    (e.g. for evaluation runs and the test suite)."""
    mode = os.getenv("SAMPLING_MODE") or (cfg.get("sampling") or {}).get("mode") or "single"
    mode = str(mode).strip().lower()                     # "Ensemble" in config.yaml is fine too
    if mode not in ("single", "ensemble"):
        raise ValueError(f"sampling.mode must be 'single' or 'ensemble', not {mode!r}.")
    return mode


def plan_models(cfg: dict[str, Any], start: int, n: int) -> list[str]:
    """Model name for the samples start .. start+n-1."""

    sampling = cfg.get("sampling") or {}
    if sampling_mode(cfg) == "single":
        return [sampling.get("single_model") or DEFAULT_MODEL] * n

    models = list(sampling.get("ensemble") or [])
    if not models:
        raise ValueError("sampling.ensemble is empty.")
    return [models[(start + i) % len(models)] for i in range(n)]


def model_spec(cfg: dict[str, Any], name: str) -> dict[str, Any]:
    catalog = cfg.get("models") or {}
    if name not in catalog:
        if name == DEFAULT_MODEL:
            return {"provider": "deepseek", "model": "deepseek-chat"}
        raise ValueError(f"Model {name!r} is not in the models catalog (config.yaml).")
    return dict(catalog[name])


def votes_by_model(candidates: list[dict[str, Any]], keys: list[str], winner_key: str) -> dict[str, Any]:
    """
    For the decision log: which model voted for the winning action.
    {"deepseek": {"samples": 2, "winner": 2}, "openai": {"samples": 2, "winner": 1}, ...}
    """

    samples = Counter(c.get("model") or "unknown" for c in candidates)
    winner = Counter((c.get("model") or "unknown") for c, k in zip(candidates, keys) if k == winner_key)
    return {model: {"samples": count, "winner": winner.get(model, 0)} for model, count in samples.items()}


def distribution_by_model(
    distribution: list[dict[str, Any]],
    candidates: list[dict[str, Any]],
    keys: list[str],
) -> list[dict[str, Any]]:
    """
    For the decision log: which model proposed which variant.
    [{"key": ..., "count": 5, "models": {"deepseek": 1, "anthropic": 4}}, ...]
    Only adds the field "models"; key and count stay as before.
    """

    per_key: dict[str, Counter] = {}
    for candidate, key in zip(candidates, keys):
        per_key.setdefault(key, Counter())[candidate.get("model") or "unknown"] += 1
    return [{**entry, "models": dict(per_key.get(entry["key"], {}))} for entry in distribution]
