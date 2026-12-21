# System design — first production slice

## Requirements

Monitor new PS5 Slim disc consoles and the approved Costco bundle, initially using an authorized source if the live feasibility gate passes. Best Buy developer-key registration is currently blocked; the diagnostic probe is dormant, not an active integration. Shipping is preferred; Best Buy and Target pickup must be within the configured 25-mile search radius. Only first-party offers qualify. The standalone Best Buy/Target price ceiling is configurable MSRP + markup; official Sony/Costco listings do not share that ceiling. The system notifies, never checks out.

Windows, macOS and Linux should run the same code. A later VPS will run a single process with private configuration and secrets supplied separately. Do not commit private locations, credentials, logs, raw payloads, or runtime database content.

## Architecture and boundaries

```
retailer adapter (experimental PS / Costco probes) -> StockObservation
                                             |
                                             v
                                   freshness + scope + policy
                                             |
                                             v
                                     transition gate (offline)
                                             |
                                             v
                                    candidate / outbox (pending)
                                             |
                                             v
                                  Pushover sender (phone tested)
```

Use a modular monolith. HTTPX clients should be persistent for each vendor with bounded timeouts, no secret-bearing request URLs in logs, and conservative per-vendor rate handling. Keep network I/O separate from domain policy; use synthetic transports for tests. The experimental PlayStation and Costco adapters use a shared HTTPX transport that makes one bounded request per call to their pinned public product URLs. Its optional foreground watcher is a separate advisory path, not an authorized inventory feed or a production poller. Do not activate production polling on an unverified endpoint.

## Domain invariants

- The product registry pins seller-specific product identifiers and public links.
- Inventory identity distinguishes vendor, listing, fulfillment and location. Shipping has an explicit ZIP or verified nationwide scope; pickup identifies a store. Generic online availability is a separate fulfillment value and is **not** shipping.
- Availability is in stock, out of stock, or unknown. Unknown evidence is not negative stock evidence and must not reset deduplication state.
- Product identity, condition, seller, fulfillment and location require positive evidence before approval. An in-stock signal alone is insufficient. Any required price without a verified ceiling is ineligible.
- Pickup requires positive fulfillment evidence, a matching configured ZIP, and a distance at or below the configured radius. Overlapping store results will use the same inventory identity.
- Timestamps are timezone-aware UTC; use decimal currency values instead of binary floating-point comparisons.
- Eligibility is a pure function with an explicit reason. It is not a notification event or a guarantee of successful checkout. Freshness and eligibility must also be checked immediately before dispatch once scheduling exists.

## Transition gate (implemented, offline)

The gate tracks the newest observation timestamp and whether a candidate has already been emitted for the current eligible episode, independently for each inventory key. Initial eligibility creates a candidate; repeated eligibility does not. A verified out-of-stock observation for the exact scoped offer, or a verified price above the cap, ends the episode. Unknown, incomplete, unverified, disabled or out-of-scope evidence cannot end it. The default maximum observation age is two minutes (provisional, not a source SLA); age is checked against an injected UTC-aware clock, and future or non-increasing timestamps are rejected. Unknown observations move the watermark forward so late responses cannot override newer evidence.

This is an in-memory, single-process state machine exercised using synthetic observations. Candidate emission does not mean delivery was attempted or accepted. On restart the state is lost. The production design must atomically record a candidate and its delivery work, respect approved retention terms, and revalidate freshness before sending. Do not activate it as a live notifier until a legitimate source and that delivery path are available.

## Experimental public-page advisory path

The first PlayStation Direct live diagnostic returned HTTP 200 and showed the pinned product, no matching structured offer, restock wording, and no cart button. The user's browser rendered an unavailable state. Negative state is corroborated for that example; positive markup remains unverified. The public HTML parser now derives a separate `PageSignal`: exact product scope and unavailable text, an enabled scoped cart control or matching structured in-stock offer, conflicting evidence, or unknown. This never promotes generic online indicators into verified fulfillment. The foreground watcher converts a possible-positive episode to a clearly labeled advisory Pushover message linking the pinned public listing. Unknown signals do not re-arm the episode; explicit negative indicators do. It uses one serial request per check, at least 60 seconds after completion, separate HTTP clients for the retailer and Pushover, and stops on access/transport/identity/delivery failures. State is in memory. Static HTML does not prove a live buy control or delivery; the possible-restock path is separate from purchase eligibility.

