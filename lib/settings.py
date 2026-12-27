"""Shared defaults and optional local overrides."""
import tomllib
from pathlib import Path

from lib.technical_indicators import GROUPS
from lib.price_indicators import KINDS as PRICES
from lib.volume_indicators import KINDS as VOLUMES

INDICATORS = PRICES + VOLUMES
CONFIG = Path(__file__).resolve().parents[1] / "config" / "config.toml"


def load_settings(config):
    settings = {}
    required = {"port", "client", "feeds", "timeframes"}
    local = config.with_name("config.local.toml")
    if config.parent.name == "config" and not local.exists():
        local = config.parent.parent / "config.local.toml"
    for path in (config, local):
        if path != config and not path.exists():
            continue
        try:
            with path.open("rb") as stream:
                values = tomllib.load(stream)
        except tomllib.TOMLDecodeError as exc:
            raise ValueError(f"{path.name}: {exc}") from exc
        unknown = values.keys() - required - {"indicators", "normalization", "technical"}
        if unknown:
            raise ValueError(f"{path.name}: unknown settings {sorted(unknown)}")
        if path == config and required - values.keys():
            raise ValueError(f"{path.name}: missing settings {sorted(required - values.keys())}")
        for key in ("port", "client"):
            if key in values and type(values[key]) is not int:
                raise ValueError(f"{path.name}: {key} must be an integer")
        if "feeds" in values and not isinstance(values["feeds"], str):
            raise ValueError(f"{path.name}: feeds must be a comma-separated string")
        if "timeframes" in values:
            names = values["timeframes"]
            if not isinstance(names, list) or not names or not all(isinstance(n, str) for n in names):
                raise ValueError(f"{path.name}: timeframes must be a nonempty array of strings")
        if "indicators" in values:
            options = values.pop("indicators")
            if not isinstance(options, dict) or options.keys() - set(INDICATORS):
                raise ValueError(f"{path.name}: supported indicators are {INDICATORS}")
            for name, periods in options.items():
                if (not isinstance(periods, list)
                        or any(type(n) is not int or n < 2 for n in periods)
                        or len(set(periods)) != len(periods)):
                    raise ValueError(f"{path.name}: expected distinct integer periods >= 2 for {name}")
            settings.setdefault("indicators", {}).update(options)
        for key, allowed in (("normalization", {"method","window"}), ("technical", {"groups"})):
            section = values.pop(key, {})
            if not isinstance(section,dict) or section.keys() - allowed:
                raise ValueError(f"{path.name}: invalid [{key}] section")
            settings.setdefault(key, {}).update(section)
        settings.update(values)
    norm = settings["normalization"]
    norm.setdefault("method", "rolling_rms")
    norm.setdefault("window", 30)
    if (norm["method"] not in ("rolling_rms", "fixed")
            or type(norm["window"]) is not int or norm["window"] < 2):
        raise ValueError("Expected rolling_rms or fixed and a window >= 2")
    groups = settings["technical"].setdefault("groups", [])
    if (not isinstance(groups,list) or any(type(g) is not str or g not in GROUPS for g in groups)
            or len(groups) != len(set(groups))):
        raise ValueError(f"Expected distinct technical groups from {list(GROUPS)}")
    return settings
