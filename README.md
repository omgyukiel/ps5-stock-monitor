# PS5 Stock Monitor

Monitor new PS5 Slim disc listings from four retailers concurrently and receive restock alerts on your phone through [Pushover](https://pushover.net/). Checkout is manual.

## Quick start

Install Python 3.12+ and [uv](https://docs.astral.sh/uv/getting-started/installation/), then run these commands from Git Bash (Windows), macOS or Linux:

```bash
git clone https://github.com/omgyukiel/ps5-stock-monitor.git
cd ps5-stock-monitor
uv sync --locked --extra browser
uv run --locked --extra browser playwright install firefox
```

### 1. Configure privately

Create your local files (skip this step if they already exist):

```bash
cp .env.example .env
cp config/monitor.example.yaml config/monitor.local.yaml
```

Fill in `.env`:

| Variable | Purpose |
| --- | --- |
| `PUSHOVER_APP_TOKEN` | Your Pushover application's API token |
| `PUSHOVER_USER_KEY` | Your Pushover user key |
| `COSTCO_INVENTORY_CLIENT_ID` | Costco inventory source identifier |
| `TARGET_INVENTORY_KEY` | Target inventory source key |
| `TARGET_INVENTORY_VISITOR_ID` | Target inventory source identifier |

Use your own permitted source identifiers. PlayStation Direct and Best Buy require no additional environment variables.

Edit `config/monitor.local.yaml` to enter your quoted ZIP codes under both Target and Best Buy, enable/disable retailers, adjust `poll_interval_seconds`, and optionally set `notifications.high_priority: true` to override quiet hours. The default config and environment files are loaded automatically. Both are Git-ignored; never commit credentials or private ZIPs.

### 2. Validate and test notifications

```bash
uv run --locked stock-monitor check-config
uv run --locked stock-monitor notify-test
```

The first command validates YAML offline; the second sends a labeled Pushover test. Check your phone.

### 3. Start monitoring

```bash
uv run --locked --extra browser stock-monitor watch --dashboard
```

All enabled retailers run independently. The dashboard opens at `http://127.0.0.1:8765/` and shows live signals, regional checks, source failures and accepted alerts from the same monitor. It is read-only, local-only, and needs no additional dependencies. Omit `--dashboard` for terminal-only monitoring. Press Ctrl+C to stop both the monitor and dashboard. To monitor only Costco, for example:

```bash
uv run --locked stock-monitor watch --vendor costco
```

Repeat `--vendor` to select multiple retailers. The browser extra and Firefox installation are only needed for Best Buy.

## Retailers

| Retailer | Method | Positive signal | Default interval |
| --- | --- | --- | --- |
| [Costco](https://www.costco.com/p/-/Sony-Playstation-5-Slim-Disc-Console-and-DualSense-Controller-Bundle/1792105) | HTTPX | `isAvailable: true` | Random 20–25s |
| [PlayStation Direct](https://direct.playstation.com/en-us/buy-consoles/playstation5-console-1-tb) | HTTPX | Valid `stockLevelStatus` other than `outOfStock` | 60s |
| [Target](https://www.target.com/p/playstation-5-console-slim/-/A-90188801) | HTTPX | Nonempty available-locations array | 30s, round-robin |
| [Best Buy](https://www.bestbuy.com/product/playstation-5-slim-console-1tb/JXHQ37TYLC/sku/6646419) | Playwright Firefox | At least one SKU-specific unavailable marker absent on a validated listing | 60s, concurrent ZIPs |

Costco and PlayStation Direct are nonregional. Target searches within 50 miles of each ZIP; with two ZIPs, each is checked about every 60s plus request time. Best Buy opens an isolated, signed-out browser context per ZIP, selects the first refreshed store result, confirms the store and checks the listing. Intervals are measured after each check or cycle finishes.

## Diagnostics

Probe a vendor once without sending stock alerts:

```bash
uv run --locked stock-monitor probe --vendor costco
uv run --locked stock-monitor probe --vendor playstation
uv run --locked stock-monitor probe --vendor target
uv run --locked --extra browser stock-monitor probe --vendor bestbuy --headed --hold-open
```

`--headed --hold-open` keeps Firefox open for visual inspection. Remain signed out. If a source fails, inspect its diagnostic before restarting; access restrictions and throttling stop that vendor without automatic retries. A Best Buy failure stops all its regions; other vendors continue. A Pushover delivery failure stops the entire monitor.

### Headless Best Buy (optional)

Test headless Firefox with a notification-free regional probe:

```bash
uv run --locked --extra browser stock-monitor probe --vendor bestbuy --headless
```

After verifying store selection and stock signals, set `headless: true` under `retailers.bestbuy` in your private YAML, or use `watch --headless`. Headed mode remains the default; `--headed` overrides the setting for debugging. Headless mode is not yet live-validated. Stop on access restrictions or throttling; do not switch modes to work around them.

## Alerts

Each vendor/region sends one alert when it first observes a positive signal; explicit out-of-stock evidence re-arms it. Unknown or failed checks cannot trigger or re-arm alerts. Restarting resets this in-memory state.

Alerts include the listing URL, reported status and relevant regional details (Target location count or Best Buy store). Unfamiliar valid PlayStation statuses are preserved as advisories. Signals do not guarantee purchase or delivery eligibility; verify seller, condition and price before ordering.

## Development and deployment

```bash
uv run --locked python -m unittest discover -s tests -v
uv run --locked stock-monitor --help
```

Tests are offline. See [architecture](docs/design.md) for the runtime and failure contracts.

For a VPS, clone the repository, install dependencies, securely transfer the two private config files and validate notifications and probes before starting. HTTP-only monitoring does not require a display; Best Buy requires Firefox; headed mode needs a working graphical display, while optional headless mode does not. Live headless monitoring and VPS deployment are not yet validated. Use a persistent terminal or service manager without automatic restarts after source denial or throttling. Respect retailer access restrictions and request limits.
