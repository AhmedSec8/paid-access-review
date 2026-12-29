---
name: paid-access-review
description: Help write a paid-access-review.yaml for a web app that sells credits or subscriptions through Stripe and stores access in PostgreSQL, run the tool locally, and explain its results. Use when someone asks whether paying customers get what they paid for, or wants to test Stripe webhook handling for duplicates, reordering, crashes, refunds, bank debits or backup restores.
---

# Paid Access Review

The tool decides; you help. Never state a verdict the tool did not produce,
and never mark a case as passing when it did not run.

## What the tool needs

- The app and its PostgreSQL database in a `docker compose` file.
- Stripe only, PostgreSQL only. Other payment providers or databases: say the
  tool does not cover them.
- Test data only. The tool refuses to run if it sees `sk_live_` or `rk_live_`.

## Writing the settings file

Read the app's code first. Find, and cite file and line for each:

1. The webhook route (`app.webhook`) and a path that answers when the app is up
   (`app.ready`; any status below 500 counts).
2. The environment variable names for the Stripe secret key, the webhook
   secret and the database URL.
3. How a paying customer is linked to a Stripe customer id. Write
   `customers.create` as one INSERT with `:id`, `:customer` (email) and
   `:stripe_customer`. If the app needs a value in Checkout or subscription
   metadata (for example a signed account reference), add it under
   `customers.metadata`, as SQL or as `{exec: <command run in the app container>}`.
4. Where access lives. `access.query` returns one row per customer
   (`:customer` is the email) with a credits column, and, for subscriptions,
   a column whose values in `access.subscription.active` mean "has access".
   Mirror the app's own access check; quote it in a comment.
5. The products: each Stripe price id with `credits` or `subscription`.
6. Policy: do not invent it. Leave a key out unless the owner said what should
   happen (refunds, disputes, pending bank debits, past-due subscriptions,
   immediate cancellation). Missing policy becomes a question in the report.
7. SDKs that bundle their own CA file (stripe-python does): list that file
   under `app.ca_files` so the local CA replaces it inside the container.

Template: `benchmarks/open-saas/paid-access-review.yaml` (Node, credits and
subscriptions) and `benchmarks/speedpy/paid-access-review.yaml` (Django,
subscriptions only).
Every key is described in `docs/settings.md`.

## Running

    uv run par run paid-access-review.yaml --out par-results
    uv run par report par-results/results.json --out par-results/report.html

`--cases A1 B C1` runs a subset. `--keep` leaves the containers up for
inspection. A full run takes minutes; group C restarts the app once per stop
point.

## Explaining results

Read `results.json`, not the console line alone. For each case:

- `par run` exits with 0 or 1 only when the cases ran. Any other exit code
  means there is no verdict; report the error, not a result.
- `bug`: say what happened to the customer in one sentence, using the checks'
  `expected` and `actual`, and name the event and database step from the
  evidence. Suggest the fix from the report. B6 and group G are general
  problems of webhooks and backups, not defects of this app; say so.
- `needs_decision`: the app did something reasonable but the owner never said
  which outcome is right. Ask the question from the report.
- `not_tested`: give the reason from the check. Do not guess the outcome.
- `ok`: say what was checked, not more.

If a result surprises you, re-run that case. If it changes between runs, say so.

If the tool finds a fault that is not already public in someone else's app,
do not put it in a public place. Tell the person running the tool and let
them report it privately to the app's maintainers.
