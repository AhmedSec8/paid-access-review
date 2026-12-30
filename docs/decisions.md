# Design notes

Why the tool works the way it does, what was tried first, and the evidence.
Numbered so other files can point here.

## D-001 Where the stand-ins run

The Stripe stand-in, the PostgreSQL proxy and an SMTP sink run in the
tool's own process on the host, bound only to the gateway address of the
internal network. A one-line forwarder container (`alpine/socat`, pinned by
digest) carries the network name `api.stripe.com` and passes TLS through.

Why: the stand-in answers from the scenario's state, which lives in the tool's
process; and binding port 443 on the host needs root, while the forwarder does
not. Evidence: a container on a `--internal` network reaches the gateway
(`docs/environment.md`), and Open SaaS's Stripe SDK accepted the certificate
through `NODE_EXTRA_CA_CERTS` alone (101 API calls answered in the first run).

## D-002 Email provider in Open SaaS builds

`wasp build` refuses the template's `Dummy` email provider: "app.emailSender
must not be set to Dummy when building for production". `build.sh` switches it
to `SMTP`, and the tool runs an SMTP sink. Keeping email working matters: the
newer subscription code sends an email inside the webhook path, and a failing
send would turn a 2xx into an error.

## D-003 Building the server on the host

Wasp's generated Dockerfile runs `npm ci` inside `docker build`, which fails
behind a proxy that needs its own CA, and there is no place to put that CA
without editing the file. `build.sh` runs the same steps on the host, then a
small runtime Dockerfile copies the result. speedpy's own Dockerfile is
replaced by `benchmarks/speedpy/Dockerfile.par`, which takes the CA as a
BuildKit secret.

