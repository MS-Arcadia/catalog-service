# Arcadia — Catalog Service

Game publishing and ownership for [Arcadia](../PHASE01/README.md). Developers register
games, Support reviews them, developers price and publish them — and the purchase saga
grants entitlements here.

Python 3.12, FastAPI, clean architecture, PostgreSQL, Kafka.

---

## Quick start

Self-contained: the tests need no database and no broker.

```bash
make install
make test
make docker
```

To run it, the service needs Postgres and Kafka, which the [infra](../infra) repo starts:

```bash
cd ../infra && make images && make up && make wait
curl -s localhost:8082/readyz
```

Interactive API docs at http://localhost:8082/docs.

---

## What it does

Requirement 1.3 of the requirements document, plus the ownership half of 1.4.

| Capability | Notes |
|---|---|
| Register and edit a game | Title, description, minimum requirements, genres, tags |
| Upload and remove builds | Requirement 1.3: no second Support approval needed |
| Teaser and screenshots | Stored as media ids; the bytes live in the media service |
| Support review | Approve, or reject with a **mandatory** explanation |
| Appeal | A developer contests a rejection; it goes back into the queue |
| Pricing | Support proposes; the developer accepts or counters |
| Publication | Staff publish after the developer answers the price |
| Ownership | Granted and revoked by the purchase saga, over Kafka |
| Entitlement checks | What the order and review services ask about |

---

## Architecture

Clean architecture, with the dependency rule enforced by the package layout: nothing in
`domain` or `application` imports a driver, a broker client or a transport.

```
app/
├── domain/                 the business rules
│   ├── game.py             the Game aggregate and the publishing state machine
│   └── ownership.py        the Ownership entity
├── application/            use cases
│   ├── ports.py            the interfaces — the dependency inversion, made concrete
│   ├── game_service.py     what a developer does
│   ├── workflow_service.py submit → review → appeal → price → publish
│   ├── ownership_service.py the saga participant
│   ├── events.py           the event and command names — a cross-repository contract
│   └── dto.py              request and response shapes, separate from the aggregates
├── adapters/
│   ├── inbound/rest/       FastAPI routers
│   ├── inbound/consumer.py Kafka command handlers
│   └── outbound/           PostgreSQL repositories, the outbox publisher
├── platform/               general-purpose plumbing — see below
├── config.py               environment loading, validated at boot
└── bootstrap.py            the only place that chooses concrete infrastructure
migrations/                 numbered SQL, applied once, checksummed
tests/                      domain, use cases with in-memory fakes, and the HTTP edge
```

### What `app/platform` is

Plumbing with no business knowledge in it: an exact money type, the error taxonomy, the
outbox machinery, JWT verification, the HTTP edge, structured logging, SQL migrations.

It is vendored into each service rather than shared from one repository. A shared module
across five services in three languages would mean a path dependency to a sibling
checkout, a Docker build context spanning two repositories, and CI checking out both —
real, daily cost. When a fourth Python service arrives, publishing this directory as a
package is a short job, and at that point it can be a properly versioned dependency
instead of a copy.

---

## Use cases

### Developer

| # | Use case | Notes |
|---|---|---|
| 1 | Register a game | Starts in `DRAFT` |
| 2 | Edit a draft | Title, description, requirements, genres |
| 3 | Attach media | A teaser is the store cover; images are screenshots |
| 4 | Upload a build version | Submission is refused without one |
| 5 | Submit for review | `DRAFT` → `SUBMITTED` |
| 6 | Appeal a rejection | With a note; reopens the review |
| 7 | Accept or reject a suggested price | The developer decides the final price |
| 8 | Publish | `PRICED` → `PUBLISHED` |
| 9 | Open pre-orders | Buyable before release |
| 10 | Release a pre-ordered game | Entitlements are granted, holds captured |
| 11 | Withdraw from sale | Owners keep what they bought |
| 12 | Relist | |
| 13 | Ship a patch | A new version on a published game — no return to review |
| 14 | Approve or reject a festival discount | Requirement 1.9's second half |
| 15 | List own games | Any state |

### Support

| # | Use case | Notes |
|---|---|---|
| 16 | Read the review queue | Everything waiting |
| 17 | Start a review | `SUBMITTED` → `IN_REVIEW` |
| 18 | Approve a submission | |
| 19 | Reject a submission | A note is mandatory |
| 20 | Suggest a price | A suggestion, not a decision |
| 21 | Propose a festival discount | The developer decides |

### Anyone

| # | Use case | Notes |
|---|---|---|
| 22 | Browse published games | Public — search, genre filter, sorting |
| 23 | Read one published game | Public; 404 for anything not on sale, so an id cannot be probed |
| 24 | Read own library | Owned entitlements |
| 25 | Check an entitlement | Used by Review — answers `ever_owned` as well as `active` |

### Internal, over Kafka

