# Pryvate account app

This is a separate account app, not the single-user preview. Review the privacy notice and deployment
configuration before making changes to the public service.
The existing `preview/server.py` and its shared mailbox and request log must never be exposed publicly.
The linked policy draft is `preview/site/privacy.html`; the static website build copies it alongside
the public homepage. The published page remains a draft: confirm the contact inbox, retention practices,
and legal requirements with the responsible operators and counsel before treating it as final.

The app uses Supabase email/password accounts, user-owned checklist rows, Tavily search, and an
opt-in AI explanation. The shared Pip mailbox, automatic sends, and private request history are not
available to public users. Manual dashboard search sends the entered name, city, and state to Tavily
and its search partners with explicit per-search consent. The optional address, birth date, and phone
number stay in the browser and are compared against returned titles and snippets, not sent with these
searches. A matching detail does not verify identity. Search details are cleared from the form when sent
and are not saved to the matching profile. Providers may retain the name and location. Direct API clients
and opt-in weekly searches can still send additional fields under their separate consent flows.
Optional AI
requests send the supplied text to the configured Ollama instance. Users must explicitly consent.
Search supports a limited public-web query, a broker-domain query, both together, or a single broker.
The dashboard defaults to the broker-domain query. Results from other sites are labeled separately
and do not have a broker checklist review button; users can still add entries manually.
The broker-domain query filters Tavily's index to the domains in `BROKER_SEARCH_DOMAINS`, including
sites reported by other services as possible data-broker sources. Inclusion is not verification of
the site or any listing, or a guarantee each site is indexed, available, or searched; it does not
establish an official removal process. The dashboard divides the broker list into six groups and sends
one Tavily query per group, using up to six daily search allowances and six Tavily credits; each query
returns at most 20 results. The combined option adds one public-web query, allowance and credit.
Individual broker and public-web searches use one query each. The dashboard waits and retries up to
twice per search when the API's per-account minute limit is reached; other rate limits and daily quota
failures stop the search and show partial results. It cannot search the entire internet. Results are unverified
and may be incomplete. The dashboard lists results with the searched name in the title or URL first;
results mentioning the name only in a snippet remain available in a separate expandable section.
Results without the searched name are counted but hidden. Hidden results can still include real
listings. The matching heuristic does not verify identity and may miss name variants. The checklist review shortcut is limited to name-in-title-or-link
results from listed brokers; other verified listings can be added manually. Users must verify matches
and follow each broker's official opt-out process.
The checklist review button only pre-fills the broker host and listing URL; it does not add an entry,
verify a match, identify the official opt-out page, or submit a removal request.
The test shared-mailbox flow asks for the user's residence state independently of the listing.
`preview/privacy_states.json` contains a dated state-law reference; routing sends California users to
DROP guidance. Fresh, source-backed Whitepages entries add conditional state-specific wording and a
qualified deletion response period to the reviewed draft. Iowa and Utah wording limits statutory
deletion to data the consumer provided. Non-California requests use the recipient specified in the
Whitepages consumer-rights policy, and follow-ups retain the reviewed recipient. Exceptions,
verification and signed agent permission may apply. Unsupported combinations do not assert a right
or deadline; some require applicability review and others use the broker's suppression process.
Expired reference data does not produce legal wording. The policy and legal wording still require
independent legal and operational review.
The optional breach-monitoring test feature sends a verified email address to Have I Been Pwned
(HIBP) for an initial check and subsequent weekly checks. HIBP Core receives the full email address,
and its API excludes sensitive and retired breaches. A user must explicitly consent and verify
control of each address using a time-limited code before any lookup. Up to five addresses are
supported; stopping an address deletes its saved results, though backups and providers may retain
copies. A user-marked review status does not establish that a breach was remediated, and no
notifications are sent. Addresses, codes and breach results are encrypted in the shared test
database; account IDs, schedules and status metadata are not.

