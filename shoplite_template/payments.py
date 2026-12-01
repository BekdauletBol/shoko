"""Client for the (simulated) external payment provider.

The provider's health is controlled from outside ShopLite through a state
file, so an outage can happen without any code change in this repository.
"""
import os
import uuid

STATE_FILE = os.environ.get("PROVIDER_STATE_FILE", "")


def _provider_up():
    if not STATE_FILE or not os.path.exists(STATE_FILE):
        return True
    with open(STATE_FILE) as f:
        return f.read().strip() != "down"


def charge(amount_cents):
    if not _provider_up():
        return False, "upstream 503 from payments.example: service unavailable"
    return True, "pay_" + uuid.uuid4().hex[:10]
