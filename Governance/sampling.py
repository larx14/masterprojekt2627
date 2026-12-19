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

Which temperature each sample gets (second switch, independent of the first):

    sampling.temperature_mode: fixed        every sample with sampling.temperature
    sampling.temperature_mode: monte_carlo  sample i gets monte_carlo_temperatures[i % 5]
                                            (Monte Carlo Temperature, Cecere et al. 2025);
                                            samples 6-10 repeat the five values
    sampling.temperature_mode: default      no temperature is sent, every model samples
                                            with the default of its provider (for the
                                            ensemble: Gemini 3 and DeepSeek V4.1 Flash
                                            recommend 1.0, Claude and Mistral 5 accept
                                            no other value)

    plan_temperatures(cfg, start=0, n=5) -> [0.1, 0.325, 0.55, 0.775, 1.0]   (monte_carlo)
    plan_temperatures(cfg, start=5, n=5) -> [0.1, 0.325, 0.55, 0.775, 1.0]   (re-sampling)
    plan_temperatures(cfg, start=0, n=5) -> [0.7, 0.7, 0.7, 0.7, 0.7]         (fixed)
    plan_temperatures(cfg, start=0, n=5) -> [None, None, None, None, None]    (default)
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


DEFAULT_MONTE_CARLO_TEMPERATURES = (0.1, 0.325, 0.55, 0.775, 1.0)


def temperature_mode(cfg: dict[str, Any]) -> str:
    """config.yaml sampling.temperature_mode; the environment variable
    TEMPERATURE_MODE wins (e.g. for evaluation runs and the test suite)."""
    mode = os.getenv("TEMPERATURE_MODE") or (cfg.get("sampling") or {}).get("temperature_mode") or "fixed"
    mode = str(mode).strip().lower().replace("-", "_").replace(" ", "_")
    if mode == "montecarlo":
        mode = "monte_carlo"
    if mode not in ("fixed", "monte_carlo", "default"):
        raise ValueError(
            f"sampling.temperature_mode must be 'fixed', 'monte_carlo' or 'default', not {mode!r}.")
    return mode


def plan_temperatures(cfg: dict[str, Any], start: int, n: int) -> list[float | None]:
    """Temperature for the samples start .. start+n-1.

    A single sample (read steps) is always prepared with temperature 0, as before.
    """

    sampling = cfg.get("sampling") or {}
    if n <= 1:
        return [0.0] * n

    if temperature_mode(cfg) == "fixed":
        return [float(sampling.get("temperature", 0.7))] * n

    if temperature_mode(cfg) == "default":
        return [None] * n

    values = list(sampling.get("monte_carlo_temperatures") or DEFAULT_MONTE_CARLO_TEMPERATURES)
    if not values or any(isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0 for v in values):
        raise ValueError("sampling.monte_carlo_temperatures must be a list of numbers >= 0.")
    return [float(values[(start + i) % len(values)]) for i in range(n)]


def votes_by_temperature(candidates: list[dict[str, Any]], keys: list[str], winner_key: str) -> dict[str, Any]:
    """
    For the decision log: which temperature voted for the winning action.
    {"0.1": {"samples": 2, "winner": 2}, "1.0": {"samples": 2, "winner": 1}, ...}
    "default": the model takes no temperature (e.g. Claude, supports_temperature false).
    """

    def label(candidate):
        value = candidate.get("temperature")
        return "default" if value is None else str(float(value))      # "0.1", "1.0"

    samples = Counter(label(c) for c in candidates)
    winner = Counter(label(c) for c, k in zip(candidates, keys) if k == winner_key)
    return {temp: {"samples": count, "winner": winner.get(temp, 0)} for temp, count in samples.items()}


def model_spec(cfg: dict[str, Any], name: str) -> dict[str, Any]:
    catalog = cfg.get("models") or {}
    if name not in catalog:
        if name == DEFAULT_MODEL:
            return {"provider": "deepseek", "model": "deepseek-flash"}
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