The feature is off by default. To configure it for the existing shared-mailbox test allowlist,
provide a paid HIBP Core key in a private 32-hex-character secret file using `PRYVATE_HIBP_KEY_FILE`
and set `PRYVATE_BREACH_MONITOR_ENABLED=1`. Shared-mailbox storage, the account ownership guard,
and the local Mailcow sender are required. No account is enrolled by enabling the service. The
worker runs at most one lookup per minute; a failed check is shown as failed rather than as a clean
result. Verify HIBP terms, plan limits, delivery, retention, privacy disclosures, and the complete
verification workflow before deployment or broader release.
If the legal reference expires or changes after a draft is prepared, sending that draft is blocked;
the user must contact the privacy team rather than send wording that has not been re-reviewed.
For a checklist entry named Spokeo with a supported HTTPS profile URL, the dashboard provides a
review and manual handoff: the user checks the listing and confirms authorization before opening
Spokeo's official form. The user enters the displayed profile URL and an accessible email address,
completes any CAPTCHA, submits the form, and follows Spokeo's confirmation email. The dashboard does
not submit the form, handle verification emails or update the checklist for this handoff. Its shared
inbox view omits links, so it cannot complete email confirmation. The user updates checklist status
manually; neither form submission nor a status change verifies removal.
The local test-only shared-mailbox flow can also request Spokeo opt-out assistance by email; Spokeo may
require its official form and verification. This is not a confirmed removal or a validated broker
integration. TruePeopleSearch, FastPeopleSearch and PeopleFinders still require their own processes;
their forms and CAPTCHA or verification are not bypassed.
When a shared-mailbox reply needs review, the owning test account can fetch a bounded text-only view
from the shared inbox on demand. HTML is rendered as inert text, URL literals and attachments are
omitted, links are not opened, and replies are not copied into the encrypted request database. If
malformed MIME prevents safe body parsing, the dashboard shows reply headers and omits the body and
attachments.
After reading a reply, the owner can explicitly record a state-based rejection. The state and
confirmation are stored in the encrypted request, and the rejection status is unencrypted metadata.
Future requests from that account for the same broker and state, including existing unsent drafts,
cannot be sent through this flow; new preparations direct the user to the broker's official
suppression process. Replies are not authenticated or
automatically classified; a user's confirmation is not proof of a broker's identity or legal position.
For older requests without a saved residence state, the user must enter the state where they lived
when the request was made; it is never inferred from the listing.
Experimental mailbox and matching-profile controls are hidden until an authenticated capability check
confirms the account is allowlisted. The API independently enforces the allowlists; hiding controls
is not an authorization boundary. A failed capability check hides the controls.

## Local UI

Requires Node.js. Copy `.env.example` to `.env`, then run `npm install` and `npm run dev`. These
variables are **public client configuration**; use only the publishable or legacy anon key and the
Turnstile site key, never a secret or service-role key. Configure Supabase Auth's site URL and redirect allowlist for the
intended origin (`https://app.pryvate.me`) and any development origin. Keep email confirmation enabled.
Signup confirmation and password recovery use PKCE; open the email link in the same browser and device
that requested it. Links issued before PKCE was enabled cannot sign a user in; request a fresh link.
For public signups and password resets, configure a custom SMTP sender in Supabase; its default sender
is restricted to project team addresses and is not suitable for production.
The main site's account links open `/?signup=1` for the create-account view. Signed-in users can
open Account to see their email, change their password, or find the account-deletion contact.
Signup asks users to confirm their password and then directs them to verify their email. After
verification, an optional name and location can prefill the search form without saving a profile or
sending a search; the user must review and consent separately. The browser stores the signup email
locally until this step is completed or skipped so it only appears for the matching account.
The signup password-strength estimate runs locally and is advisory; it does not check leaked passwords.
Getting-started steps are marked by the user and synced to their account; their onboarding questions
can be reopened from the dashboard. Apply `migrations/20261206-getting-started.sql` after the MFA
migration and before deploying this dashboard. Run `test/getting-started-rls.sql` in a transaction
against the new table to verify isolation before enabling it.
Checklist follow-up dates are saved with the user's entries and shown in the dashboard; they do not
send notifications. Search, filters, counts and suggested next steps apply to the most recent 200
entries loaded in the dashboard. For an existing deployment, apply
`migrations/20261124-follow-up-date.sql` before deploying this dashboard.

The local 2FA changes support optional authenticator-app TOTP enrollment, sign-in challenges and
removal in Account. Apply `migrations/20261202-optional-mfa.sql` before deploying the matching API
and frontend: it enforces verified MFA for enrolled accounts on checklist RLS and supplies the
authenticated check used by the API. The function is security-definer because authenticated users
cannot directly read the private `auth.mfa_factors` table; it only returns the current user's
authorization result. To test without retaining changes, start a transaction, run the migration's
statements **without** its `begin` and `commit`, run `test/mfa-check.sql`, then roll back. Verify
enrollment, sign-in, password recovery, factor removal, and API access using a real test account
before enabling this publicly.

Users must securely back up their authenticator. Password reset does not bypass an enrolled factor;
there are no Pryvate recovery codes or established identity-verification process for lost factors,
so a user who loses their authenticator may permanently lose access. Do not promise account recovery.

The experimental, test-account-only account page can connect Google and Microsoft mailboxes via
OAuth, show up to ten recent sent-message headers, and manually link a sent conversation to a user's
checklist entry. Links are associated with a 14-day reminder date, but do not send notifications.
While signed in, a test user can explicitly check a linked conversation for a later message. The
check revalidates checklist ownership, stops the link when it finds a later message, and fails closed
if the provider cannot supply complete data. It does not run automatically or distinguish replies
from other later messages.
An Outlook connection and manual checks have been deployed only for the allowlisted test account.
The experimental opt-in worker is deployed for the allowlisted test account only. It requires the
restricted PostgreSQL ownership guard in `migrations/monitor-ownership.sql`, a private monitor
database connection, and `requirements-monitor.txt`. The guard holds account and checklist row
locks through each mailbox check; cancellation and disconnection wait for in-flight checks in the
single API process. Existing links remain unmonitored until their owners explicitly opt in.
Set `PGSSLROOTCERT` for both setup and the worker to the Supabase CA certificate downloaded from
the project's Database Settings; PostgreSQL connections use `verify-full` and must verify the hostname.
The worker also removes local mailbox and follow-up records for accounts confirmed deleted; database
errors leave records intact. Restricted login, TLS, deletion locks, isolated cleanup and local restart
behavior have been checked; end-to-end Outlook monitoring remains to be verified. Database
connection loss during an external mailbox request can release database locks before the request
returns; cross-system access and deletion cannot be perfectly atomic.

