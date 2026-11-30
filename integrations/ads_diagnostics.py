"""Read-only API explorer; no regional routing, category assignment or DB writes."""
from __future__ import annotations

import re
from datetime import date

import pandas as pd

from core.auth import require_permission
from integrations.facebook_ads_client import _get_all_pages, get_insights, get_ads_by_ids, get_ad_links
from integrations.facebook_ads_sync import _instagram_followers_from_insight, _is_instagram_follow_action
from integrations.growth_region_sync import today_istanbul

COLUMNS = ["ad_id", "campaign_name", "ad_name", "thumbnail_url", "followers", "spend",
           "instagram_permalink_url", "preview_shareable_link", "metric_fields", "api_note"]


def list_accessible_cabinets(user: dict) -> list[dict]:
    require_permission(user, "manage_fb_ads")
    accounts = _get_all_pages("me/adaccounts", {"fields": "id,name,currency,account_status", "limit": 100})
    unique = {a["id"]: {key: a.get(key) for key in ("id", "name", "currency", "account_status")}
              for a in accounts if re.fullmatch(r"act_\d+", str(a.get("id", "")))}
    return sorted(unique.values(), key=lambda a: (str(a.get("name") or "").casefold(), a["id"]))


def follower_fields(row: dict) -> list[str]:
    fields = []
    if row.get("instagram_profile_follow") is not None:
        fields.append("instagram_profile_follow")
    for field in ("actions", "conversions"):
        fields.extend(f"{field}.{a.get('action_type')}" for a in row.get(field) or []
                      if _is_instagram_follow_action(a.get("action_type")))
    return fields


def inspect_cabinet(account_id: str, since: date, until: date, user: dict) -> pd.DataFrame:
    require_permission(user, "manage_fb_ads")
    if not re.fullmatch(r"act_\d+", account_id):
        raise ValueError("Invalid ad account ID.")
    if since > until or until > today_istanbul() or (until - since).days >= 31:
        raise ValueError("Выберите от 1 до 31 дня, не в будущем.")
    # Deliberately no campaign, region, Instagram-profile, or partnership filtering.
    insights = get_insights(account_id, since.isoformat(), until.isoformat())
    totals = {}
    for insight in insights:
        ad_id = insight.get("ad_id")
        if not ad_id:
            continue
        record = totals.setdefault(ad_id, {"spend": 0., "followers": 0., "missing": False, "fields": set()})
        record["spend"] += float(insight.get("spend") or 0)
        fields = follower_fields(insight)
        record["fields"].update(fields)
        if not fields:
            record["missing"] = True
        record["followers"] += _instagram_followers_from_insight(insight)
    if not totals:
        return pd.DataFrame(columns=COLUMNS)
    details = {ad["id"]: ad for ad in get_ads_by_ids(list(totals))}
    rows = []
    for ad_id, metrics in totals.items():
        ad = details.get(ad_id, {})
        creative = ad.get("creative") or {}
        links = get_ad_links(ad_id)
        notes = []
        if metrics["missing"]:
            notes.append("Meta did not return a follow metric for every insight row; blank is not zero.")
        if not ad:
            notes.append("Ad details were not returned by Meta.")
        if links.get("link_error"):
            notes.append(links["link_error"])
        rows.append({"ad_id": ad_id, "campaign_name": (ad.get("campaign") or {}).get("name"),
                     "ad_name": ad.get("name") or ad_id,
                     "thumbnail_url": creative.get("thumbnail_url") or creative.get("image_url"),
                     "followers": None if metrics["missing"] else metrics["followers"], "spend": metrics["spend"],
                     "instagram_permalink_url": links.get("instagram_permalink_url"),
                     "preview_shareable_link": links.get("preview_shareable_link"),
                     "metric_fields": "; ".join(sorted(metrics["fields"])), "api_note": " ".join(notes)})
    return pd.DataFrame(rows, columns=COLUMNS).sort_values("spend", ascending=False).reset_index(drop=True)
