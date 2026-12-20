# PS5 Stock Monitor

A Python inventory monitor for new PS5 Slim disc consoles and approved bundles, designed to alert via Pushover and leave purchasing to the user.

## Scope

| Retailer | Shipping | Pickup | Listing |
|---|---|---|---|
| Costco | Yes | No | [1792105](https://www.costco.com/p/-/Sony-Playstation-5-Slim-Disc-Console-and-DualSense-Controller-Bundle/1792105) |
| PlayStation Direct | Yes | No | [PS5 Console 1 TB](https://direct.playstation.com/en-us/buy-consoles/playstation5-console-1-tb) |
| Best Buy | Yes | Yes | [JXHQ37TYLC](https://www.bestbuy.com/product/playstation-5-slim-console-1tb/JXHQ37TYLC) |
| Target | Yes | Yes | [90188801](https://www.target.com/p/playstation-5-console-slim/-/A-90188801) |

Shipping is preferred. Best Buy and Target alerts must identify first-party sellers and new disc consoles; the price ceiling is verified console MSRP plus $100 USD (before tax). Costco and PlayStation Direct use the specified official listings. Any missing or ambiguous seller, condition, or required price evidence must not produce a purchase alert.

## Architecture (proposed)

Async Python monitor, HTTPX for permitted retailer requests, retailer-specific adapters, tri-state inventory observations, SQLite for durable state and alert delivery, and Pushover notifications. Start with a retailer feasibility spike and one end-to-end integration before expanding.

Retailer endpoints, polling limits, exact MSRP, pickup radius, and location-aware inventory behavior have not yet been verified. Respect access restrictions and rate limits; no checkout automation.

## Local configuration

Copy `config/monitor.example.yaml` to `config/monitor.local.yaml` and customize it. This file is ignored by Git. Store Pushover keys in a local environment file, never in the repository. Do not commit runtime databases, logs, or raw retailer responses.

Target runtime: Windows, macOS, and Linux. This repository is currently a design-stage scaffold, not a functioning monitor.
