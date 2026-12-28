# Paid Access Review

[العربية](README.ar.md)

Answers one question about a web app that sells credits or subscriptions
through Stripe: **did everyone who paid get what they paid for, and did nobody
who did not pay (or got a refund) keep anything?**

It runs a local copy of the app in Docker, sends it signed Stripe-style webhook
events, stops the app at chosen moments inside its database work, and compares
what each customer should have (worked out from the money) with what the
database says they have. The result is a JSON file and an HTML report in
Arabic and English.

## Try it

One command, on Linux with Docker, git, curl and [uv](https://docs.astral.sh/uv/):

    ./scripts/demo.sh

It builds [Open SaaS](https://github.com/wasp-lang/open-saas) at `754e3fb`,
runs every case and writes `demo-results/report.ar.html` and
`demo-results/report.en.html`. The first run downloads Node.js, Wasp and npm
packages; later runs take a few minutes.

On your own app:

    uv run par run paid-access-review.yaml --out par-results
    uv run par report par-results/results.json --out par-results/report.html

The settings file needs no code: see
[benchmarks/open-saas/paid-access-review.yaml](benchmarks/open-saas/paid-access-review.yaml)
and [benchmarks/speedpy/paid-access-review.yaml](benchmarks/speedpy/paid-access-review.yaml).
`skills/paid-access-review/SKILL.md` explains how to write one for
a new app. `action.yml` runs the same thing in GitHub Actions (not yet tried
on GitHub's runners).

## Does it tell a broken app from a fixed one?

We wrote no broken app. We used three public bug reports in Open SaaS, written
by other people, and ran the tool on the commit before each fix and the commit
after it, three times each:

<!-- par:gate -->
<!-- /par:gate -->

For #796 the "after" commit is the open pull request #802, a proposed fix, not
a merged one. Older commits needed build-only changes to compile with today's
Wasp release; nothing under `src/payment/stripe` was changed
([docs/decisions.md](docs/decisions.md), D-005). Each results file lists the
changes made to its build.

## Every case, on two apps

**Open SaaS `754e3fb`** (TypeScript, Wasp, Prisma):

<!-- par:opensaas -->
<!-- /par:opensaas -->

What the faults mean:

- **C1**: if the app stops right after recording the `invoice.paid` event and
  before adding the credits, the customer paid and never gets them; Stripe's
  retries are skipped as duplicates. This is issue #796, reported by someone
  else; the proposed fix (#802) passes the same check.
- **B6, G3, G4, G6 are general problems, not defects specific to Open SaaS.**
  B6: if no webhook ever arrives (an outage longer than Stripe's three days of
  retries), nothing else grants the credits; this is true of any app that
  grants access only from webhooks. G3, G4, G6: after restoring a database
  backup, credits used since the backup come back and customers who signed up
  since the backup are gone; resending Stripe events cannot repair either,
  because Stripe does not know about usage or accounts. The same cases show
  the same results on speedpy where they apply.
- "Needs decision" cases: Open SaaS has no handler for refunds or disputes,
  and the owner's policy for pending bank debits, past-due renewals and
  immediate cancellations is not written anywhere, so the tool asks instead of
  guessing.

**speedpy `c3df646`** (Python, Django; subscriptions only), set up with a
settings file only, no change to the tool's code:

<!-- par:speedpy -->
<!-- /par:speedpy -->

Cases about credits, refunds and bank debits do not apply to an app that only
sells subscriptions, so they are reported as not tested.

## How it works

```text
payment story ──► signed event ──► the app ──► proxy ──► PostgreSQL
      │                             │           │
      │                             ▼           └─ counts every statement, stops the app at one
      │                     local api.stripe.com
      ▼
what the customer should have ◄── compare ──► what the database says
```

- **Payment story** (`world.py`): customers, purchases, subscriptions, bank
  debits, refunds and disputes. It produces the webhook events and answers the
  app's Stripe API calls, so both always agree.
- **Sender**: signs each event the way Stripe does and redelivers until it gets
  a 2xx.
- **Local Stripe**: a TLS server for `api.stripe.com` inside a Docker network
  with no internet. The app trusts its certificate through environment
  variables only (or, for SDKs that ship their own CA file, a file mounted over
  that one).
- **Proxy**: sits between the app and PostgreSQL, reads the wire protocol, and
  stops the app (SIGKILL) before or after any statement, chosen by statement
  shape and occurrence. A stop counts only if Docker reports the app stopped
  and the statement is in the requested state.
- **Judge**: one SQL query from the settings file reads each customer's access.
  Every case has one of four results: OK, Fault, Not tested, Needs decision.
  Anything that did not run is never OK.

The tool refuses to run if it sees a live Stripe key (`sk_live_`, `rk_live_`)
and only uses a database that is a container in your compose file.

## What it does not cover

- Payment providers other than Stripe; databases other than PostgreSQL (no
  MySQL, no MongoDB).
- Real Stripe, real cards, or any site on the internet.
- Full tenant isolation. The tool checks only that one customer's payment
  does not give another customer anything.
- Fixing your code. The report explains the fix.
- An `items` query (one row per purchase). From totals alone the judge cannot
  see a wrong per-purchase history with a correct total (see
  `tests/test_backup_math.py`). Not built yet.
- macOS, Windows and rootless Docker: not tried.

## Similar tools, and when to use them instead

Summarised from their project pages when this project was planned
from their pages; not re-checked for this release.

| Project | What it does | Prefer it when |
|---|---|---|
| [webhook-crash-lab](https://github.com/Krrishkumar125/webhook-crash-lab) | Duplicates, concurrency, reverse order, forged signatures, retry after a failed write; comes with an MCP server and a skill | your app is JavaScript and you want a library inside your own tests |
| [fullstack-school/stripe-webhooks](https://github.com/fullstack-school/stripe-webhooks) | Four example handlers on PostgreSQL, including a crash at one point | you want to learn the patterns from a small codebase |
| [billingguard-audit](https://github.com/algomix-ai/billingguard-audit) | Compares Stripe data with your access data | you want to audit a running system's current state |
| [pg-faults](https://github.com/mnevfel/pg-faults) | PostgreSQL connection faults from rules you write | you need database faults unrelated to payments |
| [Paidcheck](https://wordpress.org/plugins/paidcheck/) | Finds orders paid in Stripe but pending in WooCommerce | you run WooCommerce |

What this tool adds: stopping the app at every database step without changing
its code, restoring a real `pg_dump` backup after new payments and refunds,
delayed bank debits and refunds, and checks against public bugs in an app we
did not write, before and after each fix.

## Credits

The three bugs used above were found and reported by others:
[#735](https://github.com/wasp-lang/open-saas/issues/735),
[#748](https://github.com/wasp-lang/open-saas/issues/748),
[#796](https://github.com/wasp-lang/open-saas/issues/796), and the proposed
fix [#802](https://github.com/wasp-lang/open-saas/pull/802).
[Open SaaS](https://github.com/wasp-lang/open-saas) and
[speedpy](https://github.com/speedpy/speedpy) are MIT-licensed.

## More

- [docs/decisions.md](docs/decisions.md): where the plan met reality, and what we chose.
- [docs/environment.md](docs/environment.md): the machine the results came from.
- `results/`: every raw results file behind the numbers above.

License: MIT.
