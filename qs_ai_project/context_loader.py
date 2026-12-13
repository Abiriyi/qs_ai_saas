# context_loader.py
# Loads default measurement context from YAML for BoQ generation fallback
# Integrates with ai_pricing.py rate library for Nigerian Naira rates

import os
import yaml
import logging
from datetime import date

logger = logging.getLogger(__name__)

_CONTEXT_CACHE = None


def load_measurement_context(path=None):
    """
    Load the measurement_context.yaml file.
    Returns a dict with default values for BoQ generation fallback.
    Cached after first load for performance.
    The 'date' field is added dynamically at load time (not hardcoded in YAML).
    """
    global _CONTEXT_CACHE

    if _CONTEXT_CACHE is not None:
        return _CONTEXT_CACHE

    if path is None:
        base_path = os.path.dirname(os.path.abspath(__file__))
        path = os.path.join(base_path, "measurement_context.yaml")

    try:
        with open(path, "r") as f:
            context = yaml.safe_load(f)

        # Add current date dynamically (not hardcoded in YAML)
        context["date"] = date.today().isoformat()

        logger.info(f"Loaded measurement context from {path} (date: {context['date']})")
        _CONTEXT_CACHE = context
        return context
    except FileNotFoundError:
        logger.warning(f"Measurement context file not found: {path}")
        return {}
    except Exception as exc:
        logger.error(f"Error loading measurement context: {exc}")
        return {}


def get_foundation_defaults():
    """Return foundation-specific default values."""
    context = load_measurement_context()
    return context.get("foundation", {})


def get_currency_symbol():
    """Return the currency symbol (₦ for Nigerian Naira)."""
    context = load_measurement_context()
    return context.get("currency_symbol", "₦")


def get_currency_code():
    """Return the currency code (NGN)."""
    context = load_measurement_context()
    return context.get("currency", "NGN")


def get_default_locations():
    """Return list of default Nigerian locations."""
    context = load_measurement_context()
    return context.get("default_locations", ["Kaduna", "Abuja", "Kano", "Lagos", "Port-Harcourt"])


def get_default_location():
    """Return the default location (first in list)."""
    context = load_measurement_context()
    return context.get("default_location", "Kaduna")
