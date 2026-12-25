"""Reuse the private-agent A2A transport checks without provider credentials."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "codex"))
from codex_e2e import main