The shared-mailbox implementation is disabled by default and is deployed only for the existing
allowlisted test account. A synthetic self-addressed Mailcow test exercised initial sending,
threaded follow-up delivery, inbox detection, and the 14-day schedule using an advanced test clock.
An actual 14-day wait and real broker follow-up have not been verified. It is separate from linked Outlook conversations and must remain restricted
to explicitly allowlisted test accounts. Do not expose the single-user preview mailbox or its ledger.
Test users may authorize and review a Whitepages request for an owned checklist entry. Pip sends it to
the fixed Whitepages address and checks the inbox for messages referencing the original or follow-up.
She sends at most one follow-up after 14 days if no reply needs review. Matching headers are untrusted:
there is no trusted acknowledgment verifier, so **every matched reply, including acknowledgments,
pauses the follow-up for manual review**. Uncertain or interrupted deliveries are not retried.
Two previously authorized Whitepages acknowledgments passed cryptographic DKIM verification in
private inspection, but that alone does not establish that a reply is an acknowledgment or that it
needs no action. The live worker does not yet automatically classify them.
The worker continues checking after a follow-up until cancelled or a reply needs review; it cannot
adopt existing manually sent messages or verify removal. A separate worker visits the validated
Whitepages listing URL three days after sending and approximately weekly thereafter. HTTP results
appear only as hints: a 404 does not prove removal, and a page returning after a 404 does not prove
the person's listing reappeared. A synthetic Whitepages check returned HTTP 403, so checks may remain
inconclusive. Inconclusive checks are retried after one day. Messages
without recognizable thread headers or outside INBOX may be missed. Do not enable this for public
users until those limitations, abuse controls, privacy, and provider verification are addressed.

The shared request body is encrypted locally; identifiers and status metadata are not. Cancellation
stops future work but does not erase sent mail or the stored request. Account cleanup deletes local
records only after a database-confirmed account deletion; backups and broker mail are not erased.
An exclusive filesystem lock prevents two processes from owning the outbox at once. The existing
PostgreSQL connection-loss limitation applies during both mailbox checks and sends.
After Mailcow accepts a Pip request, the linked checklist entry is marked Submitted using the
authenticated user's Supabase session. If that update fails, the dashboard reports the partial
success and asks the user to update the checklist manually; email delivery and removal remain
unconfirmed.

Allowlisted test users may optionally save their own names, locations, addresses, birth date and phone in an encrypted
matching profile and delete it from the dashboard. Account-confirmed cleanup also removes profiles.
Account identifiers remain unencrypted, and older backups can retain deleted data. Profiles are not
used for automatic matching or removal: search snippets cannot establish identity, and Whitepages
blocked a test listing check. A user can copy the first listed name and location into the existing search
form, which requires separate consent before sending those fields to Tavily; addresses are not sent.

An additional weekly public-web search is disabled by default. In a controlled test deployment only,
set `PRYVATE_WEEKLY_SEARCH_ENABLED=1` alongside the shared test service, restricted account guard, and
Tavily key. A separate opt-in sends the first saved name, location and address and any saved birth date
and phone to Tavily and its partners every seven days, using an encrypted snapshot of the confirmed
profile. The latest results are encrypted and replaced on each attempt. Search attempts consume the
existing daily quota; failures are reported and are not retried until the next weekly interval. The
worker holds the account ownership guard during the call; stopping or deleting a profile waits for an
in-flight search and deletes the snapshot and results. Account deletion cleanup also removes them.
Providers and backups may retain copies. Search results are incomplete and unverified, never trigger
removal or resubmission, and must be reviewed by the user. Changes to the saved profile are not used
until the user stops and re-enables searches. This worker and its retention need independent security
and privacy review before wider use.

Before finalizing the privacy-policy draft, the operator and counsel must confirm:

- Delivery to `privacy@pryvate.me`, the deletion workflow, identity verification, and response deadlines.
- Retention and deletion periods for Supabase, encrypted local databases, logs, backups, Mailcow, and
  broker correspondence, including any copies outside Pryvate's control.
- Tavily, Cloudflare, Supabase, email-provider, and Ollama processing and retention terms, including
  whether current production logging or provider settings affect the no-training statement.
- Applicable notices, user rights, contact details, and the legal basis for each feature and jurisdiction.

### Account deletion support procedure

The CKS customer support team monitors `privacy@pryvate.me`. Dashboard self-service deletion is
disabled by default and has not been deployed or tested against a real Supabase project. Do not
enable it before independent security review, a complete storage inventory and an end-to-end test
with an authorized disposable account.