The base is `node:26.15.1-bookworm`, not `-slim`, because slim has no libssl
and Prisma then fails to load its engine (log line: "Prisma failed to detect
the libssl/openssl version"). For Wasp 0.26 commits the host build recreates
that version's `/app` layout.

## D-004 Older Open SaaS commits and today's Wasp binary

The only Wasp 0.27 binary GitHub serves is `v0.27.0`, and it enforces versions
that Open SaaS adopted later: `vite ^8.4.4`, `@types/node ^26.0.0`,
`react-router ^8.5.3`, and `HttpError` exported from `wasp/errors` (Open SaaS
moved to these in #787, 6924d2d, and later bumps). Commits 147f868, 3ec9874,
5f5dd77 and 1793ce9 fail to build without changes; for example:

    - In "package.json" ? "devDependencies.vite":
        Wasp requires package "vite" with version "^8.4.4".

`benchmarks/open-saas/compat.py` applies only these mechanical changes, prints
each one into `compat.log` (copied into every results file as
`build_changes`), and stops the build if it would touch `src/payment/stripe/`
or change a payment file beyond an import line. The two commits of each pair
receive identical changes, so the difference between "before" and "after" is
still exactly the upstream fix.

## D-005 Database schema

The template has no `migrations/` folder, so `prisma migrate deploy` would
create no tables. `build.sh` writes the commit's schema with
`prisma migrate diff --from-empty --to-schema-datamodel` and PostgreSQL loads
it at first start. The app container is started with `node bundle/server.js`.

## D-006 How a customer is created

The tool cannot know how an app links a Stripe customer to a user, so the
settings file says it: `customers.create` is one SQL statement with `:id`, `:customer` (email) and
`:stripe_customer`. In Open SaaS the real app writes that link while opening
Checkout; driving sign-up and Checkout through the UI is not done. Optional
`customers.use_credits` records usage for G3.

## D-007 Starting balance

Open SaaS gives every new user 3 credits. The tool reads the customer's
access once, right after creating them and before any payment, and expects
"starting balance + what the money buys". That reading is what a customer who
paid nothing has; it is not the app's opinion of the payment.

## D-008 Background statements

Queries the app runs on its own must not count as payment steps. The tool
records every statement from the moment the app starts
until 60 statements in a row bring no new SQL text, or 45 seconds pass. In
Open SaaS these are pg-boss's job queue statements (14 distinct texts). Any
statement with one of those texts is never counted as a step.

## D-009 Case B6 ("never arrives")

First version dropped every event except `checkout.session.completed`. That
models a selective loss that does not happen in practice. Changed to: the
customer paid and no event arrived at all (a delivery outage longer than
Stripe's three days of retries). The report says that any app relying only on
webhooks fails this case, and names the usual remedies.

One of them is to give access on the success page as well. Until 0.2 the case
never opened that page, so an app that had the remedy failed all the same.
With `app.success_path` the customer now comes back to it after paying, and
what they have then is the result. What they have if they closed the browser is
shown beside it and does not count.

## D-010 Case A5 (success page) on Open SaaS

The Open SaaS success page is a client-side route; the server never sees the
visit, so there is nothing to test on the server. `app.success_path` is left
out of the Open SaaS settings and A5 reports "not tested" with that reason.

The first check opens the page once after a normal payment. A path that does
not exist used to look like a page that gives nothing away, so A5 passed.

## D-011 What "Stripe-like" means here

Events and API answers come from `world.py`, a model written from Stripe's API
reference for API version 2025-04-30.basil. They are not recordings of real
Stripe traffic, and fields that no tested app reads are left out. Event
sequences per action (for example a card checkout sends
`checkout.session.completed`, `charge.succeeded`, `payment_intent.succeeded`,
`invoice.paid`, `invoice.payment_succeeded`) follow Stripe's documentation of
which events an action produces; Stripe does not guarantee their order, and
neither does a real delivery.

## D-012 What "stopping the app" means

When the armed step is reached, the proxy freezes every connection (so no
other request moves on), the tool sends SIGKILL to the app container, checks
that Docker reports it stopped, and drops the connections. A stop counts only
if the container stopped and the step is in the requested state (not sent to
PostgreSQL for "before"; finished by PostgreSQL for "after"). Otherwise the
point is "not tested". Tests in `tests/test_pgproxy.py` check these semantics
against a real PostgreSQL, including the rollback of an unfinished
transaction.

## D-013 The 1,022 / 136 calculation

`tests/test_backup_math.py` walks through every order of events for one customer
with up to three purchases, any of them refunded, and a backup restored at any
point, using the tool's own model and judge. 1,022 restores leave the customer wrong, 136 of them with a correct
total; in all 136, resending only payments is wrong and resending everything
in order is right. The test also states a limit:
from totals alone, the judge cannot see those 136. Only an `items` query (one
row per purchase) can, and Open SaaS keeps no such rows, so `items` is
not implemented in v0.1.0.

## D-014 How a step is recognised

At first a step was known by its exact text and occurrence number. On Django
(speedpy) this found nothing: every request names its savepoints after the
thread and a counter (`SAVEPOINT "s139825124496256_x82"`), so the text of a
step never repeats, and all 60 stop points first came back "not tested" with
"the step was not reached". The proxy now folds whitespace and replaces
string and number literals and savepoint names before counting
(`normalize()` in `pgproxy.py`). After the change the same 60 points ran and
each stop was proven.

## D-015 Local CA and SDKs with their own certificates

Not every Stripe library accepts a local CA the same way. Node's `stripe` (Open SaaS) accepts it through
`NODE_EXTRA_CA_CERTS`. `stripe-python` ignores the system store and reads its
bundled `stripe/data/ca-certificates.crt`; the settings file can list that path
under `app.ca_files` and the tool mounts its CA over it. Python 3.13+ then
still refused the certificate ("Missing Authority Key Identifier"), because it
verifies strictly; the generated certificates now carry Authority and Subject
Key Identifiers. Evidence: speedpy logged `stripe_subscription_retrieve_error`
with that message, and made 0 API calls; after the change, 4.

## D-016 Subscription periods and the app's clock

Apps compare a subscription's period end with their own clock, which the tool
cannot move. So "the period has ended" is modelled as a period end in the real
past, and a running period as one in the real future. Stripe keeps
`current_period_end` when a subscription is canceled at once; whether access
lasts until then is a business decision, so it is a policy key
(`subscription_canceled_now`), not a fixed rule.

## D-017 Case B5 (reverse order)

First version reversed "start" and "cancel at once". With D-016 that mixes in
the owner's decision about immediate cancellation. B5 now cancels at period
end and lets the period run out, which is unambiguous (no access), and still
reproduces #748. The #748 gate runs were repeated after the change.

## D-018 Upstream commits pinned by full SHA

A security review of this repository before the first release found two
weak spots in the build scripts:

- `benchmarks/open-saas/build.sh` took a 7-character commit id and, when the
  id was missing, fetched every pull-request head. A pull-request author could
  push a commit with the same short prefix, and the build would run it.
- `benchmarks/speedpy/build.sh` passed the short id `c3df646` to
  `git archive`, where a tag with that name wins over the commit.

Both scripts now take only a full 40-character SHA, fetch that one commit,
and stop unless `rev-parse --verify` gives back the same SHA. `gate.py` holds
the full SHAs (`PINS`) and refuses a build whose `commit.txt` differs.
Short ids still name images, build directories and results. Test:
`tests/test_pins.py` (a tag named after the pinned commit, pointing at
another commit, no longer changes what is built).

The PostgreSQL proxy, the webhook sender, the SMTP sink and the Stripe stand-in
set no size limits. Only the operator's own app container can reach them, so
they were left as they are.

The `full` workflow, run before a release, checks the locked Python packages
against [OSV](https://osv.dev). The check for v0.1.0 (2026-12-29) led to newer versions of aiohttp,
cryptography and pytest; the versions now locked have no known advisories.

## D-019 Report fonts and mixed-direction text

A print check of the reports (rendered to A4 PDF with WeasyPrint 66.0, which
reads the same HTML and CSS) showed two faults:

- The CSS went through the template's HTML escaping, so the quotes around
  font names became `&#34;` and the font list was invalid; the page fell back
  to the default font. The CSS is now inserted as is (it is a constant of the
  tool). The rendered PDFs embed Arimo and Noto Naskh Arabic.
- In the Arabic report, English technical log lines (event names, raw values)
  were laid out right to left, which moved their punctuation. Each detail line
  now gets its own direction (`ltr` unless it holds Arabic letters), and the
  column says that it is the technical detail as the tool logged it.

Tests: `tests/test_report.py`.

## D-020 A run that checked nothing is not a clean run

In 0.1.1 a wrong webhook path gave 31 cases "not tested", exit code 0 and the
title "We found no fault in what was checked", so the GitHub Action passed. The
reason, a 404, was only in results.json.

Now one normal purchase is made before the first case. If it does not work the
run stops, exit code 2, with the reason in words and the end of the app's log.
A case that cannot run later, for a reason nobody chose, gives exit code 6. A
case that is left out because a setting is left out (no `success_path`, no
credits) still counts as a choice. Tests: `tests/test_outcome.py` and
`tests/test_end_to_end.py`, which changes one setting at a time.

## D-021 Services as the owner's file has them

0.1.1 started the app and the database and dropped `depends_on`. An app with
two copies did not start, and an app whose webhooks are handled by a worker
looked broken. What takes part now comes from `docker compose config`, so
variables, `extends` and `include` count too (`services.py`).

The worker is told apart from other services by the owner (`app.workers`),
because nothing in a compose file says it. A worker does its work after the
answer, so a check waits until the app's own statements at the database proxy
stop, and a wrong result is looked at again for up to 45 seconds. A wait on a
signal, with a limit; a fixed pause would be slow or wrong.

If an event was accepted before the app was stopped, it is not sent again,
because Stripe would not send it again either. An app with a queue has to
finish the work on its own after the restart.

## D-022 The owner's data is not used

With `./data:/var/lib/postgresql/data` in the compose file, 0.1.1 started a
second PostgreSQL on the owner's folder. Two servers on one folder can damage
it. Every mount of the database service but start scripts, single files and
read-only ones is now replaced by an empty volume, and so are external volumes
of any service. `tests/test_end_to_end.py` checks after every run that the
folder still holds only what was in it.

## D-023 Encrypted connections to the database

An app with `sslmode=require` got the answer "no" from the proxy and never
started. The proxy now offers TLS with the run's own certificate and reads the
statements behind it. `verify-full` works with `/par/ca.pem`.

## D-024 What the Stripe stand-in does not know

It used to answer 400 to anything it did not model and say nothing. A fault
found while that happened could be the stand-in's. Each such request is now
recorded, and a fault in that case becomes "not tested" with the request as
the reason. Subscription items carry Stripe's older `plan` object as well: the
third app reads it, and without it the app failed for our reason, not its own.

## D-025 Refunds and disputes of subscriptions

Giving the money back does not end a subscription at Stripe, so what happens to
access is the owner's decision, and the same policy keys as for credits apply.
A2 for a subscription is a first payment that fails until Stripe gives up.

## D-026 Accepted faults

B6, G3, G4 and G6 are true for most apps, so 0.1.1 failed nearly every GitHub
job or, with `fail-on-bug: false`, none. The owner can now name a case under
`accepted` with a reason. It needs the reason, it is shown in the report, and
the run says when the fault is gone.

## D-027 Settings that shut apps out for no reason (0.2)

- `access.credits` was required, so an app without credits needed a made-up
  column.
- `database.url_env` was required, so an app that reads `DB_HOST` and `DB_PORT`
  could not run.
- An app that knows its customer by Checkout's `client_reference_id` had no way
  to say so.
- Braces in `app.env`, as in a JSON value, ended the run with an error.

A product with both `credits` and `subscription` is the opposite: it was
accepted and then judged as a one-time purchase. It is refused now, with the
way around it, until the rules for renewals and plan changes are worked out.

## D-028 Case A7, the first purchase (0.2)

`customers.create` adds a customer who is linked to Stripe already. So no case
saw an app that makes this link on its success page: whoever closes the browser
after the first payment is charged and stays without access, although every
event arrives and is answered with 200. A7 starts from a customer without the
link. If the settings do not say how such a customer looks, it is not tested. Open
SaaS makes the link before it opens Checkout, so there the two are the same.

## D-029 Time passes between a payment and its refund (0.2)

On GitHub the end-to-end test called a correct shop faulty in E1. The refund
had been sent a moment after the payment, both were in the queue, and the
worker took the refund first. Days lie between the two in real life. The next
part of a story now waits until the customer has what the part before it gives,
within `app.settle_within`.

A check also waited only 1.5 seconds without statements before it believed a
result. pg-boss looks into its queue every 2 seconds and Laravel every 3, so
work could still be waiting. It is 3.5 seconds now. `tests/test_end_to_end.py`
runs a worker that looks every 3 seconds; without these two changes it fails.
Apps without workers are not affected.