| # | Use case | Caller |
|---|---|---|
| 26 | Grant ownership | order-service, on a completed purchase |
| 27 | Revoke ownership | order-service, on a refund or an instalment default |

## How it talks to the rest of the platform

```mermaid
graph LR
    gw["api-gateway"] -->|"REST /catalog/*"| c["catalog-service"]
    ord["order-service"] -->|"REST: saleability<br/>(price, publishable, owned?)"| c
    rev["review-service"] -->|"REST: entitlement<br/>(ever owned?)"| c
    comm["community-service"] -->|"REST: is it published?"| c

    ord -->|"catalog-commands:<br/>GrantOwnership,<br/>RevokeOwnership"| cc(("catalog-commands"))
    cc --> c

    c -->|"game-events:<br/>GamePublished, GameSubmitted,<br/>OwnershipGranted/Revoked,<br/>PriceChanged, GameWithdrawn"| ge(("game-events"))
    ge --> notif["notification-service"]
    ge --> reco["recommendation-service"]
    ge --> fest["festival-service"]
    ge --> auth["auth-profile-service"]
    ge --> rev
    ge --> comm

    classDef s fill:#2d7dd2,stroke:#1a5a9e,color:#fff
    classDef t fill:#f5a623,stroke:#c4841c,color:#000
    class gw,c,ord,rev,comm,notif,reco,fest,auth s
    class cc,ge t
```

| Direction | Peer | Why |
|---|---|---|
| Called by | order-service | One synchronous question — may this game be sold to this person, and for how much — answered from current state, because an eventually-consistent copy would sell at yesterday's price |
| Called by | review-service | Whether a user has *ever* owned a game, so a refunded buyer can still review it |
| Called by | community-service | Posting about an unpublished game is refused |
| Consumes | `catalog-commands` | Ownership grants and revocations from the purchase saga |
| Publishes | `game-events` | Six services build read-models from it — libraries, profiles, notifications, recommendations, festivals |

## Infrastructure

| Concern | Choice |
|---|---|
| Language | Python 3.13, FastAPI |
| Storage | PostgreSQL — `arcadia_catalog`, SQLAlchemy 2 async + Alembic |
| Messaging | Kafka, transactional outbox |
| Cache | Redis |
| Port | 8082 |
| Deployment | 1 replica, HPA to 4 at 70% CPU |

## The decisions worth explaining

### The state machine, and one deviation from the diagram

```mermaid
stateDiagram-v2
    [*] --> DRAFT: developer registers
    DRAFT --> SUBMITTED: submit<br/>(needs a build)
    SUBMITTED --> IN_REVIEW: Support starts review
    IN_REVIEW --> APPROVED: approve
    IN_REVIEW --> REJECTED: reject<br/>(note required)
    REJECTED --> APPEALED: developer appeals
    APPEALED --> IN_REVIEW: Support reopens
    APPROVED --> PRICED: price accepted
    PRICED --> PUBLISHED: publish
    PRICED --> PREORDER: open pre-orders
    PREORDER --> PUBLISHED: release
    PUBLISHED --> WITHDRAWN: withdraw
    WITHDRAWN --> PUBLISHED: relist
    PUBLISHED --> [*]

    note right of PUBLISHED
        A patch does not
        return to review
    end note
    note right of WITHDRAWN
        Existing owners
        keep their entitlement
    end note
```

§6.4 of the architecture document already gave **publishing to Support**. The flow is:

Support reviews the build and **suggests a price**. The developer **accepts** that
suggestion or **rejects** it with a different price. Staff then **publish**.

### A rejection must explain itself

Enforced in the aggregate and again by a `CHECK` constraint, not by the request schema. A
developer told only "rejected" has nothing to fix and cannot write a meaningful appeal —
and the note travels on `GameRejected`, so the notification is actionable on its own.

### The review history is appended, never overwritten

A re-review adds a record. That is what lets an appeal be judged against what was
actually said the first time, and what makes the workflow auditable rather than just
current.

### A published game stays on sale through its own patch

`add_version` deliberately does not touch `state`. Requirement 1.3 is explicit that a
developer updates the build without a second approval, and sending a game back to review
for its own bugfix would take it off sale to fix itself.

The one exception: the **last** build of a published game cannot be removed. People have
paid for it.

### Ownership lives here, not in the order service

§7.4 puts it here, and the reason is sound. An order is a financial record of something
that happened once; ownership is a current fact that a refund takes away. Keeping the
entitlement next to the game means "may this user download this build" is answered
without asking another service.

### A saga refusal is an event, never an exception

The order service is not waiting on an HTTP response — it is waiting for a Kafka event.
So `grant` never raises for a business refusal: it publishes `OwnershipGrantFailed`,
which is what triggers the refund. Raising would dead-letter the command and leave a
buyer charged for a game they never received.

And a **repeated** command is answered again rather than ignored, because the reason it
repeated is almost always that the first reply was lost. A duplicate reply is harmless —
the saga only advances from the step it is on — while silence is a purchase stuck
forever.

