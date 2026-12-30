# The settings file

One YAML file describes your app. No code is needed. Two complete examples:
[Open SaaS](../benchmarks/open-saas/paid-access-review.yaml) (Node.js, credits
and subscriptions) and [speedpy](../benchmarks/speedpy/paid-access-review.yaml)
(Django, subscriptions only).

Your app and its PostgreSQL database must be services in one Docker Compose
file, and the app's image must already be built: the tool never builds it.

Start with `par check paid-access-review.yaml`. It starts everything, makes one
normal purchase, and says which setting does not fit. `par run` does the same
before the first case.

```yaml
name: my-shop
app:
  compose: compose.yaml          # path relative to this file
  service: web                   # the app's service name
  port: 3000                     # the port inside the container
  webhook: /api/stripe/webhook   # where Stripe events arrive
  ready: /                       # any path; the app is up once it answers below 500
stripe:
  api_key_env: STRIPE_SECRET_KEY
  webhook_secret_env: STRIPE_WEBHOOK_SECRET
database:
  service: db
  user: app
  password: local-only
  name: app
  url_env: DATABASE_URL
customers:
  create: >-
    insert into users (id, email, stripe_customer_id)
    values (:id, :customer, :stripe_customer)
access:
  query: select credits, plan_status, plan from users where email = :customer
  credits: credits
  subscription: { column: plan_status, active: [active, trialing] }
  plan: plan
products:
  price_credits_10: { credits: 10, amount: 990 }
  price_pro:        { subscription: pro, amount: 1900 }
policy:
  refund_full: remove
```

## Where to find the values

1. **The webhook:** the route that receives Stripe events (`app.webhook`), and
   a path that answers when the app is up (`app.ready`).
2. **The variable names** for the Stripe secret key, the webhook secret and the
   database URL. The tool fills in its own test values.
3. **The link to Stripe:** how your app stores a customer's Stripe id. Write
   `customers.create` as one INSERT. If the app expects a value in Checkout or
   subscription metadata, such as an account reference, add it under
   `customers.metadata`, or under `customers.client_reference_id` if it uses
   Stripe's field of that name.
4. **The access:** copy the check your app itself makes. `access.query` returns
   one row per customer, and `access.subscription.active` lists the values that
   mean "has access".
5. **The products:** each Stripe price id, with its credits or its subscription.
   A subscription that brings credits with every payment cannot be checked yet:
   leave its credits out, and its access is checked alone.
6. **The policy:** write down only what you have decided. What is missing
   becomes a question in the report.
7. **Workers:** if webhooks go into a queue and another service does the work,
   name that service under `app.workers`.
8. **Certificates:** some Stripe libraries bring their own certificate file,
   stripe-python for example. List it under `app.ca_files`.

## Required

| Key | Meaning |
|---|---|
| `app.compose`, `app.service`, `app.port` | where the app runs |
| `app.webhook`, `app.ready` | the webhook path, and a path that shows the app is up |
| `stripe.api_key_env`, `stripe.webhook_secret_env` | names of the app's variables; the tool fills them with its own test values |
| `database.service`, `user`, `password`, `name`, `url_env` | the database, and the variable holding its URL. An app that takes the address in parts leaves `url_env` out and has `{db_host}` and `{db_port}` in `app.env`, for example `DB_HOST: "{db_host}"` |
| `customers.create` | one SQL statement that adds a customer already linked to Stripe: `:id` (a UUID), `:customer` (email), `:stripe_customer` |
| `access.query` | one SQL query that returns what `:customer` has |
| `access.credits` | the credits column in it, if you sell credits |
| `access.subscription` | the column, and the values in it that mean "has access", if you sell subscriptions; without it B5 and group F are not tested |
| `products` | each Stripe price id, with `credits` or `subscription`; `amount` is in cents |

## Optional

