
#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

URL="${1:-}"
if [[ -z "$URL" ]]; then
  if [[ -f ".env" ]]; then
    URL="$(sed -n 's/^TEST_URL=//p' .env | head -n1)"
  fi
fi

if [[ -z "$URL" ]]; then
  echo "Usage: ./chatem.sh <chat_url>"
  echo "Or set TEST_URL in .env and run: ./chatem.sh"
  exit 1
fi

if [[ ! -f "cookies.json" ]]; then
  echo "Missing cookies.json in: $SCRIPT_DIR"
  exit 1
fi

echo "Fetching and summarizing chat..."
uv run python main.py "$URL" --browser-fetch --cookies "cookies.json" --provider "gemini"