The implementation is restricted to an explicit test-account allowlist. It requires a fresh password
sign-in and, when enrolled, a fresh authenticator challenge. It blocks other API work for that
account, refuses deletion while in-process work is active, requires
connected mailboxes to be disconnected, and removes configured local account data after Supabase
confirms account deletion. Users must revoke provider access separately. Active or uncertain
browser jobs can require support intervention. Backups and copies already sent to providers or brokers
are not deleted by this workflow.

Only a single API instance may run: all existing and legacy instances must be stopped before it is
started. Its lock prevents two deletion-enabled processes sharing the same journal, but cannot fence
a process using another journal or an older version. The operator must verify that *all* live and
historical account stores are configured on this instance and that no separate worker can retain or
write account data outside the coordinated stores. Do not rely on an unset feature flag as evidence
that an old database or external worker contains no data. Protect and review database backups,
Supabase Storage ownership, shared mailbox messages, provider grants and copies separately.

After review, enable only with `PRYVATE_DELETION_ENABLED=1`,
`PRYVATE_DELETION_SINGLE_INSTANCE=1`, `PRYVATE_DELETION_INVENTORY_CONFIRMED=1`,
`PRYVATE_DELETION_KEY_FILE` pointing to a private regular file containing the Supabase administrator
key, `PRYVATE_DELETION_JOURNAL` pointing inside a private directory, and
`PRYVATE_DELETION_TEST_USERS` containing comma-separated, explicitly authorized test-account UUIDs.
The key can delete any
account: restrict access, never put it in the frontend or Git, and rotate it if exposed. The journal
and its lock are private files. A pending journal entry indicates an interrupted or uncertain
deletion and blocks that account's API access after restart. An authorized operator must verify
whether the correct Supabase account was deleted, stop its work, clean and verify every store, and
resolve the request before removing that entry; never assume a timeout meant deletion failed.

The following email-support procedure is proposed and must be exercised with a disposable test
account and confirmed by the responsible operators before it is relied on.

1. Record the request securely and identify the account in Supabase. Do not treat the From header,
   an account ID, or a request to change the account email as proof of ownership. Never ask for a
   password, an authenticator code, or a password-reset link.
2. Verify control of the registered email through a fresh, single-use random challenge sent to the
   address obtained from Supabase, not an address supplied in the request. Limit its lifetime and
   access, and invalidate it after use. If the registered mailbox is inaccessible or verification
   is uncertain, escalate; do not delete the account on unverified evidence.
3. Confirm the user's explicit request for permanent account deletion and explain that backups,
   messages already sent, and provider or broker copies may remain. Ask the user to disconnect
   connected mailboxes and revoke permissions with Google or Microsoft. Have an authorized operator
   stop any active test-feature monitoring and account-specific work before deletion.
4. An authorized operator verifies the account ID and deletes only that account through Supabase
   Authentication. Confirm the correct account is absent and its checklist and getting-started rows
   are gone. Deletion invalidates refresh sessions, but already-issued access tokens can remain valid
   until they expire. On failure or an uncertain result, investigate before retrying.
5. Verify cleanup of any account-specific local test data, including shared requests, profiles,
   weekly and breach searches, connected mail, follow-ups, and browser jobs. Existing cleanup
   workers cover some, not all, of these stores; unresolved records or in-flight work must be
   escalated rather than reported as fully deleted. Confirm the outcome to the user, including
   known remaining copies. Do not promise backup or third-party deletion that has not been verified.

For private testing only, `deploy/configure-shared-test.py` asks for the confirmed account ID,
explicit permission to send a test email to Pip's own mailbox, and the mailbox password with hidden
input. It verifies TLS, SMTP authentication on Mailcow's implicit-TLS port 465 and inbox delivery, then creates private files without
overwriting existing ones. It does not enable the service. When verified and ready to enable, configure
`PRYVATE_SHARED_DB`, `PRYVATE_SHARED_KEY_FILE`, `PRYVATE_SHARED_PASSWORD_FILE`, and the comma-separated
`PRYVATE_SHARED_TEST_USERS`, alongside the existing restricted monitor database configuration.
Keep the key, mailbox password, database, lock file, and backups private. Losing the key makes drafts
unreadable; key rotation is not implemented. Do not paste credentials into chat.
Disconnect removes locally stored credentials and invalidates pending authorization. It also attempts
to revoke Google access; if this fails, or for Microsoft, users must revoke the grant in their provider's
security settings. Microsoft disconnect deliberately does not revoke all of a user's sign-in sessions.
The experimental account cleanup has been checked with an isolated deleted test account.
It cannot erase independent backups or automatically revoke Microsoft grants. Do not enable the
connection feature for public users until deletion, revocation, backups, key management,
real-provider testing and provider verification requirements have been addressed. Google
`gmail.readonly` is a restricted scope and requires verification, potentially including a security
assessment.

