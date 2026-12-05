# Pryvate with Pip — private preview

This is a single-user, local-only preview, not a production or public-internet service. The website offers Pip's broker search, optional candidate review, offline email heuristics and optional local Ollama explanation. It retains the existing manual request-drafting tool. It can also send a Whitepages privacy request from Pip’s existing Mailcow mailbox only after an explicit review and confirmation. It does not remove records or support accounts.

## Run on Polaris

Requires Python 3.10 or newer. From this folder, run `python3 server.py --mailcow-mail` to enable email and enter the Pip Mailcow mailbox password at the hidden prompt. It remains in process memory, not in the app’s files or command arguments. Without the switch, previews work but sending is disabled. The SMTP connection requires verified STARTTLS on localhost port 587 for `mail.crystal-kitsune-studios.com`. Use Pip’s mailbox password, not the relay password. Do not paste passwords into chat. SearXNG needs to be running separately on `127.0.0.1:8888` for SearXNG search. For the optional Tavily provider, start with `python3 server.py --mailcow-mail --tavily` and enter the API key at the hidden prompt; it stays in the process's memory and is not written by the app. The key is never requested in the website or command arguments. Verify Tavily's terms and privacy practices before using it; searches can cost API credits and send a name and optional location to Tavily and potentially its upstream index providers. Do not put credentials in chat.

To access from Bazzite, leave the server running and open a second local terminal:

```sh
ssh -N -L 127.0.0.1:8765:127.0.0.1:8765 polaris
```

Keep the tunnel open and visit `http://127.0.0.1:8765/` on Bazzite. Close the tunnel when finished; press Ctrl+C at the server to stop it. The host and port in this preview are intentionally fixed.

The optional AI email explanation expects the previously configured `pip-ollama` container on `127.0.0.1:11435` with cloud disabled (`OLLAMA_NO_CLOUD=1`) and local `qwen3:1.7b` installed. The preview cannot independently verify the server's settings. Without AI, the heuristic email checker needs no Ollama. Neither mode opens links or scans attachments. Text is untrusted and model results are not a safety verdict. Names, email content, terminal, browser, upstream services, and operating system may retain data independently of this app. The app does not intentionally write request bodies or keys to logs or files.

**Ask Pip** sends your question to that same local Ollama service only when you submit it. You can optionally include dashboard state counts (without names or URLs), and/or the latest displayed search results with the search name, location and broker. Up to ten result titles and snippets are included, but not their URLs. No history is persisted by the assistant, and it has no tools to send requests or change the dashboard. Ollama and its host may retain data independently; verify its configuration before sharing sensitive information. Search results and AI advice are unverified, and the model can be manipulated by text in results. Review listings and official opt-out steps yourself.

## Boundaries

The server binds to loopback only, restricts accepted Host and Origin for JSON POSTs, has input-size and concurrency bounds, serves only explicitly allowed site files, and avoids request logs. These are limited safeguards, not a security audit. Other local users or applications with access to the server can still connect. The server has no authentication, robust abuse prevention, deployment hardening, public-facing TLS, multiuser isolation, or production monitoring. **Do not expose it via a public tunnel, reverse proxy, port forward, or DNS.** Design and review those controls before deployment. Never change the bind address to expose it.

Pip returns unverified candidate listings; they may concern other people. Verify the record and the official opt-out route yourself. A Whitepages email is sent only after you preview and explicitly confirm it. The message goes to `privacyrequest@whitepages.com`; Mailcow accepting it is not proof of delivery or deletion. Check Pip’s inbox for responses; Whitepages may require identity verification or proof of authorization. If an error says delivery is uncertain, inspect mail logs before trying again. Other brokers use their own processes (Spokeo uses its opt-out form). Zero results don't mean a listing doesn't exist. AI may be wrong or manipulated. Brokers may require their own forms, verification, or a signed authorization. Review personally identifying information before sharing.

## Tests

```sh
python3 -m unittest discover -s tests -q
```

The tests mock search providers, Ollama, and SMTP; no real opt-out emails are sent. They do not verify a production deployment, upstream coverage, or model quality. `LICENSE` is the Pip prototype's MIT license; website rights are not altered here.

## Local browser prototype

This separate, experimental prototype drives **only its own local mock page**. No real broker flow is enabled. The standalone command below is not connected to the public dashboard; the optional dashboard queue worker described in `public-app/README.md` uses this same fixed local mock only. The standalone command opens headed Chromium on the computer running it. For takeover, leave that window open, complete its challenge in the same window, click Verify, and return to the terminal. The program waits until you press Enter there. Review the mock listing in the terminal and type `yes` before submission. A mock receipt is not confirmation of a real request or removal.

