"""Private runtime settings. Never expose raw configuration or credentials in errors."""

import os
import re
from pathlib import Path
from typing import Literal

import yaml
from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictBool, StrictInt, ValidationError, field_validator

from .models import Vendor
from .polling import validate_interval, validate_inventory_interval_range

DEFAULT_CONFIG = Path("config/monitor.local.yaml")


class ConfigError(ValueError):
    """Sanitized user-facing configuration error."""


class SettingsModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class SourceSettings(SettingsModel):
    enabled: StrictBool = True
    permitted_access: StrictBool = False


class CostcoSettings(SourceSettings):
    poll_interval_seconds: StrictInt | tuple[StrictInt, StrictInt] = (20, 25)

    @field_validator("poll_interval_seconds")
    @classmethod
    def validate_cadence(cls, value):
        if isinstance(value, tuple):
            return validate_inventory_interval_range(value)
        return validate_interval(Vendor.COSTCO, value)


class PlayStationSettings(SourceSettings):
    poll_interval_seconds: StrictInt = 60

    @field_validator("poll_interval_seconds")
    @classmethod
    def validate_cadence(cls, value):
        return validate_interval(Vendor.PLAYSTATION, value)


class RegionalSettings(SourceSettings):
    zip_codes: tuple[str, ...] = Field(default=(), max_length=3, repr=False)

    @field_validator("zip_codes", mode="before")
    @classmethod
    def validate_zips(cls, value):
        if not isinstance(value, (list, tuple)) or len(value) > 3:
            raise ValueError("Expected up to three distinct ZIPs")
        if any(not isinstance(code, str) or re.fullmatch(r"[0-9]{5}", code) is None for code in value):
            raise ValueError("ZIPs must be quoted five-digit strings")
        if len(set(value)) != len(value):
            raise ValueError("ZIPs must be distinct")
        return tuple(value)


class TargetSettings(RegionalSettings):
    poll_interval_seconds: StrictInt = 30
    radius_miles: Literal[50] = 50

    @field_validator("poll_interval_seconds")
    @classmethod
    def validate_cadence(cls, value):
        return validate_interval(Vendor.TARGET, value)


class BestBuySettings(RegionalSettings):
    poll_interval_seconds: StrictInt = 60

    @field_validator("poll_interval_seconds")
    @classmethod
    def validate_cadence(cls, value):
        return validate_interval(Vendor.BESTBUY, value)


class RetailerSettings(SettingsModel):
    costco: CostcoSettings = CostcoSettings()
    playstation: PlayStationSettings = PlayStationSettings()
    target: TargetSettings = TargetSettings()
    bestbuy: BestBuySettings = BestBuySettings()

    def source(self, vendor: Vendor) -> SourceSettings:
        return getattr(self, vendor.value)


class NotificationSettings(SettingsModel):
    high_priority: StrictBool = False


class MonitorConfig(SettingsModel):
    notifications: NotificationSettings = NotificationSettings()
    retailers: RetailerSettings = RetailerSettings()

    def enabled_vendors(self) -> tuple[Vendor, ...]:
        return tuple(vendor for vendor in Vendor if self.retailers.source(vendor).enabled)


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
        raise ConfigError(
            "Invalid or missing private YAML. Compare with config/monitor.example.yaml. "
            "Legacy location/price-policy config must be migrated; no file was modified."
        ) from None


def load_env(env_file: Path) -> dict[str, str]:
    try:
        values = dotenv_values(env_file, interpolate=False) if env_file.is_file() else {}
        return {**{key: value or "" for key, value in values.items()}, **os.environ}
    except (OSError, UnicodeError):
        raise ConfigError("Unable to read private environment settings.") from None


def required_env(values: dict[str, str], name: str) -> str:
    value = values.get(name, "").strip()
    if not value:
        raise ConfigError(f"Missing {name}; set it in the private .env or environment.")
    return value


def load_pushover_credentials(env_file: Path) -> PushoverCredentials:
    values = load_env(env_file)
    return PushoverCredentials(app_token=required_env(values, "PUSHOVER_APP_TOKEN"),
                               user_key=required_env(values, "PUSHOVER_USER_KEY"))
