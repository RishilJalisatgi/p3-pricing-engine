"""Shared helpers for harness scripts (kept out of app code on purpose)."""
import json
import pathlib

GOLDEN_DIR = pathlib.Path(__file__).resolve().parent.parent / "tests" / "golden"


def load_golden() -> list[dict]:
    return [c for f in sorted(GOLDEN_DIR.glob("golden_*.json")) for c in json.loads(f.read_text())]
