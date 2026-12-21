# Retailer feasibility spike

Research date: 2026-12-20 (US). Status: documentation verified; live authenticated integration pending.

## Requirements and outcome

Monitor new PS5 Slim disc consoles (1 TB) and the approved Costco controller bundle, prefer shipping, and consider Best Buy / Target pickup within a true 25-mile radius of configured ZIP codes. Location values live exclusively in the ignored local configuration. Accept first-party Best Buy and Target offers only.

Sony's [April 2, 2026 US price update](https://blog.playstation.com/2026/03/27/new-price-changes-for-ps5-ps5-pro-and-playstation-portal-remote-player/) sets the disc console recommended retail price at USD 649.99; the configured USD 100 markup yields a ceiling of USD 749.99 before tax. Confirm against future official changes instead of treating this as a timeless price. The bundle and official Sony listing have separate policies.

| Retailer | Product identity | Candidate data source | Decision |
|---|---|---|---|
| Best Buy | First-party SKU 6646419; model 1000049888 | Documented Products and Stores APIs | First authenticated probe |
| Target | TCIN 90188801 | Official product page / app; no suitable authorized consumer inventory API identified | Use retailer alerts when offered; automated adapter pending authorized access |
| Costco | Item 1792105 (disc console + extra controller) | Official product page; no suitable authorized consumer shipping inventory API identified | External alerts / manual purchase; automated adapter pending authorization |
| PlayStation Direct | New Console 1 TB with disc drive, exact US product URL | Official product page; no suitable authorized inventory API identified | External alerts / manual purchase; automated adapter pending authorization |

Product pages and search snapshots establish product identity, not live stock for any private ZIP. Public pages may be stale, localized, or represent a marketplace offer. No claim that any listing is currently purchasable.

## Best Buy: official APIs