The optional mail dependency is listed in `requirements-mail.txt`. To test privately, configure
`PRYVATE_MAIL_DB`, `PRYVATE_MAIL_KEY_FILE` (a private file containing exactly 32 random bytes),
`PRYVATE_MAIL_TEST_USERS` (comma-separated confirmed Pryvate account UUIDs), and
for each enabled provider `PRYVATE_MAIL_GOOGLE_CLIENT_ID` / `PRYVATE_MAIL_MICROSOFT_CLIENT_ID` and
the corresponding `PRYVATE_MAIL_GOOGLE_CLIENT_SECRET_FILE` /
`PRYVATE_MAIL_MICROSOFT_CLIENT_SECRET_FILE`. Secret files and the database must be mode 0600 in
directories accessible only to the service; never put credentials in the frontend or Git. Keep the
encryption key separate from the database, backed up securely, and protect backups. Database metadata
is not encrypted. Losing the key makes credentials unreadable; key rotation is not implemented.
The OAuth callbacks are `/api/mail/oauth/google/callback` and
`/api/mail/oauth/microsoft/callback` on `PUBLIC_ORIGIN`.
The optional `deploy/configure-mail-test.py` creates mode-0600 test configuration and a follow-up
database interactively without echoing client secrets. It requires existing private Pryvate config
and state directories, will not overwrite existing test files, and does not enable the service.
Never paste client secrets, refresh tokens, or the encryption key into chat. Only the explicitly
listed test users can use the mail API. The Account page displays the signed-in user's own account
UUID under “Account ID for support.”

The optional administrator panel is disabled unless `PRYVATE_ADMIN_ISSUER`,
`PRYVATE_ADMIN_AUDIENCE`, and the comma-separated `PRYVATE_ADMIN_EMAILS` allowlist are all set.
Its dependencies are listed in `requirements-admin.txt`. Before enabling it, configure a Cloudflare
Access self-hosted application protecting `app.pryvate.me/admin`, `app.pryvate.me/admin.js` and
`app.pryvate.me/api/admin`, with an explicit named-administrator policy and the same application
audience. Use the exact `https://<team>.cloudflareaccess.com` issuer and application audience from
Cloudflare; the origin independently verifies the signed Access assertion and email allowlist for
every admin request. Do not rely on the proxy or a client-supplied identity header alone. The origin
must remain private. Route `/admin*` to the API as shown in `deploy/Caddyfile`. The panel reports API
availability and aggregate mailbox counts; follow-up storage can be configured with
`PRYVATE_FOLLOWUP_DB` to list up to 100 pending entries and cancel them. The production follow-up
worker monitors opted-in test conversations but does not send follow-ups.
Cancellation is logged with the administrator identity and follow-up ID; protect and retain those logs
appropriately. Verify authorized and unauthorized access against the real Access policy before
relying on a deployment.

Run `schema.sql` in the Supabase SQL editor only after reviewing it. Before any public launch, test
with at least two separate confirmed accounts and verify that neither account can select, update,
delete, or insert rows belonging to the other; verify anonymous access is denied. Do not rely on
client-side filtering for isolation. Rows contain broker names and URLs and are deleted when the
corresponding auth user is deleted; establish an appropriate retention and privacy policy.
`test/rls-check.sql` exercises the RLS rules in a rolled-back transaction with temporary test users.

## API

`api.py` listens only on `127.0.0.1:8766`. It needs `SUPABASE_URL`,
`SUPABASE_PUBLISHABLE_KEY`, `PUBLIC_ORIGIN` (the exact HTTPS site origin), `PIP_QUOTA_DB` (a writable
SQLite file path), and either `TAVILY_API_KEY_FILE` or `TAVILY_API_KEY`. Store the Tavily key in a
protected server secret mechanism, not in the frontend or Git. It validates each access token with
Supabase and permits confirmed users only. The API limits users to ten requests per minute and persists
daily limits of 20 requests per account and 100 requests in total, resetting at midnight UTC. Failed
requests may count. The usage database contains account IDs and counts, not prompt or search contents;
old dates are removed when a request is processed. AI requests are limited to one at a time.

Supabase Auth uses Cloudflare Turnstile for signup, sign-in and password recovery. Its secret is stored
in Supabase Auth settings, not the frontend. The Cloudflare free-plan rate limit covers `/api/` paths
on all `pryvate.me` subdomains, at 10 requests per 10 seconds per IP and data center with a 10-second
block. This edge rule is not a precise global quota. Review abuse controls when traffic or plans change.
The optional `PIP_DEV_PROXY=1` Vite setting forwards `/api` to `127.0.0.1:8766` and rewrites its
origin to `https://app.pryvate.me` for local testing only. Never expose this development server.

The Ollama client connects to `127.0.0.1:11435` on Quasar through a dedicated SSH forward to Polaris.
The listener is bound to Polaris's Tailscale address, accepts a dedicated key from Quasar only, denies
shell access and permits forwarding only to Ollama. The deployment files contain the current host
addresses and user and must be adapted if they change. Do not expose Ollama to the internet.