On a computer with a working graphical display and supported Python:

```sh
python3 -m venv .venv-browser
.venv-browser/bin/pip install -r requirements-browser.txt
.venv-browser/bin/playwright install --no-shell chromium
.venv-browser/bin/python browser_prototype.py --manual
```

For an AI attempt, run without `--manual`. It sends the challenge image to Ollama on `127.0.0.1:11435` by default, using `qwen2.5vl:3b`; use `--model NAME` or `--ollama-port PORT` to configure it. Install a compatible local vision model separately. The model is not guaranteed to solve a challenge; unavailable, invalid, or unsuccessful responses lead to takeover. Only the challenge image goes to Ollama, but verify the model server's privacy settings: it may retain data independently. Ollama's model download is about 3.2 GB for this model and needs additional runtime memory.

`--vision-timeout SECONDS` (10-600, default 90) sets the wait per vision request. On a Raspberry Pi 4 (CPU only) the 3B vision model took over 400 s and timed out, so run Ollama on a GPU host and reach it through a loopback reverse tunnel (`ssh -N -R 127.0.0.1:11434:127.0.0.1:11434 worker`).

The browser context is fresh for each run, external navigation and requests are blocked, and no Playwright traces, screenshots, or form values are intentionally logged or saved. Chromium uses a temporary profile; operating-system crash artifacts and other local software may retain data. This prototype is not a multiuser security boundary: other local processes can reach its loopback server. Do not expose it, its model endpoint, or browser debugging interfaces to the internet. Real broker access, challenge compatibility, authorization, privacy, and browser isolation must be reviewed before any integration.

Run the mock-page tests with the same environment:

```sh
.venv-browser/bin/python -m unittest discover -s tests -p test_browser_prototype.py -v
```

## Dashboard, request log, and rechecks

- When a request is sent (or its delivery is uncertain), Pip records broker, name, place, listing URL and timestamps in
  `~/.pip/requests.json` (directory 0700, file 0600; override with `PIP_DATA_DIR`). Message bodies, passwords and keys are
  never stored. Delete the file to forget everything.
- The page's "Pip's dashboard" shows that log, rechecks listings, and reads Pip's inbox (read-only IMAP to Mailcow on
  127.0.0.1:993 with TLS verified against `mail.crystal-kitsune-studios.com`). Messages are shown as plain text only, and the
  receiving server's SPF/DKIM/DMARC result is shown when present. A message can be sent to the email reviewer with one click.
- Rechecks fetch only HTTPS person-listing URLs that Pip recorded, never follow redirects, and treat 404/410 as "gone". A page
  that loads is "live", but brokers can block bots or show a page for removed records, so open the link to confirm.
- Weekly checks: `mkdir -p ~/.config/systemd/user && cp deploy/pip-recheck.* ~/.config/systemd/user/`, edit the path in the
  service, then `systemctl --user daemon-reload && systemctl --user enable --now pip-recheck.timer`. Run
  `loginctl enable-linger $USER` so it runs when you are logged out. `python3 recheck.py --list` prints the log;
  `--force` checks everything now (at most once an hour per request).
- Address, property, and other non-person pages are not emailed. Whitepages lists property records among data it may keep.

## Publishing the public site

`python3 build_public.py` writes `public/` (index.html plus images): the draft builder only, with every Pip feature removed and
a strict Content-Security-Policy. Publish that folder as static files (see `deploy/Caddyfile`). Never expose `server.py`: it has
no login, holds the Pip mailbox password, and its dashboard shows request history and replies. The build script and its tests
fail if Pip content or `/api/` calls end up in the public page.

## Broker checklist (web-form brokers)

Brokers that use their own forms (Spokeo and any you add) are tracked in the dashboard's "Other brokers" checklist. Pip never
submits these forms and never fetches their URLs; it stores the links, shows the steps, and tracks status:
not started, submitted, verify removal (3 days after submitting), removed, recheck due (90 days after confirming), reappeared.
Only Spokeo is preloaded, because its official page (https://www.spokeo.com/optout) is the only one verified so far. For any
other broker choose "Other broker" and paste the opt-out URL from that broker's own site (https only). To preload more, add an
entry to `BROKERS` in `checklist.py` with the verified official URL and steps. Search results on spokeo.com get an
"Add to checklist" button. Entries live in the same `~/.pip/requests.json` log.
