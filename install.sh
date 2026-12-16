#!/bin/zsh
# Installs Study Buddy on this Mac and opens the setup page.
#
#   ./install.sh                  children use this Mac (each in the browser at http://localhost:8765)
#   ./install.sh --home-network   also serve it over HTTPS to other computers at home (see docs/SETUP.md)
#
# Safe to run again: it updates what's there and keeps your accounts, books and settings.
set -euo pipefail

REPO="$(cd "$(dirname "$0")" && pwd)"
DATA="$HOME/.ai-tutor"
AGENTS="$HOME/Library/LaunchAgents"
MODELS=(gemma4:12b-it-qat llama-guard3:8b qwen3-embedding:0.6b)
NETWORK=0
[[ "${1:-}" == "--home-network" ]] && NETWORK=1

say()  { print -P "%F{blue}==>%f $*"; }
stop() { print -P "%F{red}Stopped:%f $*"; exit 1; }

# Restart a background service. launchctl's bootout returns before the old copy has fully stopped, and starting
# it again too soon fails with "Bootstrap failed: 5", so wait for it to go and retry the start.
restart_agent() {
  local label="$1" plist="$2" domain="gui/$(id -u)"
  launchctl bootout "$domain/$label" 2>/dev/null || true
  for _ in {1..20}; do launchctl print "$domain/$label" >/dev/null 2>&1 || break; sleep 0.5; done
  for _ in {1..5}; do launchctl bootstrap "$domain" "$plist" 2>/dev/null && return 0; sleep 1; done
  launchctl bootstrap "$domain" "$plist"   # last try, showing the error
}

# ---------------------------------------------------------------- this Mac
[[ "$(uname -s)" == "Darwin" ]] || stop "Study Buddy installs on a Mac."
[[ "$(uname -m)" == "arm64" ]] || stop "Study Buddy needs an Apple Silicon Mac (M1 or newer) to run the AI models at a usable speed."
GB=$(( $(sysctl -n hw.memsize) / 1024 / 1024 / 1024 ))
(( GB >= 16 )) || stop "This Mac has ${GB} GB of memory; Study Buddy needs at least 16 GB (24 GB recommended)."
(( GB >= 24 )) || say "This Mac has ${GB} GB of memory. It will work, but replies are slower and other apps may feel sluggish while a child studies."
command -v brew >/dev/null || stop "Homebrew is needed first. Install it from https://brew.sh (one command in Terminal), then run this again."

# ---------------------------------------------------------------- programs
NEED=(uv ollama)
(( NETWORK )) && NEED+=(caddy mkcert)
TO_INSTALL=()
for p in $NEED; do command -v "$p" >/dev/null || TO_INSTALL+=("$p"); done   # keep tools you already have
if (( ${#TO_INSTALL} )); then
  say "Installing with Homebrew: ${TO_INSTALL[*]}…"
  brew install --quiet $TO_INSTALL
fi

if ! curl -sf http://127.0.0.1:11434/api/version >/dev/null; then
  say "Starting Ollama (runs the AI models on this Mac; nothing is sent to the internet)…"
  brew services start ollama >/dev/null
  for _ in {1..30}; do curl -sf http://127.0.0.1:11434/api/version >/dev/null && break; sleep 1; done
fi
curl -sf http://127.0.0.1:11434/api/version >/dev/null || stop "Ollama didn't start. Try 'brew services restart ollama', then run this again."

MISSING=()
for m in $MODELS; do ollama list | awk '{print $1}' | grep -qx "$m" || MISSING+=("$m"); done
if (( ${#MISSING} )); then
  FREE_GB=$(df -g "$HOME" | awk 'NR==2 {print $4}')
  (( FREE_GB >= 20 )) || stop "Free up some disk space first: the AI models need about 13 GB and only ${FREE_GB} GB is free."
  say "Downloading the AI models (about 13 GB the first time; this can take a while)…"
fi
for m in $MODELS; do ollama pull "$m"; done   # also fetches updates to models already here

say "Setting up Study Buddy…"
cd "$REPO"
uv sync --quiet
uv run --quiet ai-tutor check-content
mkdir -p "$DATA/logs" "$AGENTS" "$HOME/TutorLibrary"

# ---------------------------------------------------------------- background service
UV="$(command -v uv)"
cat > "$AGENTS/com.studybuddy.app.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.studybuddy.app</string>
  <key>ProgramArguments</key><array><string>$UV</string><string>run</string><string>--project</string><string>$REPO</string><string>ai-tutor</string><string>serve</string></array>
  <key>WorkingDirectory</key><string>$REPO</string>
  <key>RunAtLoad</key><true/><key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>$DATA/logs/app.log</string>
  <key>StandardErrorPath</key><string>$DATA/logs/app.log</string>
</dict></plist>
PLIST
restart_agent com.studybuddy.app "$AGENTS/com.studybuddy.app.plist"

if (( NETWORK )); then
  "$REPO/deploy/install.sh"   # HTTPS proxy and certificate for the other computers
fi

for _ in {1..30}; do curl -s -o /dev/null http://127.0.0.1:8765/login && break; sleep 1; done
curl -s -o /dev/null http://127.0.0.1:8765/login || stop "Study Buddy didn't start. The log is at $DATA/logs/app.log."
if [[ "$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8765/setup)" == "200" ]]; then
  PAGE="http://localhost:8765/setup"     # first install: create the accounts
else
  PAGE="http://localhost:8765/parent"
fi

say "Study Buddy is running and starts by itself whenever you log in to this Mac."
echo "   Parent pages:  http://localhost:8765/parent"
echo "   Children:      http://localhost:8765  in a browser on this Mac"
(( NETWORK )) && echo "   Other computers at home: see the address printed above"
echo "   To update later:  cd $REPO && git pull && ./install.sh"
open "$PAGE"
