# PS5 Stock Monitor

A read-only Python monitor for the pinned PS5 Slim disc listings. It sends Pushover restock alerts and leaves checkout to you. The signals are retailer-reported or advisory; they do **not** guarantee that an order can be placed.

## Supported sources

| Retailer | Transport | Positive evidence | Default cadence |
| --- | --- | --- | --- |
| [Costco](https://www.costco.com/p/-/Sony-Playstation-5-Slim-Disc-Console-and-DualSense-Controller-Bundle/1792105) | HTTPX | Valid JSON `isAvailable: true` | Random 20–25 seconds, one nonregional check |
| [PlayStation Direct](https://direct.playstation.com/en-us/buy-consoles/playstation5-console-1-tb) | HTTPX | Valid `stockLevelStatus` other than `outOfStock` | 60 seconds, nonregional |
| [Target](https://www.target.com/p/playstation-5-console-slim/-/A-90188801) | HTTPX | Valid nonempty available-locations array | 30 seconds, round-robin across configured ZIPs; 50-mile radius |
| [Best Buy](https://www.bestbuy.com/product/playstation-5-slim-console-1tb/JXHQ37TYLC/sku/6646419) | Playwright Firefox | At least one of three SKU-specific unavailable markers is absent after product, selected store, first-party seller and stable snapshots are validated | 60 seconds, concurrent regional cycle |

All delays occur **after** a check or cycle finishes. With two ZIPs, Target checks each approximately every 60 seconds plus processing time. Best Buy uses one signed-out Firefox browser with independent contexts for each ZIP. It selects the first returned store using the ordinary store locator UI, confirms the ZIP and store selection, then navigates to the pinned listing.

Use these sources only with established permission for the particular automated access and polling cadence. The defaults express the configured monitoring strategy, not a retailer-authorized rate. Do not use a source or interval that is not permitted. One denied, throttled, malformed or otherwise unrecognized check stops that source; there is no retry, endpoint fallback, challenge solving, or access-control bypass. Native retailer notifications remain useful independent alternatives.

## Setup

Python 3.12 or newer and [uv](https://docs.astral.sh/uv/) are required. From the repository root:

```bash
uv sync --locked --extra browser
uv run --locked --extra browser playwright install firefox
```

The browser extra is optional for HTTP-only monitoring. For that case use `uv sync --locked`. All four vendors must be configured and enabled to run the complete monitor.

1. Copy `.env.example` to `.env` if you do not already have one. Set your Pushover app token and user key. Supply private source identifiers only for sources you are permitted to use.
2. Copy `config/monitor.example.yaml` to `config/monitor.local.yaml`. Enter your two quoted ZIPs under **both** Target and Best Buy. Costco and PlayStation Direct require no regional settings. Adjust the permitted polling intervals locally.
3. Keep `permitted_access: false` until you have established permission for that particular source and cadence. Then set it to true locally, or use the explicit `--confirm-permitted-access` flag when running only authorized sources.
4. Validate without any network requests:

```bash
uv run --locked stock-monitor check-config
```

The example intentionally has empty ZIP lists; it is not ready to watch regional vendors until you fill them. The check prints only the region count, cadence and local permission setting. Environment variables take precedence over the private `.env`.

### Upgrading the experimental version

The old `locations`, `price_policy`, shipping/pickup flags, and ZIP-specific environment fields have been retired. Do not overwrite the existing private file blindly. For example, in Git Bash:

```bash
cp -n config/monitor.example.yaml config/monitor.production.local.yaml
```

Edit the new ignored file with your own ZIPs and permitted intervals. Existing Pushover and permitted source identifiers in `.env` still work; regional settings now come only from YAML. Copy the desired ZIPs from your previous private settings, not from a public example. The obsolete `BESTBUY_API_KEY`, `TARGET_INVENTORY_ZIPS`, and `BESTBUY_BROWSER_STORES` variables are no longer read. Best Buy now always uses the first returned store in the production workflow.

```bash
uv run --locked stock-monitor check-config --config config/monitor.production.local.yaml
uv run --locked --extra browser stock-monitor watch --config config/monitor.production.local.yaml
```

Once verified, back up your previous local file and rename the new file to `monitor.local.yaml` if you want the shorter default command. The app never edits your local YAML or environment. All `*.local.yaml` and `*.local.yml` files under `config/`, `.env`, logs and runtime data are ignored by Git.

## Run the monitor

All enabled vendors (with established source permissions configured locally):

```bash
uv run --locked --extra browser stock-monitor watch
```

One permitted vendor, or a selected subset:

```bash
uv run --locked stock-monitor watch --vendor costco
uv run --locked --extra browser stock-monitor watch --vendor target --vendor bestbuy
```

Set `enabled: false` for any retailer you do not intend to monitor. A selected disabled retailer is a configuration error for `watch`. An explicit one-shot probe can still inspect a disabled vendor if access is permitted. Use `--config PATH` and `--env-file PATH` for nondefault private settings.

Local cadence settings:
- Costco accepts a fixed interval of at least 30 seconds, or a two-integer range with minimum at least 20 seconds (sampled after each successful check). The default is `[20, 25]` only where permitted.
- PlayStation Direct and Best Buy require at least 60 seconds; Target at least 30 seconds.
- `--interval SECONDS` overrides a single selected vendor. Only a Costco watch accepts `--interval-range MIN MAX`. An override is not permission to ignore provider limits.
- Target's radius is fixed at 50 miles and the array is limited to at most 20 locations; an alert with 20 explicitly notes the result limit.

Press Ctrl+C to shut down. Source tasks own their respective HTTPX client or browser resources, and share one Pushover HTTPX client and notifier. No auto-restart is performed. A source failure stops that vendor (all of its regions, if regional) while other vendors continue. A shared notification failure cancels all monitors to avoid silently missing alerts or sending duplicates. The process returns 2 on configuration failure, 1 on failure when it finishes, and 130 on Ctrl+C.

## Diagnostics

Run a preferred adapter exactly once (Target checks each configured ZIP sequentially; Best Buy probes one concurrent cycle). These commands emit diagnostics, not restock notifications. They do not load Pushover credentials. The same source permissions are required.

```bash
uv run --locked stock-monitor probe --vendor costco
uv run --locked stock-monitor probe --vendor playstation
uv run --locked stock-monitor probe --vendor target
uv run --locked --extra browser stock-monitor probe --vendor bestbuy --hold-open
```

For a Best Buy page-wide diagnostic without regional selection, use `probe --vendor bestbuy --page-only` with the browser extra. This reports general page clues, not verified stock. `--hold-open` is for visual inspection only; remain signed out and do not solve access challenges.

The preferred old commands (`watch-costco-inventory`, `watch-playstation-inventory`, `watch-target-inventory`, `watch-bestbuy-browser` and matching probe commands) remain aliases for the unified runtime. The old `probe-bestbuy-browser` defaults to page-only as before; use `--regional` or the new regional probe. Superseded HTML and Costco browser commands have been removed.

## Notifications

Set `PUSHOVER_APP_TOKEN` and `PUSHOVER_USER_KEY` privately using the [Pushover API instructions](https://pushover.net/api). Test the phone independently of retailers:

```bash
uv run --locked stock-monitor notify-test
uv run --locked stock-monitor test-costco-inventory-notification
```

Both send explicitly labeled test messages, the latter using a synthetic Costco response. Neither sends a retailer request. Pushover acceptance is not confirmation of on-device receipt; inspect your phone. Set `notifications.high_priority: true` locally, or intentionally add `--high-priority` to a watch or test command to override quiet hours.

Restock alerts use **Vendor** or **Vendor | ZIP** as the title. The body starts with the canonical listing URL, then `Status updated to: ...` and details (Target available-location count; Best Buy selected store and missing markers). PlayStation preserves the exact validated status string, even if unfamiliar.

Each vendor/region has an in-memory episode latch. The first valid positive observation triggers one alert; further positives suppress duplicates until explicit negative evidence re-arms it. Unknown data, a failed request or an incomplete browser rendering never re-arms or triggers alerts. Best Buy validates the whole concurrent cycle before sending notifications. Restarting resets the latches; there is no durable delivery guarantee. Costco/Target/Best Buy signals are not verified checkout or delivery eligibility. An unfamiliar PlayStation status is a possible-restock advisory. No independent price ceiling or full seller/condition validation is performed by every source; verify the listing and price yourself. Best Buy retains its first-party seller check.

## Development and deployment

```bash
uv run --locked python -m unittest discover -s tests -v
uv run --locked stock-monitor --help
```

Tests use synthetic responses, HTTPX MockTransport and mocked browser controls, not live retailers or Pushover. CI checks Linux, Windows and macOS. See [architecture](docs/design.md) for state and resource ownership.

Start locally in a terminal. For migration to a VPS:
1. Clone the repository into a dedicated non-root account, install uv, and sync the locked dependencies.
2. Transfer only the private configuration and credentials using a secure channel. Restrict file permissions and keep logs private; regional alerts/logs can include the configured ZIP. Do not add these files to the public repository.
3. Run a labeled Pushover test and individual permitted diagnostics. The HTTP-only vendors can run without a graphical desktop.
4. Best Buy uses **headed Firefox** and needs a working graphical display. A headless VPS is not yet a validated production environment for this workflow. Install the Playwright browser and its platform dependencies and establish a suitable normal display before including Best Buy. Do not switch rendering modes or other access methods to defeat restrictions.
5. After testing, use your operating system's service manager or a persistent terminal. Do not configure automatic restarts that would immediately resume a stopped, throttled, or denied source. Review failures and authorization before restarting.

Live restock effectiveness, live simultaneous Best Buy regional execution, and VPS deployment remain to be validated. Tests establish behavior against recorded/synthetic evidence, not the correctness or continued availability of a retailer's service.
