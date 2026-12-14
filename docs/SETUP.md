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

   One student account per child, with her school grade (Grade 4 and below get the younger-child
   tutor: simpler words, two hints before a worked example, Childline 1098 in the wellbeing message):

   ```bash
   uv run ai-tutor add-user <older-name> --role student --grade 9
   ```

   ```bash
   uv run ai-tutor add-user <younger-name> --role student --grade 4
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

Copy `~/.ai-tutor/study-buddy-ca.pem` from the Mac to her desktop (USB stick or email). It's the
public certificate only. Never copy anything from `~/.ai-tutor/ca/` or `~/.ai-tutor/certs/` — those
hold private keys.

Then, in her own account (no sudo needed):

1. In Chrome, open `chrome://certificate-manager`.
2. **Local certificates → Custom → Installed by you → Trusted certificates → Import**, and pick
   `study-buddy-ca.pem` (set the file filter to *All files* if it's hidden).
   On older Chrome: Settings → Privacy and security → Security → Manage certificates →
   **Authorities** → Import, and tick *Trust this certificate for identifying websites*.
3. Quit every Chrome window, reopen, go to `https://<mac-ip>:8443`, and bookmark it.

Her account doesn't need (and shouldn't have) admin rights. Removing the certificate only locks
her out of the tutor; the guardrails all run on the Mac.

<details><summary>Terminal alternative (needs <code>libnss3-tools</code>, which needs sudo to install)</summary>

```bash
certutil -d sql:$HOME/.pki/nssdb -A -t "C,," -n "Study Buddy" -i ~/Downloads/study-buddy-ca.pem
```
</details>

## For a child using this Mac

**With a parent beside her (simplest):** in your own account, open **http://localhost:8765** in a browser you
don't use for the parent dashboard (e.g. Safari for her, Chrome for you). Both live on the same address, so one
browser would swap between her login and yours. No certificate is needed: nothing leaves the Mac.

**If she ever uses it on her own:** give her **her own macOS account** (System Settings → Users & Groups → Add User, type *Standard*) rather than
using yours. That keeps your files, Terminal and the tutor's database out of reach, and lets you add Screen Time limits.

In her account:

1. Copy `~/.ai-tutor/study-buddy-ca.pem` from your account to hers (AirDrop to yourself, or a USB stick), and
   double-click it. Keychain Access opens and adds it to her **login** keychain.
2. In Keychain Access find **mkcert …** under *login → Certificates*, double-click it, open **Trust**, set
   *When using this certificate* to **Always Trust**, close the window and enter her own macOS password.
   No administrator password is needed.
3. Bookmark **https://localhost:8443** in her browser and sign in with her Study Buddy account.

On her own account, use `https://localhost:8443`, not `:8765`: it goes through Caddy, which hides the parent pages from her.

## Textbooks for each grade

Grade 9 books stay where they are (`math/`, `science/`, `advanced/…`). Every other grade gets its own folder,
one subfolder per subject:

```
~/TutorLibrary/Class4/math/      NCERT Grade 4 Maths chapter PDFs
~/TutorLibrary/Class4/evs/       NCERT Grade 4 EVS chapter PDFs
~/TutorLibrary/Class4/english/   NCERT Grade 4 English chapter PDFs
```

Then Library → Rescan → Approve. Each child only ever sees chapters for her own grade.

## Day to day

| What | Where |
|---|---|
| Logs, flags, usage | http://localhost:8765/parent |
| Add new textbooks | drop PDFs into `~/TutorLibrary/...`, then Library → Rescan → approve |
| Study hours and current chapter (per child), alerts | Settings |
| Service logs | `~/.ai-tutor/logs/` |

After changing prompts or models, re-run the guardrail tests before she uses it again:

```bash
uv run python evals/redteam.py
```
