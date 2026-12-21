"""Validate private runtime configuration without displaying its contents."""

import os
import re
from decimal import Decimal
from pathlib import Path
from typing import Literal

import yaml
from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictBool, StrictInt, ValidationError, field_validator, model_validator

from .models import Vendor
from .polling import DEFAULT_INTERVAL_SECONDS, validate_interval


class ConfigError(ValueError):
    """A safe, user-facing configuration error (never includes secret values)."""


class SettingsModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class LocationConfig(SettingsModel):
    zip_codes: tuple[str, ...] = Field(repr=False, min_length=1, max_length=3)
    pickup_radius_miles: Decimal = Field(gt=0, le=250, allow_inf_nan=False)

    @field_validator("zip_codes", mode="before")
    @classmethod
    def validate_zips(cls, value):
        if not isinstance(value, (list, tuple)) or not 1 <= len(value) <= 3:
            raise ValueError("Expected one to three ZIP codes")
        if any(not isinstance(code, str) or re.fullmatch(r"[0-9]{5}", code) is None for code in value):
            raise ValueError("ZIP codes must be quoted five-digit strings")
        return tuple(dict.fromkeys(value))

    @field_validator("pickup_radius_miles", mode="before")
    @classmethod
    def reject_boolean_radius(cls, value):
        if isinstance(value, bool):
            raise ValueError("Radius must be numeric")
        return value


class PricePolicy(SettingsModel):
    currency: Literal["USD"] = "USD"
    standalone_msrp: Decimal | None = Field(gt=0, decimal_places=2, allow_inf_nan=False)
    max_markup: Decimal = Field(ge=0, decimal_places=2, allow_inf_nan=False)

    @field_validator("standalone_msrp", "max_markup", mode="before")
    @classmethod
    def reject_boolean_price(cls, value):
        if isinstance(value, bool):
            raise ValueError("Price must be numeric")
        return value

    @property
    def ceiling(self) -> Decimal | None:
        if self.standalone_msrp is None:
            return None
        return self.standalone_msrp + self.max_markup


class RetailerSettings(SettingsModel):
    shipping: StrictBool
    pickup: StrictBool
    first_party_only: StrictBool = True
    poll_interval_seconds: StrictInt = DEFAULT_INTERVAL_SECONDS

    @field_validator("first_party_only")
    @classmethod
    def require_first_party(cls, value):
        if not value:
            raise ValueError("Only first-party offers are supported")
        return value


class MonitorConfig(SettingsModel):
    locations: LocationConfig = Field(repr=False)
    price_policy: PricePolicy
    retailers: dict[Vendor, RetailerSettings]

    @model_validator(mode="after")
    def check_retailers(self):
        if set(self.retailers) != set(Vendor):
            raise ValueError("Configuration must define the four supported retailers")
        for vendor, settings in self.retailers.items():
            validate_interval(vendor, settings.poll_interval_seconds)
        for vendor in (Vendor.COSTCO, Vendor.PLAYSTATION):
            if self.retailers[vendor].pickup:
                raise ValueError("Pickup is not supported for this retailer")
        return self

    def poll_interval(self, vendor: Vendor, override: int | None = None) -> int:
        seconds = self.retailers[vendor].poll_interval_seconds if override is None else override
        return validate_interval(vendor, seconds)


class PushoverCredentials(SettingsModel):
    app_token: SecretStr
    user_key: SecretStr

    @field_validator("app_token", "user_key")
    @classmethod
    def require_secret(cls, value):
        if not value.get_secret_value().strip():
            raise ValueError("Empty credentials")
        return SecretStr(value.get_secret_value().strip())


def load_config(path: Path) -> MonitorConfig:
    try:
        with path.open(encoding="utf-8") as file:
            return MonitorConfig.model_validate(yaml.safe_load(file))
    except (OSError, UnicodeError, yaml.YAMLError, ValidationError):
        # YAML and Pydantic exceptions can embed private inputs. Never print them.
        raise ConfigError(
            "Invalid or missing local configuration. Check quoted ZIP codes, radius, "
            "price policy, and retailer settings (including polling minimums) against config/monitor.example.yaml."
        ) from None


def load_pushover_credentials(env_file: Path) -> PushoverCredentials:
    try:
        values = dotenv_values(env_file, interpolate=False) if env_file.is_file() else {}
        token = os.environ.get("PUSHOVER_APP_TOKEN", values.get("PUSHOVER_APP_TOKEN") or "")
        user = os.environ.get("PUSHOVER_USER_KEY", values.get("PUSHOVER_USER_KEY") or "")
        return PushoverCredentials(app_token=SecretStr(token), user_key=SecretStr(user))
    except (OSError, UnicodeError, ValidationError):
        raise ConfigError(
            "Missing or invalid Pushover credentials. Set PUSHOVER_APP_TOKEN and PUSHOVER_USER_KEY locally."
        ) from None


def load_costco_inventory_client_id(env_file: Path) -> str:
    try:
        values = dotenv_values(env_file, interpolate=False) if env_file.is_file() else {}
        client_id = os.environ.get("COSTCO_INVENTORY_CLIENT_ID", values.get("COSTCO_INVENTORY_CLIENT_ID") or "").strip()
        if client_id:
            return client_id
    except (OSError, UnicodeError):
        pass
    raise ConfigError("Missing COSTCO_INVENTORY_CLIENT_ID. Set it in the local .env file or environment.")


def load_target_inventory_settings(env_file: Path) -> tuple[str, str, tuple[str, ...]]:
    try:
        values = dotenv_values(env_file, interpolate=False) if env_file.is_file() else {}
        def value(name):
            return os.environ.get(name, values.get(name) or "").strip()
        key, visitor_id = value("TARGET_INVENTORY_KEY"), value("TARGET_INVENTORY_VISITOR_ID")
        zips = tuple(code.strip() for code in value("TARGET_INVENTORY_ZIPS").split(","))
        if (key and visitor_id and 1 <= len(zips) <= 3 and len(set(zips)) == len(zips)
                and all(re.fullmatch(r"[0-9]{5}", code) for code in zips)):
            return key, visitor_id, zips
    except (OSError, UnicodeError):
        pass
    raise ConfigError("Set TARGET_INVENTORY_KEY, TARGET_INVENTORY_VISITOR_ID and up to three distinct "
                      "comma-separated TARGET_INVENTORY_ZIPS locally.")

def load_bestbuy_browser_stores(env_file: Path) -> tuple[tuple[str, str | None], ...]:
    try:
        values = dotenv_values(env_file, interpolate=False) if env_file.is_file() else {}
        raw = os.environ.get("BESTBUY_BROWSER_STORES", values.get("BESTBUY_BROWSER_STORES") or "")
        stores = tuple(tuple(part.strip() for part in entry.split(":", 1)) for entry in raw.split(","))
        if (1 <= len(stores) <= 3
                and all(re.fullmatch(r"[0-9]{5}", entry[0]) and (len(entry) == 1 or entry[1]) for entry in stores)
                and len({entry[0] for entry in stores}) == len(stores)):
            return tuple((entry[0], entry[1] if len(entry) == 2 else None) for entry in stores)
    except (OSError, UnicodeError):
        pass
    raise ConfigError("Set BESTBUY_BROWSER_STORES locally as comma-separated ZIPs (or ZIP:Exact Store Name pairs).")
