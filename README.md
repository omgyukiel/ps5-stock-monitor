# PS5 Stock Monitor

A Python inventory monitor for new PS5 Slim disc consoles and approved bundles, designed to alert via Pushover and leave purchasing to the user.

## Scope

| Retailer | Shipping | Pickup | Listing |
|---|---|---|---|
| Costco | Yes | No | [1792105](https://www.costco.com/p/-/Sony-Playstation-5-Slim-Disc-Console-and-DualSense-Controller-Bundle/1792105) |
| PlayStation Direct | Yes | No | [PS5 Console 1 TB](https://direct.playstation.com/en-us/buy-consoles/playstation5-console-1-tb) |
| Best Buy | Yes | Yes | [6646419](https://www.bestbuy.com/product/playstation-5-slim-console-1tb/JXHQ37TYLC/sku/6646419) |
| Target | Yes | Yes | [90188801](https://www.target.com/p/playstation-5-console-slim/-/A-90188801) |

Shipping is preferred. Best Buy and Target alerts must identify first-party sellers and new disc consoles; the price ceiling is verified console MSRP plus $100 USD (before tax). Costco and PlayStation Direct use the specified official listings. Any missing or ambiguous seller, condition, or required price evidence must not produce a purchase alert.

## Architecture

Async Python monitor, HTTPX for permitted retailer requests, retailer-specific adapters, tri-state inventory observations, planned SQLite persistence for durable state and alert delivery (where permitted), and Pushover notifications. Start with a retailer feasibility spike and one end-to-end integration before expanding.

The [retailer feasibility research](docs/retailer-research.md) identifies Best Buy's documented API as a candidate, but key registration is currently blocked and Query Builder requires a key. No background inventory polling is enabled; the experimental PlayStation Direct adapter supports a one-shot public listing diagnostic. Use existing native restock alerts independently while validating usable data sources. The verified US MSRP baseline is $649.99 (effective April 2, 2026); the standalone price ceiling is $749.99. Pickup radius is 25 miles. Live API behavior and source-specific terms remain to be validated; no checkout automation.

## Local configuration

Copy `config/monitor.example.yaml` to `config/monitor.local.yaml` and customize it. This file is ignored by Git. Store Pushover credentials and the Best Buy developer API key in a local environment file, never in the repository. Do not commit runtime databases, logs, or raw retailer responses.

## Install and validate configuration

Python 3.12+ and [uv](https://docs.astral.sh/uv/) are recommended. From the project directory:

```sh
uv sync --locked
uv run --locked stock-monitor check-config
uv run --locked python -m unittest discover -s tests -v
```

The configuration command validates the local YAML without contacting any service or revealing the ZIP codes. The test suite is offline and uses synthetic inputs. The application package and its locked dependencies are separate from the standalone feasibility probe. See [system design](docs/design.md) for the eligibility contract.

## Pushover phone test (no retailer API key needed)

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

One HTTPX GET to the pinned public product URL. No API key, ZIP, sign-in, private endpoint, browser impersonation, redirects, or automatic retries. Stop on blocks, throttling, waiting rooms, or unexpected responses. No raw HTML is retained. The output distinguishes matched product identity, matching structured offers, and text/button clues. HTML clues alone are not enough to declare available or unavailable stock: JavaScript and CSS may change what a real shopper sees. A matching unambiguous structured offer yields at most a listing-level online signal, not proof of delivery. The current purchase policy rejects that signal as unverified fulfillment. There is no Pushover alert or scheduled polling attached.

The parser has passed offline tests using invented HTML; actual retailer HTTP responses/markup have not been validated from the user's PC. Report the diagnostic status only. Do not share credentials, ZIP codes, or entire HTML responses.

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

Target runtime: Windows, macOS, and Linux. No background monitoring, purchase-ready inventory alerts, or automated checkout yet.
