
#!/usr/bin/env bash
# Run: ./start.sh   (mock server must be running; Ollama optional)
# Imports both sources, runs every check, then starts the chat.
set -e
cd "$(dirname "$0")"
./run_checks.sh
python3 agent.py
 