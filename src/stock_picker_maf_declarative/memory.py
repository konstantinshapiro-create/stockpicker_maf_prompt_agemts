"""Replaces CrewAI long-term/short-term/entity memory.

The only thing that memory was used for is "don't pick the same company twice",
so we keep a small JSON file of companies already found and chosen, per sector.
"""

import json
from pathlib import Path

MEMORY_FILE = Path("memory") / "picked_companies.json"


def load_history() -> dict:
    if MEMORY_FILE.exists():
        return json.loads(MEMORY_FILE.read_text(encoding="utf-8"))
    return {}


def sector_history(history: dict, sector: str) -> dict:
    return history.get(sector.lower(), {"found": [], "picked": []})


def save_history(history: dict, sector: str, found: list[str], picked: str | None) -> None:
    entry = sector_history(history, sector)
    entry["found"] = sorted(set(entry["found"]) | set(found))
    if picked and picked not in entry["picked"]:
        entry["picked"].append(picked)
    history[sector.lower()] = entry
    MEMORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    MEMORY_FILE.write_text(json.dumps(history, indent=2), encoding="utf-8")
