import math
import os
from urllib.parse import urlsplit


API_BASE_URL = os.getenv("API_BASE_URL", "http://localhost:8000").rstrip("/")

POLL_INTERVAL = float(os.getenv("POLL_INTERVAL", "5"))
PICKUP_DELAY = float(os.getenv("PICKUP_DELAY", "10"))
DELIVERY_DELAY = float(os.getenv("DELIVERY_DELAY", "30"))
REQUEST_TIMEOUT = float(os.getenv("REQUEST_TIMEOUT", "10"))


def validate_config():
    settings = {
        "POLL_INTERVAL": POLL_INTERVAL,
        "PICKUP_DELAY": PICKUP_DELAY,
        "DELIVERY_DELAY": DELIVERY_DELAY,
        "REQUEST_TIMEOUT": REQUEST_TIMEOUT,
    }

    for name, value in settings.items():
        if not math.isfinite(value) or value < 0:
            raise ValueError(f"Invalid value for {name}")

    if POLL_INTERVAL == 0 or REQUEST_TIMEOUT == 0:
        raise ValueError("POLL_INTERVAL and REQUEST_TIMEOUT must be positive")

    url = urlsplit(API_BASE_URL)
    if (
        url.scheme not in ("http", "https")
        or not url.hostname
        or url.query
        or url.fragment
    ):
        raise ValueError("Invalid API_BASE_URL")
    # Accessing port validates malformed/out-of-range port numbers.
    _ = url.port
