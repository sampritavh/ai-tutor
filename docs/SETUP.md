# Study Buddy — setup

Everything runs on one Mac: the AI models, the app and all the children's data. By default children use it in a
browser on that Mac. Optionally, other computers at home (any OS, with Chrome) can use it over HTTPS:

```
child's Chrome ──HTTPS :8443──▶ Caddy ──▶ app (127.0.0.1:8765) ──▶ Ollama (127.0.0.1:11434)
                                       ▲
your browser on this Mac ──http://localhost:8765/parent
```

Ollama and the app listen on this Mac only. The only thing on the network is Caddy, and Caddy
returns 404 for every `/parent` page.

## Install (one Mac)

```bash
./install.sh
```

It checks the Mac, installs uv and Ollama with Homebrew, downloads the AI models (about 13 GB), starts Study Buddy
as a background service that comes back after every restart, and opens the setup page in your browser. There you
create the parent account and the children's accounts, then upload chapter PDFs on the Library page. Running it
again is safe: it updates the code and models and keeps accounts, books and settings.

Children use http://localhost:8765 in a browser on this Mac. Parent pages are at http://localhost:8765/parent and
need the parent password. Add children, change their grade, pronoun, password and study hours on the Settings page.

What each grade gets (set in `content/grades.yaml`):

| Grades | Tutor | Worksheets & tests |
|---|---|---|
| 1–2 | very simple words, 2 hints, Childline 1098 | yes: multiple choice, true/false, fill in the blank |
| 3–5 | simple words, 2 hints, Childline 1098 | yes |
| 6–7 | clear English, 3 hints, Childline 1098 | yes |
| 8 and up | 3 hints, Tele-MANAS 14416 | yes |

Accounts can also be made in Terminal (for example after a forgotten parent password):

```bash
uv run ai-tutor add-user <name> --role student --grade 4 --pronoun she
```

```bash
uv run ai-tutor add-user parent --role parent
```

**Phone alerts** (optional): if a child seems upset or keeps trying to get around the rules, Study Buddy can ping your
phone. Install the *ntfy* app, subscribe to the topic shown on the parent Settings page, and press *Send a test alert*.

## Optional: children on other computers at home

1. **Start the HTTPS proxy as well** (re-run if the Mac's Wi-Fi IP ever changes):

   ```bash
   ./install.sh --home-network
   ```

2. **Keep the Mac awake while plugged in.** This only changes behaviour on the charger; on battery
   it still sleeps normally:

   ```bash
   sudo pmset -c sleep 0
   ```

3. **Turn on the firewall**: System Settings → Network → Firewall → on. When macOS asks whether
   `caddy` may accept incoming connections, choose **Allow**. Nothing else needs to be reachable.

4. **Give the Mac a fixed IP on your router** (DHCP reservation for this Mac's Wi-Fi). Otherwise
   her bookmark breaks when the IP changes.

### On the other computer (Chrome)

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

This needs the HTTPS proxy, so install with `./install.sh --home-network`. Then, in her account:

1. Copy `~/.ai-tutor/study-buddy-ca.pem` from your account to hers (AirDrop to yourself, or a USB stick), and
   double-click it. Keychain Access opens and adds it to her **login** keychain.
2. In Keychain Access find **mkcert …** under *login → Certificates*, double-click it, open **Trust**, set
   *When using this certificate* to **Always Trust**, close the window and enter her own macOS password.
   No administrator password is needed.
3. Bookmark **https://localhost:8443** in her browser and sign in with her Study Buddy account.

On her own account, use `https://localhost:8443`, not `:8765`: it goes through Caddy, which hides the parent pages from her.

## Textbooks for each grade

The easy way: parent pages → **Library** → pick the grade and subject → choose the chapter PDFs → **Upload**, then
**Approve** the chapters once they're indexed. Download NCERT books from ncert.nic.in (Textbooks → class → book →
download the chapters, or the whole book as a zip and unzip it).

Uploads are saved into one folder per grade, one subfolder per subject, and you can also copy PDFs there directly
and press **Rescan**:

```
~/TutorLibrary/Class2/math/             Grade 2 Maths chapter PDFs
~/TutorLibrary/Class4/evs/              Grade 4 EVS (The World Around Us)
~/TutorLibrary/Class6/social_science/   Grade 6 Social Science
~/TutorLibrary/Class9/advanced/math/    a second book series for a grade (CBSE Advanced Level)
```

Subject folders: `math`, `english`, `evs` (Grades 3–5), `science` and `social_science` (Grade 6 up). Then
Library → Rescan → Approve. Each child only ever sees chapters for their own grade.

If you set Study Buddy up before December 2026, Grade 9 books sat directly in `math/`, `science/` and `advanced/`.
Move them into `Class9/` (conversations and worksheets stay linked):

```bash
uv run ai-tutor migrate-library
```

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
