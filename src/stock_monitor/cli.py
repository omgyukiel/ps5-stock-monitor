"""CLI entry points with explicit, safe side effects."""

import argparse
from pathlib import Path

from .config import ConfigError, load_config


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="stock-monitor", description="PS5 stock monitor (development foundation)"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    config = sub.add_parser("check-config", help="Validate private YAML without network access")
    config.add_argument("--config", type=Path, default=Path("config/monitor.local.yaml"))
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "check-config":
        try:
            config = load_config(args.config)
        except ConfigError as exc:
            print(f"Configuration error: {exc}")
            return 2
        print("Configuration valid.")
        print(f"Pickup radius: {config.locations.pickup_radius_miles} miles")
        print(f"Configured ZIP count: {len(config.locations.zip_codes)} (values hidden)")
        ceiling = config.price_policy.ceiling
        print(f"Standalone price ceiling: ${ceiling:.2f}" if ceiling is not None else "Standalone price ceiling unset; price-filtered alerts disabled.")
        print(f"Configured retailers: {len(config.retailers)} (not live integrations)")
        return 0
    return 2


def entrypoint():
    raise SystemExit(main())
