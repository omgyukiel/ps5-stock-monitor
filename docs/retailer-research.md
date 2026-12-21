# Retailer feasibility spike

Research date: 2026-12-20 (US). Status: documented interface verified; Best Buy registration blocked, live authenticated integration deferred.

## Requirements and outcome

Monitor new PS5 Slim disc consoles (1 TB) and the approved Costco controller bundle, prefer shipping, and consider Best Buy / Target pickup within a true 25-mile radius of configured ZIP codes. Location values live exclusively in the ignored local configuration. Accept first-party Best Buy and Target offers only.

Sony's [April 2, 2026 US price update](https://blog.playstation.com/2026/03/27/new-price-changes-for-ps5-ps5-pro-and-playstation-portal-remote-player/) sets the disc console recommended retail price at USD 649.99; the configured USD 100 markup yields a ceiling of USD 749.99 before tax. Confirm against future official changes instead of treating this as a timeless price. The bundle and official Sony listing have separate policies.

| Retailer | Product identity | Candidate data source | Decision |
|---|---|---|---|
| Best Buy | First-party SKU 6646419; model 1000049888 | Documented Products and Stores APIs | Registration blocked; diagnostic probe available if authorized key becomes available |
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

### Registration status

A developer registration attempt was rejected because free and educational email domains are not currently accepted. The [official Query Builder](https://bestbuyapis.github.io/bby-query-builder/#/productSearch) has an API-key input and uses the same developer API; it is not an unauthenticated feed. Do not use a borrowed, embedded, or leaked key, or an employer address without permission. Keep the authenticated probe dormant pending a legitimately issued key. The application must remain useful for local configuration and notification testing without that key.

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

[Item 1792105](https://www.costco.com/p/-/Sony-Playstation-5-Slim-Disc-Console-and-DualSense-Controller-Bundle/1792105) identifies the bundle; a retrieved product page showed an unavailable state, which does not establish inventory for user-specific delivery. [Costco site terms, section 9](https://www.costco.com/f/-/terms-and-conditions-of-use), updated October 7, 2026, restrict scraping and software interacting with the service without written consent. No appropriate documented authorized shipping-inventory route identified. Following the owner's decision to proceed with public-listing experiments, the keyless diagnostic reads one pinned public product URL after explicit acknowledgment; this is not retailer permission and does not bypass access controls.

The indexed product page showed the exact bundle title and item number, a "How To Get It" section, and a warehouse availability label. Other indexed Costco product pages show a displayed ZIP control followed by a delivery availability label and distinct warehouse stock. These are clues for parsing, not live evidence for the user's ZIPs. The experimental Costco adapter requires exact title/item identity and a purchase section; it interprets delivery status when adjacent to a unique displayed ZIP/ZIP+4 control with explicit delivery/shipping context, or in a clearly identified standard-delivery tile or explicit delivery-unavailable banner. A tile without ZIP only supports an unlocalized listing-level advisory. Warehouse-only availability and loading/ambiguous states remain unknown. It compares the displayed location to private local ZIPs solely in memory. No local ZIP is sent or printed. The shared HTTPX transport and foreground advisory loop are covered by synthetic tests. The project owner's initial live HTTPX probe returned HTTP 200 and recognized the exact item and purchase section, but shipping evidence was unknown. Their normal rendered page showed a ZIP+4, an explicitly unavailable standard-delivery tile and a delivery-unavailable banner, separate from warehouse and same-day tiles. They confirmed that setting a delivery ZIP works signed out. The parser now recognizes ZIP+4 and both the standard delivery tile and banner using synthetic markup, and reports individual evidence flags without exposing locations. The follow-up anonymous HTTPX response confirmed that none of the delivery-specific markers or location controls were visible; no default ZIP can be established. Positive shipping remains unverified. The optional Playwright fallback opens a fresh visible signed-out context, where the user manually sets one configured region using the normal public ZIP UI. It parses the rendered DOM, validates the selected region and recognized standard-delivery clue, and can reuse the context for paced reloads. No account cookie export, private endpoints, sign-in or anti-bot bypass. If the browser is blocked or no matching location/status can be established it stops. The project owner validated both the live signed-out diagnostic and the initial watcher on Windows, with HTTP 200 and a matching configured region explicitly unavailable for standard delivery. A screenshot of the public ZIP selection panel established the visible ZIP Code input and Change Delivery Location control. The initial automatic selector fell back before opening the drawer on the user's Windows machine. Its updated public locator strategy prefers the known button, exact visible label, and a unique ZIP label within the purchase card, printing sanitized candidate-count/stage diagnostics for further live validation. Follow-up live DOM inspection confirmed that the old ZIP placeholder locator matched zero elements: the field has an HTML label, not a placeholder. The named dialog, labeled textbox and submit button each matched uniquely; the product's accessible delivery ZIP button is scoped to the main landmark to distinguish it from its header duplicate. These verified selectors replace the mistaken placeholder assumption, and field retention is checked before submitting. Automatic submission and multiple isolated contexts still require end-to-end live validation. No live positive restock has yet been observed. `probe-costco --acknowledge-site-terms` is the one-shot acceptance gate; `watch-costco --acknowledge-site-terms` is optional after a successful product/section match. No authorized inventory API, guaranteed delivery or checkout automation.

## PlayStation Direct

[Official new disc console](https://direct.playstation.com/en-us/buy-consoles/playstation5-console-1-tb) identifies the 1 TB model with disc drive, not refurbished/digital. On the research date, the public page snapshot exposed the product heading, disc description, and a restock message. That snapshot is not a live availability response for a particular ZIP, and web search does not establish the original HTML/JSON-LD structure.

[Direct store terms](https://direct.playstation.com/en-us/terms-of-service) expressly incorporate the linked [general PlayStation website terms](https://www.playstation.com/en-us/legal/website-terms-of-use/), whose section 10 prohibits automated monitoring and scraping. This resolves the earlier uncertainty about applicability. The project owner chose to proceed with an explicit, read-only public-listing diagnostic despite this restriction. That decision does not imply Sony authorization. No private endpoints, bypass or automatic retries. The project owner may explicitly start a foreground watcher; stop if blocked or throttled.

A potential sanctioned alternative is the [official PlayStation affiliate program](https://direct.playstation.com/en-us/playstation-affiliate-programme), which advertises product feeds via Partnerize for approved marketing partners. [Partnerize's publisher API](https://api-docs.partnerize.com/partner/) lists campaign feeds and their metadata, and [onboarding documentation](https://help.phgsupport.com/hc/en-us/articles/5274612958621-Onboarding-FAQ-s) describes stock availability as a possible product-feed field. Exact Sony feed contents, latency, and eligibility for this personal project remain unverified; do not misrepresent the project's purpose to obtain access. An unofficial API provider, Scavio, documents stock/purchasable fields but [explicitly disclaims retailer licenses](https://scavio.dev/blog/questions-developers-ask-about-store-price-and-stock-apis). It does not resolve the permission issue and charges per request.

### Experimental HTTPX diagnostic

Run `uv run --locked stock-monitor probe-playstation --acknowledge-site-terms` explicitly after reviewing the terms. The adapter reads only the pinned public listing using an identifying User-Agent, bounded response size and timeout, no redirects or retries. It looks for the exact product heading and disc description plus matching schema.org Product/Offer identity and consistent availability. Public restock text and cart button markup are diagnostic clues only. The initial diagnostic received HTTP 200 from the project owner's Windows PC, matching product identity, zero structured offers, restock wording in raw HTML and no cart markup. The browser instead displayed an unavailable label without a cart button. This confirms a negative listing example but does not validate the positive markup or prove shipping availability. The new scoped heuristic requires the matching title and disc description before the next section heading and distinguishes an unavailable indicator, possible restock, conflicting signals and unknown. Missing or conflicting structured evidence remains unknown in the normalized observation. Even positive structured evidence is `ONLINE_UNSPECIFIED` and cannot pass the existing purchase policy. The optional `watch-playstation` CLI uses separate, explicitly advisory page-change notifications, normal priority and at least 60 seconds between completed checks. No actual ZIP-specific shipping, automatic checkout or unattended deployment is enabled.


## Immediate redundancy and next decision

Keep native TrackaLacker alerts and retailer-provided notifications (where offered) as separate, manual purchase channels. [TrackaLacker's terms](https://www.trackalacker.com/terms-of-service) expressly prohibit automated alert forwarding even into one's own software, automated access, and using its data to build or benchmark a competing service. No relay, scraping, or integration without written permission. Earlier email-forwarding guidance is withdrawn.

An independent backup for manual use is [StockSonar](https://stocksonar.co.uk/about), which advertises coverage of the PS5 Slim Disc and all four US retailers, with free status viewing and paid alerts. Exact listing, first-party seller, local pickup, ZIP-specific delivery, and practical latency have not been established. Its [terms](https://stocksonar.co.uk/terms) prohibit automated access; do not build an adapter around the public pages. No paid service has been purchased or configured.

Best Buy key issuance remains blocked. Keep the documented probe dormant until access is legitimately granted. No suitable keyless, authorized inventory feed was confirmed. A one-shot keyless PlayStation Direct listing diagnostic is experimental and not authorization. A third-party data service would require documented permission for our use, exact SKU coverage, reliable and timely seller/condition/fulfillment evidence, and acceptable price before integration. Native alerts are not data feeds for this monitor. Phone delivery has been confirmed by the project owner, and offline transition logic can be exercised independently using synthetic data. The initial PlayStation Direct response and negative page state were validated by the project owner; a live positive restock remains unverified.