AI requests use short authenticated polling requests, avoiding the Cloudflare proxy timeout. Jobs and
their results are held in memory, scoped to the requesting user and expire five minutes after completion.
A service restart loses outstanding jobs; the client reports an error. Only one AI job runs at a time.

## Experimental private Spokeo requests

The separate private-browser queue connects the test-account dashboard to an encrypted staging store
and a worker that starts one disposable container per approved request. The owner must verify the
listing and review the exact URL and email before approval. The browser attempts the reCAPTCHA
checkbox and can make up to two image-grid attempts using an explicitly configured local vision model.
Grid solving and the optional dashboard takeover are experimental and may not work with real or
changing reCAPTCHA challenges. A reported email receipt
does not mean removal: the user must open Spokeo's confirmation link in their own accessible inbox.
Pip's shared mailbox does not currently expose that link.

This integration is **not ready for production or real personal data**. Offline tests on Pulsar
exercised the pinned image with rootless Podman, Chromium sandboxing, the restricted proxy and a
synthetic 403 takeover. A disposable container alone is not a sufficient multiuser security boundary.
A read-only live form check through the
isolated browser returned HTTP 403; the real form and submission flow remain unverified. Do not
attempt to bypass access blocks. The worker derives a seccomp profile from the
operator-provided runtime baseline, allowing `chroot` so Chromium's user-namespace sandbox can run
while dropping all container capabilities. This worked in a local rootless Podman offline test, but
the modified policy and target host must be independently reviewed. Do not disable Chromium's sandbox
or relax container privileges.

The worker requires rootless Podman, starts each browser with `--network=none`, and passes it one
private inherited socket to a host-side HTTPS CONNECT proxy. The proxy permits only the listed
Spokeo, Google reCAPTCHA and related hosts on port 443, resolves each connection on the host and
rejects non-global and multicast IP addresses. Direct container traffic and access to host metadata
addresses are blocked in local synthetic tests. The proxy cannot inspect encrypted traffic, so its
destination check is not a complete domain-level isolation boundary (for example, shared IPs can
serve multiple sites); the host and deployment still need independent security review. No host
filesystem is mounted into the browser.

Running jobs interrupted or left stale become uncertain and are never automatically retried; forced
host termination can leave containers behind and requires operator cleanup. No confirmation-email
processing is implemented.

