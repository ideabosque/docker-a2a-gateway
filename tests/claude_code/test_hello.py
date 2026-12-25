"""Blocking Claude Code gateway smoke test."""
from claude_code_e2e import main

if __name__ == "__main__":
    raise SystemExit(main("hello", bridge="claude-code"))