The second experimental adapter targets Costco item 1792105. It isolates shipping clues from warehouse/same-day indicators by requiring the recognized purchase section and either a unique ZIP/ZIP+4 control with adjacent delivery status, a specifically labeled standard-delivery tile, or an explicit delivery-unavailable banner. It compares only the page's displayed region with the private configuration and does not transmit ZIPs. Its `PageSignal` and the PlayStation signal share a serial, source-independent advisory loop and in-memory episode gate. The notification always identifies the retailer, is explicitly potential rather than verified, and links the pinned listing. Costco's first live HTTPX request succeeded, but it returned no delivery clue. The owner reported a rendered ZIP+4 and explicit unavailable tile/banner, and confirmed anonymous ZIP selection. The updated markup interpretation is synthetic-tested; the follow-up anonymous HTTPX response confirmed none of the delivery markers, and a real positive remains unverified. The two foreground processes are independently stoppable and use separate HTTP clients.

For Costco specifically, the optional browser adapter is an alternate acquisition layer: a fresh visible Chromium context, manual signed-out ZIP selection, bounded local DOM polling, and one or multiple isolated anonymous contexts. The same rendered HTML parser and advisory delivery gate are reused. The first snapshot must match the requested private region and have a known standard-delivery indicator; subsequent reloads must retain that match or the watcher stops. The regular HTTPX path remains untouched for PlayStation. Browser context is ephemeral with no saved credentials or cookie export. Automatic selection uses the live-inspected dialog, labeled ZIP textbox and change-delivery button, one submission, strict matching, and manual fallback without repeating a submitted action. All-region startup consumes each matching observation immediately, then serial round-robin uses a shared configurable gap between Costco reloads (60 seconds by default, minimum 30; approximately 180 or 90 seconds per region with three, respectively, plus render time). Region-local episode gates prevent duplicate alerts while allowing independent restocks; missing context or an access block stops the full process rather than using another context as a workaround. Browser subresource traffic differs from one HTTPX GET. An explicit shipping lookup error or bare Unavailable is unknown rather than verified out of stock. The browser reports only aggregate first-party fetch/XHR error status codes; persistent unknown delivery context stops monitoring without rerouting. Playwright is an optional locked dependency, so offline tests and basic monitor installation still work without installing a browser binary.

## Configuration and secrets

Validate private YAML at startup without printing location values or validation inputs. Sample configuration has no actual locations. Use process environment variables or the ignored .env file for Pushover and retailer-issued keys. Credentials are never CLI arguments, committed, or included in raw logs.

## Delivery and retention

Pushover receives a form-encoded POST over HTTPS. A successful response is acceptance/queueing, not a guarantee of device delivery. Do not automatically retry invalid input or quota exhaustion. Uncertain delivery may have been accepted; retries can produce duplicates. A future outbox worker needs a bounded retry policy respecting Pushover's minimum retry delay, stale-alert expiration, and source-specific data retention limitations.

Best Buy's API terms limit storing its response content. Do not build an indefinite inventory history archive; keep live observations in memory and evaluate permissible storage of app-owned deduplication metadata before adding persistence. See [retailer research](retailer-research.md).

## Verification gates

1. Offline: configuration validation, strict policy decisions and mocked notification protocol.
2. Phone: explicit notification test from the user's PC; receipt confirmed by project owner.
3. Retailer: a developer key, valid product and pickup responses, seller/condition evidence, location-specific availability semantics. See the diagnostic probe.
4. Offline transitions: synthetic observations produce and suppress alert candidates. Live vertical slice remains pending: only validated observations from permitted sources can be dispatched. Add bounded polling, durable deduplication/outbox where permitted, and health reporting after a real source is validated.
5. Deployment: local reliability and Windows validation before a Linux Docker/VPS deployment.

The repository implements normalized models, eligibility, an independent Pushover sender, a user-invoked phone test and an offline transition simulation. An experimental PlayStation public listing diagnostic and optional foreground advisory watcher are available; neither verifies shipping or sends purchase-ready alerts.
