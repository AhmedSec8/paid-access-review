# The settings file

One YAML file describes your app. No code is needed. Two complete examples:
[Open SaaS](../benchmarks/open-saas/paid-access-review.yaml) (Node.js, credits
and subscriptions) and [speedpy](../benchmarks/speedpy/paid-access-review.yaml)
(Django, subscriptions only).

Your app and its PostgreSQL database must be services in one Docker Compose
file, and the app's image must already be built: the tool never builds it.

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

## Required

| Key | Meaning |
|---|---|
| `app.compose`, `app.service`, `app.port` | where the app runs |
| `app.webhook`, `app.ready` | the webhook path, and a path that shows the app is up |
| `stripe.api_key_env`, `stripe.webhook_secret_env` | names of the app's variables; the tool fills them with its own test values |
| `database.service`, `user`, `password`, `name`, `url_env` | the database, and the variable holding its URL |
| `customers.create` | one SQL statement that adds a customer already linked to Stripe: `:id` (a UUID), `:customer` (email), `:stripe_customer` |
| `access.query`, `access.credits` | one SQL query that returns what `:customer` has, and the credits column in it (`select 0 as credits, ...` if you sell none) |
| `products` | each Stripe price id, with `credits` or `subscription`; `amount` is in cents |

## Optional

| Key | Meaning |
|---|---|
| `app.env` | extra variables for the app; `{gateway}` and `{smtp_port}` point to a local mail sink |
| `app.success_path` | the page after checkout, e.g. `/success?session_id={session_id}`; without it, case A5 is not tested |
| `app.ca_env` | variables that make the app trust a local certificate (four common ones by default) |
| `app.ca_files` | certificate files a Stripe library ships and reads on its own, e.g. in stripe-python |
| `database.url` | the URL format, if yours differs from `postgresql://{user}:{password}@{host}:{port}/{name}?sslmode=disable` |
| `customers.use_credits` | one SQL statement that spends `:amount` credits of `:customer`; needed by G3 and G6 |
| `customers.metadata` | values your app expects in Stripe metadata, each an SQL query or `{exec: <command in the app container>}` |
| `access.subscription` | the column, and the values in it that mean "has access"; needed by B5 and group F |
| `access.plan` | the column with the plan name; needed to judge a plan change |

## Policy

These are your business decisions. Leave a key out and the report asks you,
instead of guessing.

| Key | Values |
|---|---|
| `bank_debit_pending`, `subscription_past_due`, `subscription_canceled_now` | `access` or `no_access` |
| `refund_full`, `refund_partial`, `dispute_open`, `dispute_lost` | `remove` or `keep` |

## Commands

```sh
par run paid-access-review.yaml                 # all cases, into par-results/
par run paid-access-review.yaml --cases A B C1  # some cases or groups
par report par-results/results.json --out par-results/report.html
par report par-results/results.json --out sample.html --anonymize  # hides the app's name, emails and ids
par cases                                       # list the cases
```

`par run` exits with 0 when no fault was found and 1 when there was at least
one. 2 means wrong settings, 3 refused for safety, 4 the test environment did
not start, 5 an error in the tool. After 2 to 5 there is no verdict.
