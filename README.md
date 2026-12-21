# PS5 Stock Monitor

A Python inventory monitor for new PS5 Slim disc consoles and approved bundles, designed to alert via Pushover and leave purchasing to the user.

## Scope

| Retailer | Shipping | Pickup | Listing |
|---|---|---|---|
| Costco | Yes | No | [1792105](https://www.costco.com/p/-/Sony-Playstation-5-Slim-Disc-Console-and-DualSense-Controller-Bundle/1792105) |
| PlayStation Direct | Yes | No | [PS5 Console 1 TB](https://direct.playstation.com/en-us/buy-consoles/playstation5-console-1-tb) |
| Best Buy | Yes | Yes | [6646419](https://www.bestbuy.com/product/playstation-5-slim-console-1tb/JXHQ37TYLC/sku/6646419) |
| Target | No | Yes | [90188801](https://www.target.com/p/playstation-5-console-slim/-/A-90188801) |

Shipping is preferred. Best Buy and Target alerts must identify first-party sellers and new disc consoles; the price ceiling is verified console MSRP plus $100 USD (before tax). Costco and PlayStation Direct use the specified official listings. Any missing or ambiguous seller, condition, or required price evidence must not produce a purchase alert.

## Architecture

Async Python monitor, HTTPX for permitted retailer requests, retailer-specific adapters, tri-state inventory observations, planned SQLite persistence for durable state and alert delivery (where permitted), and Pushover notifications. Start with a retailer feasibility spike and one end-to-end integration before expanding.

The [retailer feasibility research](docs/retailer-research.md) identifies Best Buy's documented API as a candidate, but key registration is currently blocked and Query Builder requires a key. No unattended background service is enabled; the experimental PlayStation Direct and Costco adapters support one-shot public listing diagnostics and opt-in foreground listing watchers. Use existing native restock alerts independently while validating usable data sources. The verified US MSRP baseline is $649.99 (effective April 2, 2026); the standalone price ceiling is $749.99. Pickup radius is 25 miles. Live API behavior and source-specific terms remain to be validated; no checkout automation.

## Local configuration

Copy `config/monitor.example.yaml` to `config/monitor.local.yaml` and customize it. This file is ignored by Git. Store Pushover credentials and the Best Buy developer API key in a local environment file, never in the repository. Do not commit runtime databases, logs, or raw retailer responses.

## Install and validate configuration

Python 3.12+ and [uv](https://docs.astral.sh/uv/) are recommended. From the project directory:

```sh
uv sync --locked
uv run --locked stock-monitor check-config
uv run --locked python -m unittest discover -s tests -v
```

The configuration command validates the local YAML without contacting any service or revealing the ZIP codes. Each retailer supports an optional integer `poll_interval_seconds` in its existing retailer settings. For example, change only the Costco entry in your ignored `config/monitor.local.yaml` to:

```yaml
retailers:
  costco: {shipping: true, pickup: false, poll_interval_seconds: 30}
  # Keep all other existing retailer entries.
```

Existing configs with no interval field retain the 60-second default. The minimum is 30 seconds for Costco and Target, and 60 seconds for PlayStation Direct and Best Buy. An explicit `--interval` overrides the YAML for that run and respects the same minimum. Best Buy's live watcher is not implemented yet. Costco and Target intervals apply across all regions combined, not independently per ZIP. The test suite is offline and uses synthetic inputs. The application package and its locked dependencies are separate from the standalone feasibility probe. See [system design](docs/design.md) for the eligibility contract.

## Pushover phone test (no retailer API key needed)

Restock alert titles use the retailer name alone, or `Retailer | ZIP` for a regional watcher. The message
starts with the pinned product listing URL, followed by the observed status and any retailer-specific details
(Target location count, Best Buy selected store and missing markers). The existing supplementary listing link
is also retained. Test alerts are explicitly labeled `TEST`. The configured search ZIP is included in regional
Pushover alerts, not in committed configuration files.

1. Sign in to [Pushover](https://pushover.net/). Copy your account's user key and register a dedicated application to obtain its API token (see [API guide](https://pushover.net/api)).
2. Create `.env` from `.env.example` if it does not already exist; set `PUSHOVER_APP_TOKEN` and `PUSHOVER_USER_KEY` privately. No Best Buy key is needed for this command.
3. Send one clearly labeled test message:

```sh
uv run --locked stock-monitor notify-test
```

Normal priority is used by default. Only add `--high-priority` if you deliberately want to check high-priority notification behavior. A successful API response means the message was accepted for delivery; confirm it appeared on your phone. No stock alert is implied, and failures are not retried automatically.

Keep native TrackaLacker and retailer alerts enabled independently while retailer access is blocked. [TrackaLacker's terms](https://www.trackalacker.com/terms-of-service) prohibit automated relay of its alerts, including to personal software; do not forward them to Pushover, ingest its data, or use it to benchmark this monitor. See [retailer research](docs/retailer-research.md) for the current access decision.

## Offline stock-transition simulation

```sh
uv run --locked stock-monitor simulate
```

The simulation uses invented observations, not the user's private configuration or live retailer data. It demonstrates two potential alert events, suppresses duplicate observations, rejects marketplace/over-ceiling offers, and preserves the last eligible episode through unknown stock signals. Confirmed unavailability or a verified price above the ceiling re-arms the detector. Old, future-dated and out-of-order evidence cannot create alerts. The default freshness window in the prototype is two minutes.

The transition gate creates **candidates**, not sent notifications. It is in-memory and does not survive restarts. The simulation makes no network requests or phone notifications. An authorized retailer integration, source validation and durable delivery semantics are still required before running a real monitor.

## PlayStation Direct public listing diagnostic (experimental)

The site publishes a product page without a developer key. The store's [terms](https://direct.playstation.com/en-us/terms-of-service) incorporate the [general website terms](https://www.playstation.com/en-us/legal/website-terms-of-use/), which restrict automated monitoring. The project owner has accepted the risk of proceeding with a narrowly scoped diagnostic; that does not grant retailer permission. Prefer a permitted feed if available.

```sh
uv run --locked stock-monitor probe-playstation --acknowledge-site-terms
```

One HTTPX GET to the pinned public product URL per diagnostic invocation. No API key, ZIP, sign-in, private endpoint, browser impersonation, redirects, or automatic retries. Stop on blocks, throttling, waiting rooms, or unexpected responses. No raw HTML is retained. The output distinguishes matched product identity, matching structured offers, and text/button clues. HTML clues alone are not enough to declare available or unavailable stock: JavaScript and CSS may change what a real shopper sees. A matching unambiguous structured offer yields at most a listing-level online signal, not proof of delivery. The current purchase policy rejects that signal as unverified fulfillment. The diagnostic itself sends no Pushover alert.

The project owner confirmed a live HTTP 200 with matching product identity, no matching structured offers, restock wording in raw HTML, and no cart button; the browser rendered an unavailable state. The newer product-section heuristic and positive in-stock markup still require live validation. Report the diagnostic status only. Do not share credentials, ZIP codes, or entire HTML responses.

## Experimental PlayStation Direct foreground watcher

After running the diagnostic, if it reports a matched product section and `unavailable_indicator` (or a matching structured offer), the opt-in watcher can observe changes:

```sh
uv run --locked stock-monitor watch-playstation --acknowledge-site-terms
```

Uses the existing private Pushover credentials and the PlayStation interval from local YAML if present. If no local YAML exists, standalone usage defaults to 60 seconds. The minimum/default interval is 60 seconds between completed checks. Use `--interval 120` for fewer requests. Ctrl+C stops the process. It stops on HTTP errors, blocks, throttling, missing product scope or notification delivery failure; no automatic retries or alternative endpoint. The raw HTML heuristic scopes its clues between the pinned product heading and the next section heading, requiring the disc description within that scope. A matching structured offer or enabled scoped Add to Cart control with no conflicting evidence may generate a **possible-restock** notification. Unavailable indicators re-arm it; unknown/conflicting evidence does not. A footer or recommendation cart button cannot by itself trigger a notification.

This is deliberately a separate advisory signal rather than verified inventory or shipping: static HTML may contain hidden CSS states, new site markup may be missed, and the first positive has not been validated live. Normal notification priority is default; `--high-priority` opts into a quiet-hours override. If the watcher restarts while the same offer is present it may send again, because episode state is in-memory. No automatic purchasing or delivery claim. Review the site's restrictions before running; the acknowledgment does not grant permission.

## PlayStation Direct JSON inventory (experimental)

The JSON adapter is independent of `probe-playstation` and `watch-playstation`, which retain their HTML behavior.
The owner provided a specimen from the anonymous product-list endpoint with exact code `1000049888` (disc console,
1 TB). The parser requires one matching product with `validProductCode: true` and a well-formed stock status token
at `products[].stock.stockLevelStatus`; unrelated products and pagination counters do not determine stock.

Only after permission for this exact source and cadence is established, use a one-shot test:

```powershell
curl.exe -i "https://api.direct.playstation.com/commercewebservices/ps-direct-us/users/anonymous/products/productList?fields=BASIC&productCodes=1000049888"
uv run --locked stock-monitor probe-playstation-inventory --confirm-permitted-access
```

The probe is independent of Pushover. To watch continuously if permitted:

```powershell
uv run --locked stock-monitor watch-playstation-inventory --confirm-permitted-access
```

It retains the PlayStation polling configuration and minimum 60 seconds between completed checks. Exactly
`outOfStock` re-arms the notification; `inStock` reports stock. A different syntactically valid status token sends
one unfamiliar-status advisory rather than claiming stock. Positive and unfamiliar signals share one episode until
the next validated `outOfStock`. Malformed responses, wrong/duplicate product codes, HTTP failures, redirects,
access restrictions and throttling stop without alerting or retries; they never re-arm. No delivery eligibility or
checkout availability is guaranteed. The HTML watcher remains available as a separate manual fallback, not an
automatic retry after restrictions. This adapter has offline tests but no live validation by the implementation.

## Target pickup-search inventory (experimental)

The Target adapter queries only TCIN `90188801` using the permitted RedSky `fiats_v1` inventory source. It sends
one search ZIP at a time, radius 50 miles, limit 20, `include_only_available_stores=true`, and requested quantity 1.
Configure `TARGET_INVENTORY_KEY`, `TARGET_INVENTORY_VISITOR_ID`, and comma-separated `TARGET_INVENTORY_ZIPS`
in the ignored `.env`; they are not committed. The source and cadence must be explicitly permitted before use.

```powershell
uv run --locked stock-monitor probe-target-inventory --confirm-permitted-access --interval 30
uv run --locked stock-monitor watch-target-inventory --confirm-permitted-access --interval 30
```

The probe checks each configured search ZIP once, with no Pushover notification. The watcher alternates searches,
waiting 30 seconds after each check (about 60 seconds per ZIP with two ZIPs). Each region has independent episode
state; the first nonempty validated `locations` array alerts, and a validated empty array re-arms that region.
The notification includes the search ZIP and count of returned stores, not the number of console units. Counts are
capped by the requested limit of 20. This experimental rule deliberately does not require the per-store
`order_pickup.availability_status` field to be `IN_STOCK`; a positive result is a reported location signal, not
verified pickup eligibility, price or checkout availability. Malformed or duplicate locations, product identity
mismatches, redirects, HTTP failures, access restrictions and throttling stop without retries. No shipping monitoring.

## Costco JSON inventory adapter (experimental)

This is the intended primary Costco adapter for future deployment **if permitted live validation succeeds**. It
is independent of the unfinished HTML and browser implementations, which remain available for diagnostics.
The JSON source is `GET https://www.costco.com/AjaxSCInventoryUpdate`, with the pinned bundle item number
`1792105`, warehouse number `847`, and a locally supplied `clientId`. No ZIP is sent, selected, or polled.

**Permission gate:** Costco's terms restrict automated access. Neither discovery of a JSON endpoint nor a successful
manual browser request establishes permission. Only use these commands after confirming that Costco permits the
specific automated source and request cadence. The `--confirm-permitted-access` flag is an explicit confirmation,
not a grant of permission. No live HTTPX requests to this endpoint have been made during implementation.

Set `COSTCO_INVENTORY_CLIENT_ID=YOUR_PERMITTED_CLIENT_ID` in the ignored local `.env` file (do not commit it or
paste a session-specific ID into shared logs). The environment variable can also override the file value. Both
commands accept `--env-file PATH` to use an alternative local file.

```powershell
uv run --locked stock-monitor probe-costco-inventory --confirm-permitted-access
```

The probe makes one GET, prints a sanitized status, validation reason and `in_stock`, `out_of_stock` or `unknown`,
and exits. It requires neither YAML nor Pushover credentials. After a permitted successful probe:

```powershell
uv run --locked stock-monitor watch-costco-inventory --confirm-permitted-access
```

The watcher uses the existing Pushover `.env` credentials and one reusable HTTPX client for the retailer. It uses
the Costco interval in `config/monitor.local.yaml` if present (or `--config PATH`), otherwise 60 seconds. An
explicit `--interval 30` overrides that setting, subject to the existing 30-second minimum and any stricter source
permission. For the explicitly permitted inventory-only 20–25-second cadence, run instead:

```powershell
uv run --locked stock-monitor watch-costco-inventory --confirm-permitted-access --interval-range 20 25
```

This overrides the YAML interval for this run, drawing a fresh integer delay between 20 and 25 seconds after each
completed check. It does not alter any other adapter's cadence. Only use this range if authorized for this source.
To exercise the notification pipeline without a live retailer request, run:

```powershell
uv run --locked stock-monitor test-costco-inventory-notification
```

This feeds a synthetic in-stock response through the real inventory adapter and watcher, then makes one real Pushover
send labeled TEST. It does not read the Costco client ID or contact Costco.

A new ZIP configuration is not required; when an existing YAML is used it is validated normally but its
ZIPs are not used by this adapter. Do not run other Costco watchers concurrently with this experiment.

Validation requires HTTP 200, a bounded strictly parsed JSON response with a JSON media type or the observed
Costco `text/html;charset=UTF-8` label, the expected item and response task. Real HTML error pages fail JSON parsing.
Validation also requires
an empty `errorParam` object, the observed string flags `backorderType: "0"` and `inventoryFlag: "0"`, and a
strict JSON boolean `isAvailable`. The flags are checked against the observed response shape because their semantics
are unverified; they are not interpreted as stock levels. On validated responses the sole availability signal is
`isAvailable`: true is `IN_STOCK`, false is `OUT_OF_STOCK`. Other responses are `UNKNOWN`. No raw response or
client ID is printed. Redirects, HTTP errors (including access blocks and 429), malformed or unexpected JSON,
request failures and unconfirmed Pushover delivery stop the watcher without retries or alternate endpoints.

The first validated positive response sends a stock alert directly, even without verified shipping location. Further
positive responses are deduplicated until a validated false response re-arms the in-memory state. Unknown evidence
cannot alert or re-arm it. Restarting the process forgets episode state; a still-positive first response can therefore
alert again. A notification reports the endpoint signal, **not** a verified delivery or checkout opportunity. It links
to the pinned official listing for manual verification and ordering. The existing location-verified purchase policy is
unchanged for other integrations.

The project owner observed unchanged request parameters and results across sampled California and New York ZIPs.
The hypothesis that `warehouseNo=847` identifies an online inventory pool is unverified. The sample evidence does
not demonstrate national inventory, ZIP-specific availability, guarantee of delivery, or availability of the bundle to
any particular account. The client ID's scope, lifetime, endpoint schema and the relationship between the reported
boolean and actual orderability must be verified before making this the deployment default. Tests use synthetic JSON
and HTTPX MockTransport, not live traffic.

## Best Buy Firefox feasibility diagnostic (optional)

Standalone HTTP requests to the observed GraphQL product and fulfillment endpoints timed out in the owner's
terminal; an HTTPX public-page fetch also failed. These observations do not establish the cause. The optional
Firefox diagnostic uses one normal, visible, signed-out navigation to the pinned public PS5 listing (SKU 6646419).
Only use it if automated browser access to that listing is explicitly permitted. No alternate identities, saved
profiles, challenge solving, retry, checkout, or alternate endpoint requests are implemented.

```powershell
uv sync --locked --extra browser
uv run --locked --extra browser playwright install firefox
uv run --locked --extra browser stock-monitor probe-bestbuy-browser --confirm-permitted-access
```

Add `--hold-open` to keep a successfully parsed Firefox window open for manual inspection of the normal public
location controls. Press Enter in the terminal to close it. The browser remains signed out, and no further
automated navigation or polling occurs during inspection.

The original probe prints sanitized page-wide seller, price, cart, shipping, pickup and location markers without
inferring stock or sending notifications. The regional option uses a separate signed-out browser context per
configured search ZIP. Set the ignored local `.env` variable `BESTBUY_BROWSER_STORES` to comma-separated
ZIPs to select the literal first returned store (including specialty stores), or `ZIP:Exact Store Name`
pairs to pin specific stores instead.

```powershell
uv run --locked --extra browser stock-monitor probe-bestbuy-browser --regional --confirm-permitted-access
uv run --locked --extra browser stock-monitor watch-bestbuy-browser --confirm-permitted-access
```

The regional probe does not require Pushover. The watcher uses existing Pushover credentials and the configured
Best Buy polling interval (minimum 60 seconds after each completed concurrent polling cycle). All configured
regions are checked in parallel, including initial store selection; this increases aggregate traffic relative to
serial polling. Only enable the watcher if this cadence is permitted. Each context
visits the public store locator, submits the ZIP, selects the configured store, and then navigates to SKU 6646419.
ZIP entry uses ordinary keyboard events and verifies the entered value before submission. A visible invalid-ZIP
message stops the check. Each region opens its browser page when the first concurrent cycle begins. On subsequent
checks it retains that context and verifies the selected store. The browser stays visible.
If a regional check fails, the probe reports the failed stage, HTTP status, and any observed access/throttling
statuses. Add `--hold-open` to inspect the last rendered page even on failure; no further automated navigation
occurs, and the window closes when Enter is pressed. Do not sign in or solve access challenges.

The experimental restock heuristic is the **absence of any one** of these three SKU-specific DOM markers:
the Unavailable button, Pickup not available for this item, Shipping not available for this item. All three present
means unavailable. A potential-restock advisory is sent once per store episode; all three markers must return
to re-arm it. The first-party seller, correct product and selected store must be present,
and two observations must agree. The high-demand section may disappear on restock, so it is not required.
A navigation failure, access restriction, unrecognized product or unstable
observation stops the watcher without notification or retry. Missing signals are not positive availability proof;
the shipping ZIP is not independently confirmed, and the in-stock layout has not yet been observed. The
previously attempted API path and all other adapters remain available.

## Best Buy API feasibility probe (optional)

This is a one-shot diagnostic, not a stock monitor or Pushover integration. Skip this section unless you have a legitimately issued Best Buy developer key.

1. Obtain and activate an API key via the [Best Buy developer portal](https://developers.bestbuy.com/) after reviewing the API terms.
2. Create an ignored `.env` file from `.env.example`, if it does not already exist. Set `BESTBUY_API_KEY` locally. Do not put the key in a command, chat, GitHub, or test fixture.
3. Ensure the ignored `config/monitor.local.yaml` contains your locations, a 25-mile radius, and the current verified MSRP (USD 649.99 as of the research date).
4. From the repository with [uv](https://docs.astral.sh/uv/) installed, run:

```sh
uv run --no-project --with-requirements scripts/requirements-probe.txt python scripts/probe_bestbuy.py
```

If using an existing Python 3.12+ virtual environment instead, install `scripts/requirements-probe.txt` with pip and run `python scripts/probe_bestbuy.py`.

The probe makes up to four sequential requests, one product and up to three pickup regions. It stops on error, does not retry or persist retailer API content, and omits ZIP codes, credentials, and store IDs from the diagnostic report. `online_available` is **not** proven shipping to a specific ZIP; first-party seller and location-specific shipping remain unverified. Store counts reflect API observations within the radius, not guaranteed pickup. Keep the report local and share only the minimal diagnostic status if troubleshooting.

Target runtime: Windows, macOS, and Linux. No unattended background service, verified shipping/pickup alerts, or automated checkout yet.
