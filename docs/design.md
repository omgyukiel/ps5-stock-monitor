# System design — first production slice

## Requirements

Monitor new PS5 Slim disc consoles and the approved Costco bundle, initially using an authorized source if the live feasibility gate passes. Best Buy developer-key registration is currently blocked; the diagnostic probe is dormant, not an active integration. Shipping is preferred; Best Buy and Target pickup must be within the configured 25-mile search radius. Only first-party offers qualify. The standalone Best Buy/Target price ceiling is configurable MSRP + markup; official Sony/Costco listings do not share that ceiling. The system notifies, never checks out.

Windows, macOS and Linux should run the same code. A later VPS will run a single process with private configuration and secrets supplied separately. Do not commit private locations, credentials, logs, raw payloads, or runtime database content.

## Architecture and boundaries

```
retailer adapter -> StockObservation -> evaluate_alert
                       |                    |
                       |                    v
                       |            eligible observation
                       |                    |
                       v                    v
                  health signal     transition / dedup policy (planned)
                                            |
                                            v
                                   notification delivery
                                      -> Pushover
```

Use a modular monolith. HTTPX clients should be persistent for each vendor with bounded timeouts, no secret-bearing request URLs in logs, and conservative per-vendor rate handling. Keep network I/O separate from domain policy; use synthetic transports for tests. Do not build production polling on an unverified endpoint.

## Domain invariants

- The product registry pins seller-specific product identifiers and public links.
- Inventory identity distinguishes vendor, listing, fulfillment and location. Shipping has an explicit ZIP or verified nationwide scope; pickup identifies a store. Generic online availability is a separate fulfillment value and is **not** shipping.
- Availability is in stock, out of stock, or unknown. Unknown evidence is not negative stock evidence and must not reset a later deduplication state.
- Product identity, condition, seller, fulfillment and location require positive evidence before approval. An in-stock signal alone is insufficient. Any required price without a verified ceiling is ineligible.
- Pickup requires positive fulfillment evidence, a matching configured ZIP, and a distance at or below the configured radius. Overlapping store results will use the same inventory identity.
- Timestamps are timezone-aware UTC; use decimal currency values instead of binary floating-point comparisons.
- Eligibility is a pure function with an explicit reason. It is not a notification event, deduplication mechanism or a guarantee of successful checkout. Freshness and eligibility must be checked before dispatch once scheduling exists.

## Configuration and secrets

Validate private YAML at startup without printing location values or validation inputs. Sample configuration has no actual locations. Use process environment variables or the ignored .env file for Pushover and retailer-issued keys. Credentials are never CLI arguments, committed, or included in raw logs.

## Delivery and retention

Pushover receives a form-encoded POST over HTTPS. A successful response is acceptance/queueing, not a guarantee of device delivery. Do not automatically retry invalid input or quota exhaustion. Uncertain delivery may have been accepted; retries can produce duplicates. A future outbox worker needs a bounded retry policy respecting Pushover's minimum retry delay, stale-alert expiration, and source-specific data retention limitations.

Best Buy's API terms limit storing its response content. Do not build an indefinite inventory history archive; keep live observations in memory and evaluate permissible storage of app-owned deduplication metadata before adding persistence. See [retailer research](retailer-research.md).

## Verification gates

1. Offline: configuration validation, strict policy decisions and mocked notification protocol.
2. Phone: user sends an explicit normal-priority test notification from their PC; confirm receipt.
3. Retailer: a developer key, valid product and pickup responses, seller/condition evidence, location-specific availability semantics. See the diagnostic probe.
4. Vertical slice: only an authenticated, validated observation becomes an alert. Then add bounded polling, persisted deduplication/outbox where permitted, and health reporting.
5. Deployment: local reliability and Windows validation before a Linux Docker/VPS deployment.

The repository implements normalized models, eligibility, an independent Pushover sender, and a user-invoked phone test. It does not start a stock monitor or claim real inventory results. See the README for the explicit phone test and email backup.
