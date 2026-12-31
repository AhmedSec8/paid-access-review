# Paid Access Review

[![quick](https://github.com/AhmedSec8/paid-access-review/actions/workflows/quick.yml/badge.svg)](https://github.com/AhmedSec8/paid-access-review/actions/workflows/quick.yml) [العربية](README.ar.md)

**Your web app sells credits or subscriptions through Stripe. Did everyone who paid get what they paid for, and did nobody else?**

The tool runs a local copy of your app in Docker and acts as Stripe: it sends signed webhook events twice, late, in reverse order or never, stops the app at every database step, restores an old backup, refunds and disputes payments. After each case it works out what the customer should have from the money, and compares that with your database. You get a report in English and Arabic. Your code is not changed, and no Stripe account is needed.

![First page of the report: a customer paid and got nothing at 2 of 20 stop points](docs/images/report-en.png)

Open the full sample report: [English](https://ahmedsec8.github.io/reports/paid-en.html), [Arabic](https://ahmedsec8.github.io/reports/paid-ar.html).

## Try it

On Linux with Docker, git, curl and [uv](https://docs.astral.sh/uv/):

```sh
git clone https://github.com/AhmedSec8/paid-access-review
cd paid-access-review
./scripts/demo.sh
```

It builds [Open SaaS](https://github.com/wasp-lang/open-saas), a well-known starter app this project did not write, runs all 32 cases and writes `demo-results/report.en.html` and `report.ar.html`. Allow about ten minutes the first time and 5 GB of disk.

## On your own app

Describe the app in one YAML file: where the webhook is, how a customer is stored, what each price gives. [docs/settings.md](docs/settings.md) explains every key and has an example to copy.

```sh
uv tool install git+https://github.com/AhmedSec8/paid-access-review
par check paid-access-review.yaml     # do the settings fit the app? one normal purchase
par run paid-access-review.yaml       # all cases
par report par-results/results.json --out par-results/report.html
```

If a setting does not fit, the tool stops before the first case and names it, for example "the app answers 404 at /webhook". It never turns such a run into a clean report.

It works with the way real apps are built: several copies of the web service, a queue and its worker, a migration that has to finish first, an encrypted database connection. Your own copy of the app can keep running beside it, and the data you have in it is not used.

It also runs as a GitHub Action:

```yaml
- uses: AhmedSec8/paid-access-review@v0.2.0
  with:
    config: paid-access-review.yaml
```

The job fails when a case finds a fault, when nothing could be checked, and when a case could not run. A fault you have decided to live with goes under `accepted` with your reason: the report still shows it, and the job passes.

[Where to find the values in your code](docs/settings.md#where-to-find-the-values) goes through the settings file step by step.

## What it checks

| Group | Cases |
|---|---|
| A. Basics | paid, not paid, paid in part, forged event, success page without paying, another customer's payment |
| B. Delivery | the same event twice, two copies at once, two events for one payment, late, reverse order, never |
| C. Crash | the app stops before and after every database step; the database goes away |
| D. Bank debit | pending, succeeds days later, fails days later |
| E. Money back | full refund, partial refund, dispute |
| F. Subscription | canceled at period end or at once, renewal fails, payment succeeds after failing, plan change |
| G. Backup | an old backup is restored after new payments, refunds, usage or sign-ups; which repair works |

Every case ends in one of four results: **OK**, **Fault**, **Needs decision** (your policy is not written down, so the report asks) or **Not tested**. What did not run is never reported as OK.

## Does it tell a broken app from a fixed one?

Three public bug reports in Open SaaS, written by other people. The tool ran on the commit before each fix and the commit after it, three times each ([run on GitHub](https://github.com/AhmedSec8/paid-access-review/actions/runs/52866618508), files in [results](results)):

<!-- par:gate -->
| Issue | Before | Result (3 runs) | After | Result (3 runs) | Tells apart |
|---|---|---|---|---|---|
| [#735](https://github.com/wasp-lang/open-saas/issues/735) | `88b221e` | B1 Fault, B2 Fault ×3 | `7a97e01` | B1 OK, B2 OK ×3 | yes |
| [#748](https://github.com/wasp-lang/open-saas/issues/748) | `5f5dd77` | B5 Fault ×3 | `1793ce9` | B5 OK ×3 | yes |
| [#796](https://github.com/wasp-lang/open-saas/issues/796) | `147f868` | C1 Fault 2 of 20 ×3 | `3ec9874 (PR #802)` | C1 OK ×3 | yes |
<!-- /par:gate -->

For #796 the "after" commit is open pull request #802, a proposed fix. Four older commits needed build-only changes to compile with today's Wasp release; the payment code was not touched ([design note D-004](docs/decisions.md)).

## All cases on two apps

**Open SaaS** (TypeScript, Prisma):

<!-- par:opensaas -->
Fault: 5, Needs decision: 10, Not tested: 1, OK: 16. Source: `results/open-saas/754e3fb/full.json`, commit `754e3fb`.

<details>
<summary>All 32 cases</summary>

| Case | Result |
|---|---|
| A1 Paid, got it | OK |
| A2 Did not pay, got nothing | OK |
| A3 Paid only part | OK |
| A4 Event without a valid signature | OK |
| A5 Visiting the success page without paying | Not tested |
| A6 One customer's payment does not give another customer anything | OK |
| A7 First purchase, and the browser never comes back | OK |
| B1 The same event twice | OK |
| B2 Two copies at the same instant | OK |
| B3 Two different events for the same payment | OK |
| B4 Late delivery | OK |
| B5 Reverse order | OK |
| B6 Never delivered | Fault |
| C1 Stop before and after every database step, then redeliver | Fault (2 of 20 stop points) |
| C2 Database unreachable while the app runs | OK |
| D1 Bank debit pending | Needs decision |
| D2 Bank debit succeeds days later | Needs decision |
| D3 Bank debit fails days later | Needs decision |
| E1 Full refund | Needs decision |
| E2 Partial refund | Needs decision |
| E3 Bank dispute (chargeback) | Needs decision |
| F1 Cancel at the end of the period | OK |
| F2 Immediate cancellation | Needs decision |
| F3 Renewal fails | Needs decision |
| F4 Payment succeeds after failing, access returns | OK |
| F5 Plan change | OK |
| G1 Backup restored after a new payment | OK |
| G2 Backup restored after refunding an older payment | Needs decision |
| G3 Backup restored after credits were used | Fault |
| G4 Backup restored after a new customer signed up and paid | Fault |
| G5 Same customer: old refund and new payment of the same amount | Needs decision |
| G6 Repair: resend everything in order vs. resend payments only | Fault |

</details>
<!-- /par:opensaas -->

- **C1** is the public issue [#796](https://github.com/wasp-lang/open-saas/issues/796): if the app stops right after recording the event and before adding the credits, the customer never gets them, because Stripe's retries are then skipped as duplicates.
- **B6, G3, G4 and G6 are general problems, not defects of Open SaaS.** Any app that grants access only from webhooks fails B6. After any backup is restored, used credits come back and new accounts are gone, and Stripe cannot resend what it does not know.
- The questions are about refunds, disputes, pending bank debits, late renewals and immediate cancellation: business decisions the tool does not guess.

**speedpy** (Python, Django, subscriptions only), with a settings file and no change to the tool:

<!-- par:speedpy -->
Fault: 2, Needs decision: 6, Not tested: 9, OK: 15. Source: `results/speedpy/c3df646/full.json`, commit `c3df646`.

<details>
<summary>All 32 cases</summary>

| Case | Result |
|---|---|
| A1 Paid, got it | OK |
| A2 Did not pay, got nothing | OK |
| A3 Paid only part | Not tested |
| A4 Event without a valid signature | OK |
| A5 Visiting the success page without paying | Not tested |
| A6 One customer's payment does not give another customer anything | OK |
| A7 First purchase, and the browser never comes back | OK |
| B1 The same event twice | OK |
| B2 Two copies at the same instant | OK |
| B3 Two different events for the same payment | OK |
| B4 Late delivery | Not tested |
| B5 Reverse order | OK |
| B6 Never delivered | Fault |
| C1 Stop before and after every database step, then redeliver | OK (0 of 60 stop points) |
| C2 Database unreachable while the app runs | OK |
| D1 Bank debit pending | Not tested |
| D2 Bank debit succeeds days later | Not tested |
| D3 Bank debit fails days later | Not tested |
| E1 Full refund | Needs decision |
| E2 Partial refund | Needs decision |
| E3 Bank dispute (chargeback) | Needs decision |
| F1 Cancel at the end of the period | OK |
| F2 Immediate cancellation | Needs decision |
| F3 Renewal fails | Needs decision |
| F4 Payment succeeds after failing, access returns | OK |
| F5 Plan change | OK |
| G1 Backup restored after a new payment | OK |
| G2 Backup restored after refunding an older payment | Needs decision |
| G3 Backup restored after credits were used | Not tested |
| G4 Backup restored after a new customer signed up and paid | Fault |
| G5 Same customer: old refund and new payment of the same amount | Not tested |
| G6 Repair: resend everything in order vs. resend payments only | Not tested |

</details>
<!-- /par:speedpy -->

Bank debits, partial payments and credit usage are tested on credit purchases only, so an app that sells only subscriptions shows those cases as not tested. In such an app up to 24 of the 32 cases run.

**More than these two.** A third open-source app, which sells only subscriptions, was reviewed on 30 December 2026 with a settings file alone; 24 cases ran in two minutes. It is not named here, because one of its results is not public yet. And on every push GitHub runs the tool against [a small shop](tests/shop) that is built like a real one, with two copies, a worker and an encrypted database connection, and that keeps its promises: the tool has to find no fault in it, also when it is stopped inside the worker.

## How it works

```text
payment story ──► signed event ──► your app ──► proxy ──► PostgreSQL
      │                               │           │
      │                               ▼           └─ sees every statement, stops the app at one
      │                       local api.stripe.com
      ▼
what the customer should have ◄── compare ──► what your database says
```

- One **payment story** produces both the webhook events and the answers of the local Stripe API, so they always agree.
- The **proxy** reads the PostgreSQL protocol and stops the app (SIGKILL) before or after any statement. A stop counts only if Docker confirms it and the statement is in the state that was asked for.
- Everything runs on a Docker network with no internet. The tool refuses to start if it finds a live Stripe key in your settings, and it uses only a database that is a container in your compose file.

Reasons and evidence for each choice: [docs/decisions.md](docs/decisions.md).

## What it does not cover

- Payment providers other than Stripe, and databases other than PostgreSQL.
- Real Stripe traffic. Events follow Stripe's documentation for API version 2025-04-30; they are not recordings. The local Stripe API knows [what apps usually ask for](docs/settings.md#what-the-stripe-stand-in-knows); a fault in a case that asked for more is reported as not tested.
- Subscriptions that bring credits with every payment. Their access can be checked, their credits not yet.
- Full tenant isolation: it checks only that one customer's payment gives nothing to another.
- A wrong history behind a correct total, when the app stores only the total ([D-013](docs/decisions.md)).
- macOS, Windows and rootless Docker: [not tried](docs/environment.md).
- Fixing your code. The report explains the fix.

A clean report means that no fault was found in the cases that ran, not that the app has none.

## Similar tools

From their project pages, December 2026:

| Project | Use it when |
|---|---|
| [webhook-crash-lab](https://github.com/Krrishkumar125/webhook-crash-lab) | your app is JavaScript and you want duplicates, ordering and failed writes tested inside your own test suite |
| [fullstack-school/stripe-webhooks](https://github.com/fullstack-school/stripe-webhooks) | you want to learn the patterns from a small example |
| [billingguard-audit](https://github.com/algomix-ai/billingguard-audit) | you want to compare Stripe with your access data as they are now |
| [pg-faults](https://github.com/mnevfel/pg-faults) | you need PostgreSQL faults that have nothing to do with payments |
| [Paidcheck](https://wordpress.org/plugins/paidcheck/) | your shop runs on WooCommerce |

## Credits and license

The bugs above were found and reported by others: [#735](https://github.com/wasp-lang/open-saas/issues/735), [#748](https://github.com/wasp-lang/open-saas/issues/748), [#796](https://github.com/wasp-lang/open-saas/issues/796), and the proposed fix [#802](https://github.com/wasp-lang/open-saas/pull/802). [Open SaaS](https://github.com/wasp-lang/open-saas) and [speedpy](https://github.com/speedpy/speedpy) are MIT-licensed; this project only tests them and is not connected with them or with Stripe.

[MIT](LICENSE). The report's fonts, Arimo and Noto Naskh Arabic, are under the SIL Open Font License.