The [first-party listing](https://www.bestbuy.com/product/playstation-5-slim-console-1tb/JXHQ37TYLC/sku/6646419) distinguishes numeric SKU 6646419 from the shared product grouping JXHQ37TYLC. The group can render alternate marketplace SKUs; for example, [SKU 13368015](https://www.bestbuy.com/product/playstation-5-slim-console-1tb/JXHQ37TYLC/sku/13368015) was associated with a third-party seller in a retrieved snapshot. Pin 6646419, verify model and condition and establish seller evidence; do not select the currently featured offer or merely rely on a matching price.

Official references:

- [Developer portal / API registration](https://developers.bestbuy.com/)
- [Products and Stores API documentation](https://bestbuyapis.github.io/api-documentation/) (Getting Started, Products > Availability, Stores > In-Store Availability)
- [API terms and operational policy](https://developer.bestbuy.com/legal)

### Proposed read-only requests

Credentials: obtain and activate a vendor-issued key, store it in the ignored `.env` as `BESTBUY_API_KEY` or process environment. Never log complete request URLs, exception strings, raw payloads, keys or ZIP values. No authenticated request has been made in this workspace. A single unauthenticated product request from the development environment returned HTTP 403; without a key and response provenance, this does not establish whether the retailer API works from the user's location.

```http
GET https://api.bestbuy.com/v1/products/6646419.json?apiKey=<private>
GET https://api.bestbuy.com/v1/products/6646419/stores.json?postalCode=<local_zip>&apiKey=<private>
```

Use HTTPX query parameters rather than manually interpolating credentials into URLs.

- Product data: look for SKU, model number, active/preowned flags, sale price, online availability, ordering state, pickup eligibility and inventory timestamp. Check field types rather than trusting truthy strings. The published schema does not clearly establish a first-party seller field. The pinned listing is provisional evidence of first-party identity; confirm API semantics before enabling purchase alerts.
- Online availability is a catalog-level signal that online purchase is possible, not proof of shipping to a specific ZIP. A positive value must not be presented as verified address-specific delivery. Until a supported shipping signal is validated, report only the narrower online-availability signal.
- The SKU-specific stores endpoint documents a 250-mile postal-code search and includes store identifier, distance, stock/pickup hints and an eligibility flag. Query once per local ZIP and filter the returned distance to 25 miles (inclusive), deduplicate by store ID across overlapping results. Do not confuse the general product in-store field with store-specific stock. Validate completeness, active/first-party/new/price constraints, eligibility and actual pickup behavior before sending an alert.
- A missing field, redirect, unexpected format, timeout, 401/403 or 429 is not out of stock. Do not invent location availability from incomplete data. Stop a one-shot probe on a failed request; later monitor retries/backoff must respect restrictions and distinguish credential, quota and transient problems.
- The documented limits are 50,000 requests/day and 5 requests/sec per key for the listed APIs. These are ceilings, not targets. A hypothetical 60-second cycle using four requests would consume 5,760 calls/day before retries, about 11.5% of the stated allowance. Keep a margin, avoid bursts and check the limits assigned to the actual key. Do not start recurring polling until the live probe and terms review are complete.
- Best Buy's API terms require source attribution and impose limits on retaining API content (temporary display caching, up to 72 hours). Do not maintain a historical API-data archive or commit real payload fixtures. Prefer in-memory observations and synthetic fixtures, and reassess durable deduplication/outbox design and downstream notification content under each source's terms before implementation. A local probe should not publicly publish API response data.

### Live validation gate

Run a single small round from the user's Windows PC after key activation and review of API terms. Compare the product page for the pinned SKU with the API result, verify field semantics, and check pickup via the normal retailer UI.

1. Confirm successful JSON from the product endpoint and all configured pickup regions.
2. Confirm SKU/model/condition and first-party seller mapping; verify that the price policy can be evaluated.
3. Validate pickup distance and eligibility against one visible store result (if any).
4. Establish whether online availability is sufficient for a useful, accurately labeled notification; never claim ZIP-specific shipping based on that field alone.
5. Test rate, authentication, network and malformed-response paths with synthetic responses, not by intentionally triggering throttling.

The probe is diagnostic only. No purchases, scheduled polling, Pushover alerts or historical retailer content storage.

## Target

[Product TCIN 90188801](https://www.target.com/p/playstation-5-console-slim/-/A-90188801) matches the disc-console listing. [Target's terms](https://www.target.com/c/terms-conditions/-/N-4sr7l) restrict scraping and automated data gathering; the [Target Plus integration program](https://plus.target.com/service-providers) is for marketplace partners, not a general consumer inventory API. Do not use undocumented internal calls, embedded site credentials or circumvent verification. Target [documents back-in-stock alerts](https://www.target.com/help/article/000063023) for eligible items via app push/email, with exclusions and no store-inventory alerts. Manual [store lookup](https://www.target.com/help/article/000061976) remains available.

## Costco

[Item 1792105](https://www.costco.com/p/-/Sony-Playstation-5-Slim-Disc-Console-and-DualSense-Controller-Bundle/1792105) identifies the bundle; a retrieved product page showed an unavailable state, which does not establish inventory for user-specific delivery. [Costco site terms, section 9](https://www.costco.com/f/-/terms-and-conditions-of-use), updated October 7, 2026, restrict scraping and software interacting with the service without written consent. No appropriate documented authorized shipping-inventory route identified. Defer automated monitoring from the custom app; an approved feed or written permission could change this decision.

## PlayStation Direct

[Official new disc console](https://direct.playstation.com/en-us/buy-consoles/playstation5-console-1-tb) identifies the 1 TB model with disc drive, not refurbished/digital. [Direct store terms, section 15](https://direct.playstation.com/en-us/terms-of-service) limit unauthorized access and obtaining information through means not intentionally available. [General PlayStation website terms, section 10](https://www.playstation.com/en-us/legal/website-terms-of-use/) restrict automated mining/monitoring; applicability of general website terms to the separate Direct storefront needs confirmation. No suitable public authorized inventory API or clear automated access permission identified, so defer custom polling. A publicly readable page alone is not a sufficient authorization finding.

## Immediate redundancy and next decision

Keep TrackaLacker running while the custom monitor is built. [TrackaLacker's own guidance](https://www.trackalacker.com/help/notification-channels) prioritizes app push and supports browser/email backup. Use retailer-provided alerts where available. A third-party data service would need independently verified authority, freshness, first-party/condition/location semantics and acceptable cost before integration.

Proceed with Best Buy as the first *candidate* adapter. If API key issuance fails or the data cannot reliably establish our criteria, do not silently switch to an undocumented endpoint; evaluate a permitted provider or revise the scope. Continue with configuration/domain design and Pushover integration only after clarifying this risk. No retailer-specific automated coverage has been validated yet.
