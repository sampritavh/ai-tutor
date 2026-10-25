# Study Buddy — setup

Everything runs on the MacBook. Her Ubuntu desktop only needs Chrome.

```
her Chrome ──HTTPS :8443──▶ Caddy ──▶ app (127.0.0.1:8765) ──▶ Ollama (127.0.0.1:11434)
                                       ▲
your browser on this Mac ──http://localhost:8765/parent
```

Ollama and the app listen on this Mac only. The only thing on the network is Caddy, and Caddy
returns 404 for every `/parent` page.

## One-time, on the Mac

1. **Accounts**, from the repo (`~/projects/ai-tutor`):

   ```bash
   uv run ai-tutor add-user parent --role parent
   ```

   ```bash
   uv run ai-tutor add-user <her-name> --role student
   ```

2. **Start the services** (re-run if the Mac's Wi-Fi IP ever changes):

   ```bash
   ./deploy/install.sh
   ```

3. **Keep the Mac awake while plugged in.** This only changes behaviour on the charger; on battery
   it still sleeps normally:

   ```bash
   sudo pmset -c sleep 0
   ```

4. **Turn on the firewall**: System Settings → Network → Firewall → on. When macOS asks whether
   `caddy` may accept incoming connections, choose **Allow**. Nothing else needs to be reachable.

5. **Give the Mac a fixed IP on your router** (DHCP reservation for this Mac's Wi-Fi). Otherwise
   her bookmark breaks when the IP changes.

6. **Phone alerts**: install the *ntfy* app, subscribe to the topic shown on the parent Settings
   page, and press *Send a test alert*.

## One-time, on her Ubuntu desktop (Chrome)

Copy `~/.ai-tutor/study-buddy-ca.pem` from the Mac to her desktop (USB stick or AirDrop-to-phone),
then in a terminal on her machine:

```bash
sudo apt install -y libnss3-tools
```

```bash
certutil -d sql:$HOME/.pki/nssdb -A -t "C,," -n "Study Buddy" -i ~/Downloads/study-buddy-ca.pem
```

Restart Chrome, open `https://<mac-ip>:8443`, and bookmark it. Make sure she's *not* an admin on
that machine if you don't want her able to remove the certificate or poke around.

The CA private key stays on the Mac in `~/.ai-tutor/ca/` — never copy that file.

## Day to day

| What | Where |
|---|---|
| Logs, flags, usage | http://localhost:8765/parent |
| Add new textbooks | drop PDFs into `~/TutorLibrary/...`, then Library → Rescan → approve |
| Study hours, current chapter, alerts | Settings |
| Service logs | `~/.ai-tutor/logs/` |

After changing prompts or models, re-run the guardrail tests before she uses it again:

```bash
uv run python evals/redteam.py
```