An experimental dashboard takeover is separately disabled by default. When
`PIP_PRIVATE_BROWSER_TAKEOVER=1` is set in both the API and private worker, a test-account owner can
view the active browser and interact when a challenge or HTTP 403 is encountered. The owner must
explicitly select Done or Cancel. A blocked response is not automatically retried; the request
continues only if user interaction leads to a successful navigation to the original form.
For a challenge, submission remains gated by the broker's verification and the previously approved
details. Browser frames and actions are held in API memory for at most five minutes per session,
scoped to the job owner, and cleared on completion or expiry. They are lost on API restart. The
dashboard clears its view on sign-out. Do not type credentials or identity documents into the view.
Interaction uses polling and may be slow or rate-limited at the edge; the API separately limits
enabled, allowlisted takeover requests to 60 per minute per user, without consuming the general
10-per-minute budget. On a rate-limited action the dashboard waits before refreshing rather than
repeatedly retrying it. [Cloudflare's Free plan](https://developers.cloudflare.com/waf/rate-limiting-rules/)
supports one rate-limiting rule, so the existing
shared `/api/` edge limit cannot be split into a separate takeover limit on that plan. Users sharing
an IP or making concurrent requests can still hit it. The session can end sooner if the worker's
overall deadline is reached.
Enable this only in a controlled test deployment after independently
reviewing tenant isolation, image retention, the edge rate limit, and the worker's network boundary.
Rebuild the pinned browser image when updating both worker and container code; older images do not
support the takeover protocol. A live 403 is not bypassed, and real-site interaction is unverified.

The feature is off by default. Its experimental API requires all of `PIP_PRIVATE_BROWSER_DB`
(an existing private SQLite file), `PIP_PRIVATE_BROWSER_KEY_FILE` (a private file containing a
32-byte AES key), `PIP_PRIVATE_BROWSER_WORKER_TOKEN_FILE` (a private file containing a distinct
random token of at least 32 characters), and `PIP_PRIVATE_BROWSER_TEST_USERS` (comma-separated
account UUIDs). The worker additionally requires `PIP_API_ORIGIN`, the same token file,
`PIP_PRIVATE_BROWSER_IMAGE_ID` as an immutable `sha256:` image ID, and
`PIP_PRIVATE_BROWSER_SECCOMP_BASELINE` as the absolute path to the runtime's deny-by-default seccomp
JSON profile (for example, `/usr/share/containers/seccomp.json` for the tested Podman installation).
Its runtime defaults to Podman and can be selected with `PIP_PRIVATE_BROWSER_RUNTIME`; the worker
refuses non-rootless runtimes or disabled seccomp. Keep keys, tokens and request data out of source
control and logs.

For an isolated test deployment, first provision either a trusted HTTPS path or the restricted SSH
socket described below from Pulsar to the Quasar API. The HTTPS transport validates the server
certificate; do not enable a public route merely to make the worker reachable. Configure
the API settings above using private files, an allowlist of test account IDs and a fresh token distinct
from the mock worker token. The API service's writable state is restricted to
`~/.local/state/pryvate`; place the private database there. Deploy `private_browser_takeover.py` with
the API, build the dashboard, and leave the takeover setting disabled until the worker and test
environment are ready.

On Pulsar, copy the updated `preview/browser_prototype.py`, `preview/requirements-browser.txt`, and
`preview/pulsar/` files into `~/pip-worker/preview/`. From the directory containing `preview/`,
build the pinned image and obtain its immutable local image ID:

```sh
podman build -f preview/pulsar/PrivateBrowser.Dockerfile -t localhost/pryvate-private-browser:test preview
podman image inspect localhost/pryvate-private-browser:test --format '{{.Id}}'
```

The base image digest was tested on Pulsar's arm64 host. Builds without a cached base or dependencies
need network access. Copy `preview/pulsar/private-worker.env.example` to
`~/.config/pip-worker/private-worker.env` with mode 0600; replace the placeholders with the trusted
HTTPS origin, immutable image ID and absolute path to the same worker token in a private file on
Pulsar. Copy `pip-private-browser-worker.service` to `~/.config/systemd/user/`, run
`systemctl --user daemon-reload`, and enable it only after confirming the test configuration.
The service uses the existing `~/pip-worker/venv/` Python and runs separately from the mock worker.
Update and rebuild the worker image and API together; keep `PIP_PRIVATE_BROWSER_TAKEOVER=0` in the
worker unless it is explicitly enabled on the API. Starting the worker can claim approved requests.
Stop the service and disable the takeover flag in the API to roll back; a job interrupted after
submission may be uncertain and must not be automatically retried.

The optional `PIP_PRIVATE_BROWSER_SOCKET` selects HTTP over an SSH-forwarded Unix socket instead of
HTTPS. SSH authenticates the pinned Quasar host key and encrypts traffic between hosts; HTTP travels
only over the private local socket and Quasar's loopback interface. The socket and its parent must
belong to the worker user and deny group and other access. Processes running as that same user can
still impersonate or access the socket; this is not a boundary between workloads sharing a Unix user.
Pulsar's `pip-private-api-tunnel.service` uses the dedicated key and known-hosts file in
`~/.config/pip-worker/tunnel/` and forwards only to Quasar's API on `127.0.0.1:8766`. The SSH key
must be restricted on Quasar to that destination and denied shell access. Install and start the
tunnel service separately, set the socket path in the worker environment, and install the provided
`pip-private-browser-worker.service.d/ssh-tunnel.conf` drop-in under `~/.config/systemd/user/`.
Reload systemd before enabling the worker. A missing or insecure socket fails closed, without falling
back to HTTPS or public routes. Do not start the private worker until staging is authorized.

Set `PIP_PRIVATE_BROWSER_VISION_MODEL` to an installed vision-capable Ollama model to enable the
optional image-grid attempt; `PIP_PRIVATE_BROWSER_VISION_PORT` defaults to 11434 and
`PIP_PRIVATE_BROWSER_VISION_TIMEOUT` defaults to 240 seconds (range 10–240). A run with two image
attempts can therefore take several minutes. Only the challenge
widget screenshot is sent to the Ollama service on the worker host's loopback interface; it must
be a trusted local service and must not forward those images to a third party. Invalid answers,
unavailable models, unsupported challenges and unsuccessful verification stop the request without
claiming success. This remains disabled when no model is configured.

Unapproved or waiting requests expire after an hour; stale running requests become uncertain after
15 minutes when the queue is accessed. Payloads are deleted from the active database at termination,
but operators must separately control backups and SQLite file retention. An incompatible earlier
experimental database schema is rejected at startup; it is not automatically migrated.

## Private mock browser queue

The optional dashboard queue is an isolated test harness: jobs contain no checklist data, names, or
URLs; Pulsar opens only the local mock page from `preview/browser_prototype.py`; and the run pauses
until the authenticated owner approves or rejects the mock submission. A mock receipt is not a broker
submission or removal confirmation. Do not point the worker at broker sites or enable real broker flows.

To enable it, configure the Quasar API with `PIP_BROWSER_JOBS_DB` set to a private writable SQLite path
and `PIP_WORKER_TOKEN` set to a random secret of at least 32 characters, and `PIP_BROWSER_TEST_USERS` set
to a comma-separated allowlist of confirmed test account UUIDs. Keep the token out of Git, the
dashboard, URLs, and logs. The API stores only job owner, ID, state, timestamps, and a fixed outcome
code; jobs expire from the database after seven days once finished. Queue creation also consumes the
existing daily Pip quota. Owners can dismiss only their own finished results. The queue is disabled
unless storage, token, and allowlist are configured.

On Pulsar, copy `preview/pulsar/browser_queue_worker.py` to
`~/pip-worker/preview/pulsar/` and `preview/pulsar/pip-browser-worker.service` to
`~/.config/systemd/user/`. Create `~/.config/pip-worker/worker.env` with mode 0600 containing
`PIP_API_ORIGIN=https://app.pryvate.me`, the same `PIP_WORKER_TOKEN`, and optional
`PIP_VISION_MODEL`, `PIP_OLLAMA_PORT=11434`, and `PIP_VISION_TIMEOUT=90`. Then reload systemd and
enable `pip-browser-worker.service`. Pulsar needs its existing `pip-display` service, browser
dependencies, and private reverse tunnel to Ollama. For challenge takeover, forward noVNC over SSH
(`ssh -L 6080:127.0.0.1:6080 pulsar`) and open `http://127.0.0.1:6080/vnc.html`. The worker
authenticates to the HTTPS API with the shared token; it does not accept a job URL or navigate off the
fixed loopback mock page. A worker that stops responding leaves its job failed after the one-hour
stale-job cutoff when the worker next claims from the queue; stale jobs are never automatically
replayed.

Deploy `api.py`, `browser_jobs.py`, the built `dist/`, and the worker files before enabling this
feature. Existing deployments remain unchanged until the API settings and Pulsar worker are
configured. Check the dashboard and worker using test accounts only.

## Staged Quasar deployment

The `deploy/` user services run the API, loopback-only Caddy origin, Cloudflare tunnel and
pinned-host-key SSH forward. Polaris runs a separate restricted `pryvate-sshd` system service.
User service lingering is enabled on Quasar. Credentials and state are outside the repository:

- `~/.config/pryvate/api.env`: public Supabase configuration and `PUBLIC_ORIGIN`.
- `~/.config/pryvate/tavily.key`: server-only Tavily key, mode 0600.
- `~/.config/pryvate/polaris_known_hosts`: pinned Polaris SSH host key.
- `~/.config/pryvate/polaris_forward_key`: dedicated SSH private key, mode 0600.
- `~/.local/state/pryvate/usage.sqlite`: daily quota state.
- `~/.config/pryvate/tunnel.env` and `~/.cloudflared/`: tunnel ID and credentials.

The deployed files are under `~/.local/share/pryvate/`. After changing the app, build it with
`npm run build`, deploy the changed API, `dist`, and required `preview` modules there, and restart
the affected user services. Do not deploy the preview server as a public service. The Caddy origin
accepts only the `app.pryvate.me` host and serves only the public build and authenticated API.
Keep the Cloudflare credentials and quota database private and backed up appropriately.

## Checks

Run `npm test`, `npm run build`, and
`python3 -m unittest -q test_api test_browser_jobs test_followups test_followup_monitor test_monitor_worker test_monitor_cleanup test_monitor_ownership test_monitor_database test_shared_inbox test_shared_requests test_shared_transport test_shared_worker test_weekly_search test_shared_setup test_mail_vault test_mail_oauth test_mail_reader test_mail_monitor test_mail_connect test_mail_setup test_admin_auth`
from this directory after installing the optional mail and admin dependencies. The API
tests mock authentication and external services; they do not prove email delivery, model quality, or
public deployment security. `test/rls-check.sql` must also pass in the actual Supabase project.

## Release gates

The currently deployed app is an early test service, not a fully validated public release. Keep
mailbox integrations, shared sending, matching profiles and automated follow-ups restricted to test
accounts. Automatic identification and removal are not implemented. Before a broader launch:

- Re-run `test/rls-check.sql` against the deployed schema and verify two real accounts cannot read
  or change each other's data. Verify signup, confirmation, password recovery and sign-out using
  production Auth, Turnstile and SMTP configuration.
- Review the privacy notice and applicable legal obligations, including consent, provider data
  sharing, deletion and backup retention. Establish and exercise a deletion/support process.
- Whitepages states that agents may need signed permission and identity verification; do not assume
  the current checkbox satisfies its requirements or collect identity documents in Pryvate.
- Supabase's leaked-password protection is disabled and the dashboard says it requires a Pro plan.
  Evaluate an appropriate server-side protection and its privacy and cost before public launch.
- Review security and abuse controls, dependency updates, secret/key management and recovery,
  backup restoration, monitoring, incident response, capacity and provider limits.
- Verify public HTTPS, signup links, admin access controls and the private origin, then exercise the
  search and AI services end to end using synthetic data.
- Do not broaden the experimental allowlists until provider verification, identity matching,
  acknowledgment handling, safe removal/reappearance verification and real end-to-end testing
  are complete. Do not treat listing HTTP status or search snippets as proof of identity or removal.

On the current Supabase project, `migrations/20261201-restrict-rls-trigger.sql` removes public,
anonymous and authenticated execution privileges from its existing `public.rls_auto_enable()` event
trigger function. The restricted privilege and event-trigger behavior were checked in a rolled-back
transaction before applying the migration. Confirm the function exists and review ownership and
dependencies before applying this project-specific migration elsewhere.