### Money is an integer

Every amount is an `int` count of the currency's minor unit, stored as two columns rather
than a `NUMERIC`. Over the wire `amount_minor` is a **string**, matching the wallet
service, because a JavaScript client truncates integers above 2^53 without saying so.

---

## API

Full schema at `/docs`. The shape of it:

| | |
|---|---|
| `GET /v1/games` | Browse published games. The only unauthenticated route. |
| `GET /v1/games/{id}` | One published game |
| `GET /v1/games/{id}/detail` | With review history — developer and staff only |
| `GET /v1/games/mine` | A developer's own listings |
| `POST /v1/games` | Register (Developer) |
| `PATCH /v1/games/{id}` | Edit details (Developer) |
| `POST /v1/games/{id}/versions` | Attach a build (Developer) |
| `POST /v1/games/{id}/media` | Attach a teaser or screenshot (Developer) |
| `POST /v1/games/{id}/submit` | Send for review (Developer) |
| `POST /v1/games/{id}/appeal` | Contest a rejection (Developer) |
| `POST /v1/games/{id}/price/accept` | Accept Support's suggested price (Developer) |
| `POST /v1/games/{id}/price/reject` | Counter with a different price (Developer) |
| `POST /v1/games/{id}/price` | Reprice a live listing (Developer) |
| `POST /v1/games/{id}/publish` | Put it on sale (Support / Admin) |
| `GET /v1/review-queue` | Everything waiting on a reviewer (Support) |
| `POST /v1/games/{id}/review/start` | Claim a submission (Support) |
| `POST /v1/games/{id}/review/approve` | Approve (Support) |
| `POST /v1/games/{id}/review/reject` | Reject, with a note (Support) |
| `POST /v1/games/{id}/suggest-price` | Propose a price (Support) |
| `GET /v1/games/{id}/saleability` | Price + publication + ownership, in one answer |
| `GET /v1/games/{id}/entitlement` | Whether a user may play it |
| `GET /v1/library` | Your own library |

Plus `/livez`, `/readyz` and `/metrics`.

Errors are RFC 7807 problem documents with a stable machine-readable `reason` alongside
the human-readable `detail`, so a client branches on the rule that was broken rather than
parsing prose.

### Events

Published on `game-events`:

`GameSubmitted`, `GameApproved`, `GameRejected`, `GameAppealed`, `GamePriceSuggested`,
`GamePriceSet`, `GamePublished`, `GameUpdated`, `GameVersionAdded`, `OwnershipGranted`,
`OwnershipRevoked`, `OwnershipGrantFailed`.

Consumed from `catalog-commands`: `GrantOwnershipCommand`, `RevokeOwnershipCommand` —
both from the order service's purchase saga. Unhandled types on that topic are
dead-lettered rather than ignored: it is a dedicated command topic, so a message nobody
handles means a contract violation worth an operator's attention.

---

## Configuration

| | Required | |
|---|---|---|
| `DATABASE_URL` | yes | PostgreSQL DSN. `postgres://` is accepted and rewritten. |
| `JWT_SECRET` | yes | Must match Auth. At least 32 characters. |
| `KAFKA_BROKERS` | | Comma-separated. Default `localhost:9092`. |
| `KAFKA_ENABLED` | | `false` runs the service with no broker, for local work. |
| `CURRENCY` | | Default `IRR`. |
| `HTTP_PORT` | | Default `8082`. |
| `RUN_MIGRATIONS` | | Default `true`. Applied at boot behind an advisory lock. |

Validation happens at boot, so a misconfigured service refuses to start rather than
failing on the first request that needs the missing value. A development JWT secret is
refused outright in production.

---

## Testing

```bash
make test
```

No database, no broker, no wall clock — every dependency is behind a port with an
in-memory fake. That is a check on the architecture as much as a convenience: if a use
case needed real infrastructure to test, the dependency rule would have been broken
somewhere.

The tests worth reading first:

* `test_publishing_workflow.py` — the state machine, one rule per test
* `test_ownership_saga.py` — idempotency and the "a refusal is an event" property
* `test_api_authorisation.py` — 401, 403, and that a refresh token is not a credential
* `test_money.py` — that the 70/30 split never loses or invents a minor unit

---

## Operational notes

**Watch the outbox.** `/readyz` reports the outbox as DEGRADED rather than DOWN when the
backlog grows: events queue durably in the table and drain when the broker returns, so
failing readiness would take the catalogue offline because a broker hiccupped. A backlog
that keeps growing means the dispatcher is wedged, not busy.

**`catalog-commands.dlq` should be empty.** Anything in it is a purchase whose ownership
grant was refused for a reason the code did not anticipate. Each one is a buyer whose
money moved and whose entitlement did not.

**A migration is never edited after it is applied.** The runner checksums them and refuses
to boot if one changed, and CI catches the edit in review. Add a new file instead.
