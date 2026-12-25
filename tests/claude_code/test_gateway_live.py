"""Claude Code gateway, resume and asynchronous persistence test."""
from claude_code_e2e import main

if __name__ == "__main__":
    raise SystemExit(main("gateway", bridge="claude-code"))
