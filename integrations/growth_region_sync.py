"""On-demand, region-scoped Ads loading with an inspectable classification preview."""
from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pandas as pd

from core.auth import require_permission
from core.ad_accounts import account_profile, applicable_accounts
from core.db import db_df
from core.growth import month_bounds
from integrations.ad_naming import growth_channel, is_partnership_ad
from integrations.facebook_ads_client import is_configured
from integrations.facebook_ads_sync import MAX_SYNC_DAYS, sync_ad_account


def today_istanbul() -> date:
    return datetime.now(ZoneInfo("Europe/Istanbul")).date()


def region_options() -> dict[str, str]:
    from screens.facebook_ads import PROFILE_REGION_DEFAULTS, _instagram_profile_options
    ids = db_df("SELECT account_id FROM fb_ad_accounts WHERE is_active=1")["account_id"].tolist()
    # Defaults let a new database sync one region before any discovery sync.
    return {**PROFILE_REGION_DEFAULTS, **_instagram_profile_options(ids)}


def region_sources(profile: str) -> list[dict]:
    accounts = db_df("SELECT * FROM fb_ad_accounts WHERE is_active=1 ORDER BY label").to_dict("records")
    return applicable_accounts(accounts, profile)


def sync_growth_region(month: str, profile: str, user: dict, *, since: date | None = None, until: date | None = None) -> dict:
    require_permission(user, "manage_fb_ads")
    start, end = month_bounds(month)
    today = today_istanbul()
    if since is None and start > today:
        raise ValueError("Нельзя загружать будущий месяц.")
    end = min(end, today)
    if (since is None) != (until is None):
        raise ValueError("Укажите обе даты периода.")
    if since is not None:
        start, end = since, until
    if start > end or end > today:
        raise ValueError("Проверьте даты: начало не позже окончания, окончание не в будущем.")
    if (end - start).days + 1 > MAX_SYNC_DAYS:
        raise ValueError(f"Выберите не более {MAX_SYNC_DAYS} дней.")
    options = region_options()
    if profile not in options:
        raise ValueError("Неизвестный регион. Выберите регион из списка.")
    if not is_configured():
        raise ValueError("META_ACCESS_TOKEN не настроен. Добавьте токен в настройки сервиса.")
    sources = region_sources(profile)
    if not sources:
        raise ValueError("Добавьте активный рекламный кабинет в разделе Facebook Ads.")
    messages = []
    for source in sources:
        account_id = source["account_id"]
        dedicated = account_profile(source.get("novakid_account"), source.get("label")) == profile
        result = sync_ad_account(account_id, start, end, triggered_by=user["username"],
                                 region_code=None if dedicated else options[profile], profile_name=profile)
        scope = "весь кабинет" if dedicated else f"[r:{options[profile]}]"
        messages.append(f"{source.get('label') or account_id} ({account_id}, {scope}): {result.message}")
        if result.status != "ok":
            return {"ok": False, "messages": messages}
    return {"ok": True, "messages": messages, "profile": profile, "region_code": options[profile],
            "since": start.isoformat(), "until": end.isoformat(), "month": month}


def region_preview(profile: str, region_code: str, since: str, until: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    from screens.facebook_ads import _ads_overview_df
    sources = region_sources(profile)
    ids = [a["account_id"] for a in sources]
    dedicated_ids = {a["account_id"] for a in sources if account_profile(a.get("novakid_account"), a.get("label")) == profile}
    ads = _ads_overview_df(ids, date.fromisoformat(since), date.fromisoformat(until), profile)
    if not ads.empty:
        # Match the same campaign tag used by the API region filter, including aliases.
        ads = ads[ads["account_id"].isin(dedicated_ids) | ads["campaign_name"].fillna("").str.contains(f"[r:{region_code}]", case=False, regex=False)].copy()
    ads["partnership"] = ads["ad_name"].map(is_partnership_ad) if not ads.empty else pd.Series(dtype=bool)
    ads["category"] = ads.apply(lambda r: growth_channel(r["campaign_name"], r["ad_name"]), axis=1) if not ads.empty else pd.Series(dtype=str)
    # Partnership ads promote the creator rather than the Novakid account, so
    # neither their follows nor their spend belong in regional source reporting.
    ads = ads[ads["category"] != "partnership"].copy()
    rows = []
    for category in ("smm", "ba", "paid_social"):
        subset = ads[ads["category"] == category]
        follows = float(subset["followers"].sum()) if not subset.empty else 0
        spend = float(subset["spend"].sum()) if not subset.empty else 0
        rows.append({"category": category, "ads": len(subset), "followers": follows, "spend": spend,
                     "cpf": spend / follows if follows > 0 else None})
    return pd.DataFrame(rows), ads
