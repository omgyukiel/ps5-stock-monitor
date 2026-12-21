# Runtime architecture

The monitor composes private configuration, source-specific adapters, per-region state and a shared Pushover client. The application does not purchase items.

```text
CLI → preflight (all selected sources) → independent vendor tasks
           │                                │
           │                        reusable HTTPX clients
           │                        or isolated Firefox contexts
           │                                │
           │                      validated inventory results
           │                                │
           │                       per-vendor/region episode
           └───────────────────── shared Pushover notifier
```

## Responsibilities

- `config.py`: strict source settings and guarded secret loading. Selected sources must have their private inputs. No credentials or raw exception metadata are printed.
- `application.py`: preflight, async task supervision, resource ownership, and one-shot probe dispatch. Each vendor owns its HTTPX client; Best Buy owns a Firefox browser with one context per region, using the configured headed/headless mode without automatic fallback. A single Pushover client serializes notifications, and the application prevents further sends after an uncertain or rejected delivery.
- `adapters/`: retailer-specific identity and response validation. Shared bounded JSON retrieval rejects redirects, non-success status codes, oversized payloads, duplicate JSON keys and invalid data. Best Buy's page validation requires the correct product, selected store, first-party seller and consistent marker snapshots before a possible-restock signal. The locator declines device-location requests and requires refreshed, stable displayed store identities and distances, not only a changed ZIP heading, before selecting the first result.
- `listing_watch.py`: repeated checks, serial scheduling and a separate episode per region; Costco/PlayStation use one unregionalized episode; Target uses round-robin.
- `bestbuy_browser_watch.py`: concurrent regional cycles. A failure cancels outstanding checks and aborts the cycle before any stock notifications.
- `monitor_status.py`: optional in-memory projection of validated observations, per-region check and alert counts, and vendor lifecycle. It never controls polling or notifications.
- `dashboard.py`: optional loopback-only HTTP server exposing that projection to a packaged HTML page; browser refreshes read snapshots, never poll retailers. Only explicitly selected monitoring data enters the snapshot; credentials and raw payloads are excluded.
- `notifications.py`: message formatting, provider response validation and explicit test labeling.
- `signals.py` / `models.py`: parsing status and inventory evidence, separate from delivery eligibility. `policy.py` pins listing identities.

## Evidence and failure contract

Malformed, unknown, conflicting or inaccessible observations never initiate or re-arm episodes. The first valid positive signal sends an alert. Explicit unavailable evidence re-arms one episode; additional valid positives while alerted are deduplicated. Advisory and reported stock signals are not verified purchase eligibility. Per-episode state is in memory, not persisted across restarts.

The application starts selected vendor tasks together. An ordinary source failure, including denial or throttling, ends that vendor only; no automated retry or fallback is attempted. If notification delivery is uncertain or rejected, the entire application stops, without retries. Task cancellation closes transports and browser contexts; a manual exit cancels all active work.

## Verification boundaries

Offline tests protect response parsing, exact alert semantics, scheduling, notification formatting, failure isolation and resource cancellation. Mocked Playwright tests establish expected UI behavior, not live rendering or live regional concurrency. Live restock behavior and VPS operation require separate manual validation.
