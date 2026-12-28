# Decisions

Where the plan did not work as written, or left a choice open, this file says
what was chosen, why, and the evidence. Numbered so other files can point here.

## D-001 Repository name

The plan names `AhmedSec8/paid-access-review`. At the start only
`AhmedSec8/-paid-access-review-` existed (empty, private, created two minutes
before the start message), then `AhmedSec8/-paid-access-review`. Nothing was
pushed to either: the work stayed local until the repository with the planned
name was reachable.

## D-002 Where the stand-ins run

Plan: "a local server named `api.stripe.com` inside the Docker network".
Chosen: the Stripe stand-in, the PostgreSQL proxy and an SMTP sink run in the
tool's own process on the host, bound only to the gateway address of the
internal network. A one-line forwarder container (`alpine/socat`, pinned by
digest) carries the network name `api.stripe.com` and passes TLS through.

Why: the stand-in answers from the scenario's state, which lives in the tool's
process; and binding port 443 on the host needs root, while the forwarder does
not. Evidence: a container on a `--internal` network reaches the gateway
(`docs/environment.md`), and Open SaaS's Stripe SDK accepted the certificate
through `NODE_EXTRA_CA_CERTS` alone (101 API calls answered in the first run).

## D-003 Email provider in Open SaaS builds

`wasp build` refuses the template's `Dummy` email provider: "app.emailSender
must not be set to Dummy when building for production". `build.sh` switches it
to `SMTP`, and the tool runs an SMTP sink. Keeping email working matters: the
newer subscription code sends an email inside the webhook path, and a failing
send would turn a 2xx into an error.

## D-004 Building the server on the host

Wasp's generated Dockerfile runs `npm ci` inside `docker build`. Build
containers here have no network (the egress proxy is on the host loopback).
`build.sh` runs the same steps on the host, then a small runtime Dockerfile
copies the result. The base is `node:26.15.1-bookworm`, not `-slim`, because
slim has no libssl and Prisma then fails to load its engine (log line:
"Prisma failed to detect the libssl/openssl version"). For Wasp 0.26 commits
the host build recreates that version's `/app` layout.

## D-005 Older Open SaaS commits and today's Wasp binary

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

## D-006 Database schema

The template has no `migrations/` folder, so `prisma migrate deploy` would
create no tables. `build.sh` writes the commit's schema with
`prisma migrate diff --from-empty --to-schema-datamodel` and PostgreSQL loads
it at first start. The app container is started with `node bundle/server.js`.

## D-007 How a customer is created

The plan's settings file has no way to create a customer, and the tool cannot
know how an app links a Stripe customer to a user. Added
`customers.create`, one SQL statement with `:id`, `:customer` (email) and
`:stripe_customer`. In Open SaaS the real app writes that link while opening
Checkout; driving sign-up and Checkout through the UI is not done. Optional
`customers.use_credits` records usage for G3, as the plan asks.

## D-008 Starting balance

Open SaaS gives every new user 3 credits. The tool reads the customer's
access once, right after creating them and before any payment, and expects
"starting balance + what the money buys". That reading is what a customer who
paid nothing has; it is not the app's opinion of the payment.

## D-009 Background statements

Plan: "background queries are recorded first without a payment, then
excluded". The tool records every statement from the moment the app starts
until 60 statements in a row bring no new SQL text, or 45 seconds pass. In
Open SaaS these are pg-boss's job queue statements (14 distinct texts). Any
statement with one of those texts is never counted as a step.

## D-010 Case B6 ("never arrives")

First version dropped every event except `checkout.session.completed`. That
models a selective loss that does not happen in practice. Changed to: the
customer paid and no event arrived at all (a delivery outage longer than
Stripe's three days of retries). The report says that any app relying only on
webhooks fails this case, and names the usual remedies.

## D-011 Case A5 (success page) on Open SaaS

The Open SaaS success page is a client-side route; the server never sees the
visit, so there is nothing to test on the server. `app.success_path` is left
out of the Open SaaS settings and A5 reports "not tested" with that reason.

## D-012 What "Stripe-like" means here

Events and API answers come from `world.py`, a model written from Stripe's API
reference for API version 2025-04-30.basil. They are not recordings of real
Stripe traffic, and fields that no tested app reads are left out. Event
sequences per action (for example a card checkout sends
`checkout.session.completed`, `charge.succeeded`, `payment_intent.succeeded`,
`invoice.paid`, `invoice.payment_succeeded`) follow Stripe's documentation of
which events an action produces; Stripe does not guarantee their order, and
neither does a real delivery.

## D-013 What "stopping the app" means

When the armed step is reached, the proxy freezes every connection (so no
other request moves on), the tool sends SIGKILL to the app container, checks
that Docker reports it stopped, and drops the connections. A stop counts only
if the container stopped and the step is in the requested state (not sent to
PostgreSQL for "before"; finished by PostgreSQL for "after"). Otherwise the
point is "not tested". Tests in `tests/test_pgproxy.py` check these semantics
against a real PostgreSQL, including the rollback of an unfinished
transaction.

## D-014 The 1,022 / 136 calculation

Re-done as `tests/test_backup_math.py` with the tool's own model and judge.
Result: 1,022 restores leave the customer wrong, 136 of them with a correct
total; in all 136, resending only payments is wrong and resending everything
in order is right. Same numbers as the plan. The test also states a limit:
from totals alone, the judge cannot see those 136. Only an `items` query (one
row per purchase) can, and Open SaaS keeps no such rows, so `items` is
not implemented in v0.1.0 (لم يُجرّب).
