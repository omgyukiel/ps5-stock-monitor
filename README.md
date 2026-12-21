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

## Architecture (proposed)

Async Python monitor, HTTPX for permitted retailer requests, retailer-specific adapters, tri-state inventory observations, SQLite for durable state and alert delivery, and Pushover notifications. Start with a retailer feasibility spike and one end-to-end integration before expanding.

The [retailer feasibility research](docs/retailer-research.md) identifies Best Buy's documented API as the first candidate. Automated integrations for the remaining retailers are pending authorized access. The verified US MSRP baseline is $649.99 (effective April 2, 2026); the standalone price ceiling is $749.99. Pickup radius is 25 miles. Live API behavior and source-specific terms remain to be validated; no checkout automation.

## Local configuration

Copy `config/monitor.example.yaml` to `config/monitor.local.yaml` and customize it. This file is ignored by Git. Store Pushover credentials and the Best Buy developer API key in a local environment file, never in the repository. Do not commit runtime databases, logs, or raw retailer responses.

## Best Buy API feasibility probe

This is a one-shot diagnostic, not a stock monitor or Pushover integration.

1. Obtain and activate an API key via the [Best Buy developer portal](https://developers.bestbuy.com/) after reviewing the API terms.
2. Create an ignored `.env` file from `.env.example`, if it does not already exist. Set `BESTBUY_API_KEY` locally. Do not put the key in a command, chat, GitHub, or test fixture.
3. Ensure the ignored `config/monitor.local.yaml` contains your locations, a 25-mile radius, and the current verified MSRP (USD 649.99 as of the research date).
4. From the repository with [uv](https://docs.astral.sh/uv/) installed, run:

```sh
uv run --no-project --with-requirements scripts/requirements-probe.txt python scripts/probe_bestbuy.py
```

If using an existing Python 3.12+ virtual environment instead, install `scripts/requirements-probe.txt` with pip and run `python scripts/probe_bestbuy.py`.

The probe makes up to four sequential requests, one product and up to three pickup regions. It stops on error, does not retry or persist retailer API content, and omits ZIP codes, credentials, and store IDs from the diagnostic report. `online_available` is **not** proven shipping to a specific ZIP; first-party seller and location-specific shipping remain unverified. Store counts reflect API observations within the radius, not guaranteed pickup. Keep the report local and share only the minimal diagnostic status if troubleshooting.

Run offline tests:

```sh
uv run --no-project --with-requirements scripts/requirements-probe.txt python -m unittest discover -s tests -v
```

Target runtime: Windows, macOS, and Linux. No background monitoring, alerts, or automated checkout yet.
