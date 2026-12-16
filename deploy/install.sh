#!/bin/zsh
# Installs Study Buddy as two background services (the app and the Caddy HTTPS proxy)
# that start at login. Re-run after the Mac's LAN IP changes.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
DATA="$HOME/.ai-tutor"
CERTS="$DATA/certs"
AGENTS="$HOME/Library/LaunchAgents"
LAN_IP="${1:-$(ipconfig getifaddr en0)}"
UV="$(command -v uv)"
CADDY="$(command -v caddy)"
mkdir -p "$CERTS" "$DATA/logs" "$AGENTS"

# Restart a background service. launchctl's bootout returns before the old copy has fully stopped, and starting
# it again too soon fails with "Bootstrap failed: 5", so wait for it to go and retry the start.
restart_agent() {
  local label="$1" plist="$2" domain="gui/$(id -u)"
  launchctl bootout "$domain/$label" 2>/dev/null || true
  for _ in {1..20}; do launchctl print "$domain/$label" >/dev/null 2>&1 || break; sleep 0.5; done
  for _ in {1..5}; do launchctl bootstrap "$domain" "$plist" 2>/dev/null && return 0; sleep 1; done
  launchctl bootstrap "$domain" "$plist"   # last try, showing the error
}

# A private certificate authority just for this app. It is NOT added to this Mac's trust store;
# only her Chrome needs to trust it (see docs/SETUP.md).
export CAROOT="$DATA/ca"
mkcert -cert-file "$CERTS/tutor.pem" -key-file "$CERTS/tutor-key.pem" "$LAN_IP" localhost 127.0.0.1 2>/dev/null
cp "$CAROOT/rootCA.pem" "$DATA/study-buddy-ca.pem"
chmod 600 "$CERTS/tutor-key.pem" "$CAROOT/rootCA-key.pem"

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

cat > "$AGENTS/com.studybuddy.caddy.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.studybuddy.caddy</string>
  <key>ProgramArguments</key><array><string>$CADDY</string><string>run</string><string>--config</string><string>$REPO/deploy/Caddyfile</string><string>--adapter</string><string>caddyfile</string></array>
  <key>EnvironmentVariables</key><dict>
    <key>TUTOR_LAN_IP</key><string>$LAN_IP</string>
    <key>TUTOR_CERT_DIR</key><string>$CERTS</string>
    <key>XDG_DATA_HOME</key><string>$DATA/caddy</string>
  </dict>
  <key>RunAtLoad</key><true/><key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>$DATA/logs/caddy.log</string>
  <key>StandardErrorPath</key><string>$DATA/logs/caddy.log</string>
</dict></plist>
PLIST

for svc in app caddy; do
  restart_agent "com.studybuddy.$svc" "$AGENTS/com.studybuddy.$svc.plist"
done

echo "Study Buddy is running."
echo "  Her desktop:  https://$LAN_IP:8443"
echo "  On this Mac, from a child's own macOS account:  https://localhost:8443"
echo "  Parent (this Mac only):  http://localhost:8765/parent"
echo "  CA certificate for her Chrome:  $DATA/study-buddy-ca.pem"
