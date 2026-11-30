"""Resolve explicit dedicated-region cabinets separately from shared cabinets."""
from __future__ import annotations

# Confirmed by the team; other cabinets are assigned explicitly in the UI.
KNOWN_ACCOUNT_LABELS = {"novakid israel": "novakid_israel"}


def account_profile(mapped: object = None, label: object = None) -> str | None:
    value = str(mapped or "").strip().lstrip("@").lower()
    if value and value not in ("nan", "none"):
        return value
    return KNOWN_ACCOUNT_LABELS.get(" ".join(str(label or "").lower().split()))


def applicable_accounts(accounts: list[dict], profile: str) -> list[dict]:
    return [a for a in accounts if account_profile(a.get("novakid_account"), a.get("label")) in (None, profile)]
