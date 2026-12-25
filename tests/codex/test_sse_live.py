"""Live Codex owner-scoped SSE versus final response; run directly."""
from codex_e2e import main

if __name__ == "__main__":
    raise SystemExit(main("stream"))
