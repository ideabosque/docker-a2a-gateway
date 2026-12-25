"""Claude Code owner-scoped SSE smoke test."""
from claude_code_e2e import main

if __name__ == "__main__":
    raise SystemExit(main("stream", bridge="claude-code"))
