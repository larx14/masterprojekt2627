"""
Prüft alle Modelle des Ensembles (Governance/config.yaml sampling.ensemble)
mit echten API-Aufrufen und der Temperatur "default" (Standard des
Herstellers), dazu DeepSeek mit Thinking, so wie Planner und Replanner es
nutzen. Kostet zusammen Bruchteile eines Cents.

Das Ergebnis steht zusätzlich in Tests/manual/model_check_result.txt.

Start: in VS Code diese Datei öffnen und oben rechts auf "Run Python File"
klicken, oder im Projektordner mit aktivierter .venv:
    python -m Tests.manual.check_all_models
"""

import contextlib
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from Governance.config import get_config  # noqa: E402
from Tests.manual.live_model_check import check  # noqa: E402


class _Tee:
    """Writes to the terminal and to the result file at the same time."""

    def __init__(self, *streams):
        self.streams = streams

    def write(self, text):
        for stream in self.streams:
            stream.write(text)
        return len(text)

    def flush(self):
        for stream in self.streams:
            stream.flush()


def main() -> int:
    result_file = Path(__file__).with_name("model_check_result.txt")
    with open(result_file, "w", encoding="utf-8") as f:
        with contextlib.redirect_stdout(_Tee(sys.stdout, f)):
            names = list(get_config()["sampling"].get("ensemble") or [])
            results = {}
            for name in names:
                results[name] = check(name, [None])
            results["deepseek mit Thinking"] = check("deepseek", [None], thinking=True)

            print("\n========== ALLE MODELLE ==========")
            for name, ok in results.items():
                print(f"{name:24s} {'OK' if ok else 'FEHLER'}")
    print(f"\nErgebnis gespeichert in {result_file}")
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