| Key | Meaning |
|---|---|
| `app.env` | extra variables for the app; `{gateway}` and `{smtp_port}` point to a local mail sink, `{db_host}` and `{db_port}` to the database |
| `app.workers` | services that run the app's code beside it, such as a queue worker; they get the same variables, and are stopped and started together with the app |
| `app.settle_within` | seconds to wait for work done after the answer; 45 with workers, else 0. The wait ends as soon as the app's database traffic is quiet and the result is right |
| `app.start_within` | seconds the app has to start; 120 if left out. An app that stops on its own ends the wait at once |
| `app.success_path` | the page after checkout, if your server gives access there, e.g. `/success?session_id={session_id}`. A1 opens it after the events, B6 without them, and A5 without a payment; always without a sign-in. Without it A5 is not tested, and B6 looks at webhooks alone |
| `app.ca_env` | variables that make the app trust a local certificate (four common ones by default) |
| `app.ca_files` | certificate files a Stripe library ships and reads on its own, e.g. in stripe-python |
| `database.url` | the URL format, if yours differs from `postgresql://{user}:{password}@{host}:{port}/{name}?sslmode=disable` |
| `customers.create_new` | one SQL statement that adds a customer as they are when they pay for the first time. Leave `:stripe_customer` out if your app does not know it by then; needed by A7, unless `customers.create` has no `:stripe_customer` anyway |
| `customers.use_credits` | one SQL statement that spends `:amount` credits of `:customer`; needed by G3 and G6 |
| `customers.metadata` | values your app expects in Stripe metadata, each an SQL query or `{exec: <command in the app container>}` |
| `customers.client_reference_id` | the value your app hands to Checkout under this name, given in the same two ways |
| `access.plan` | the column with the plan name; needed to judge a plan change |

## What is started

- The app service with its own number of copies (`deploy.replicas`). Deliveries
  go to the copies in turn, and case B2 sends one to each at the same moment.
- The services under `app.workers`.
- What these and the database depend on, in the order the compose file asks
  for: started, healthy, or finished, such as a migration. A job that has to
  finish gets the app's variables too.

Other services are not started; the run names them. All of them are on a
network without a way out, with no published ports and no fixed container
names, so your own copy of the app can keep running.

Data you already have is not used: the database starts empty, also when the
compose file keeps it in a folder such as `./data` or in an external volume.
Your schema has to come from the image, a start script or a migration job.

An app that wants an encrypted connection to its database gets one. Set
`database.url` with the `sslmode` it uses; the certificate for `verify-full` is
`/par/ca.pem` in the container.

## What the Stripe stand-in knows

Reading customers, subscriptions, invoices, payment intents, charges, checkout
sessions with their line items, prices and products by id, their usual lists,
`expand`, and writing a customer or the metadata of a subscription. Anything
else is answered with an error and named in the results. A fault found in a
case that asked for such a thing is reported as not tested, because it may
come from the stand-in.

## Accepted faults

Some faults are a decision, not a surprise. Name them with your reason, and
they no longer fail the run; the report still shows them:

```yaml
accepted:
  B6: a job compares with Stripe every night
  G4: we ask new customers to sign up again after a restore
```

## Policy

These are your business decisions. Leave a key out and the report asks you,
instead of guessing.

| Key | Values |
|---|---|
| `bank_debit_pending`, `subscription_past_due`, `subscription_canceled_now` | `access` or `no_access` |
| `refund_full`, `refund_partial`, `dispute_open`, `dispute_lost` | `remove` or `keep` |

## Commands

```sh
par check paid-access-review.yaml               # do the settings fit the app?
par run paid-access-review.yaml                 # all cases, into par-results/
par run paid-access-review.yaml --cases A B C1  # some cases or groups
par report par-results/results.json --out par-results/report.html
par report par-results/results.json --out sample.html --anonymize  # hides the app's name, emails and ids
par cases                                       # list the cases
```

| `par run` ends with | Meaning |
|---|---|
| 0 | every case ran, and no fault was found that is not accepted |
| 1 | at least one fault |
| 2 | the settings are wrong or do not fit the app; nothing was checked |
| 3 | refused for safety, for example near a live Stripe key |
| 4 | the app or something it needs did not start |
| 5 | an error in the tool |
| 6 | no fault, but a case could not run; the report says why |
| 130, 143 | stopped by Ctrl+C, or from outside; the containers have been removed |

A whole run takes from a few minutes to half an hour. A line for each finished
case shows how far it is.

`--keep` keeps the app running after the cases, until Ctrl+C, so you can look
at it and at its database. If a result surprises you, run that case again on
its own.

In GitHub Actions, everything but 0 fails the job. `fail-on-bug: "false"` lets
1 pass; it never lets a run pass that checked nothing.

If the tool finds a fault in somebody else's app that is not public yet, report
it to its maintainers privately.
