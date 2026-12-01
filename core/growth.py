from __future__ import annotations

import calendar
import math
from datetime import date

import pandas as pd

from core.auth import require_permission
from core.ad_accounts import account_profile, applicable_accounts
from core.config import now_utc
from core.database import connect_db
from core.db import db_df
from integrations.ad_naming import growth_channel

REGIONS = {
    "AE/ARAB/SA": "novakid_mena", "CZ/SK": "novakid_czech", "DE": "novakid_de",
    "ES": "novakidespana", "FR": "novakid_france", "IL": "novakid_israel",
    "IT": "novakiditalia", "JP": "novakid_jp", "KR": "novakid_korea",
    "PL": "novakidpolska", "RO": "novakid_romania", "RU": "novakid_english",
    "TR": "novakidturkiye", "GLOBAL": "novakid_global",
}
INPUT_COLUMNS = ["total_new_followers", "smm_followers", "smm_spend", "ba_followers", "ba_spend",
                 "paid_social_followers", "paid_social_spend", "organic_followers", "influencer_spend"]


def month_bounds(month: str) -> tuple[date, date]:
    start = date.fromisoformat(month + "-01")
    return start, start.replace(day=calendar.monthrange(start.year, start.month)[1])


def next_month(month: str) -> str:
    start, _ = month_bounds(month)
    return f"{start.year + (start.month == 12):04d}-{start.month % 12 + 1:02d}"


def nullable_number(value, integer=False):
    if value is None or pd.isna(value) or str(value).strip() == "":
        return None
    n = float(str(value).replace("$", "").replace(",", "").strip())
    if not math.isfinite(n) or n < 0 or (integer and not n.is_integer()):
        raise ValueError("Values must be finite, non-negative; follower counts must be integers.")
    return int(n) if integer else n


def save_growth_inputs(frame: pd.DataFrame, user: dict, source: str = "manual") -> int:
    require_permission(user, "edit_reports")
    records = []
    for row in frame.to_dict("records"):
        month_bounds(str(row["month"]))
        account = str(row["account"]).strip()
        if not account:
            raise ValueError("Account is required.")
        values = [nullable_number(row.get(col), "followers" in col) for col in INPUT_COLUMNS]
        records.append((account, str(row["month"]), *values, source, user["username"], now_utc()))
    with connect_db() as conn:
        for record in records:
            conn.execute(f"""INSERT INTO growth_monthly_inputs
                (account,month,{','.join(INPUT_COLUMNS)},source,updated_by,updated_at)
                VALUES({','.join('?' for _ in record)})
                ON CONFLICT(account,month) DO UPDATE SET
                {','.join(c+'=excluded.'+c for c in INPUT_COLUMNS)},
                source=excluded.source,updated_by=excluded.updated_by,updated_at=excluded.updated_at""", record)
        conn.commit()
    return len(records)


def save_follower_snapshot(account: str, month: str, followers: object, user: dict) -> None:
    """Save the total account audience observed on the first day of a month."""
    require_permission(user, "edit_reports")
    month_bounds(month)
    account = str(account).strip().lstrip("@").lower()
    if not account:
        raise ValueError("Account is required.")
    value = nullable_number(followers, True)
    if value is None:
        raise ValueError("Follower count is required.")
    with connect_db() as conn:
        conn.execute("""INSERT INTO growth_monthly_inputs
            (account,month,followers_on_first,source,updated_by,updated_at)
            VALUES(?,?,?,?,?,?)
            ON CONFLICT(account,month) DO UPDATE SET
            followers_on_first=excluded.followers_on_first,
            source=excluded.source,updated_by=excluded.updated_by,updated_at=excluded.updated_at""",
            (account, month, value, "monthly follower snapshot", user["username"], now_utc()))
        conn.commit()


def reference_rows(frame: pd.DataFrame) -> pd.DataFrame:
    """Import 2026_IG inputs; its subtraction formulas treat blank channels as zero."""
    if list(frame.columns[:3]) != ["Month", "Region", "TOTAL NEW FOLLOWERS"] or len(frame.columns) < 18:
        raise ValueError("Expected the 2026_IG CSV with Month, Region, TOTAL NEW FOLLOWERS and 18 columns.")
    current_month = None
    result = []
    for values in frame.itertuples(index=False, name=None):
        label = str(values[0]).strip()
        if label.upper() == "TOTAL":
            continue
        if pd.notna(values[0]) and label:
            current_month = pd.to_datetime(label, errors="raise").strftime("%Y-%m")
        if not current_month or pd.isna(values[1]):
            continue
        region = str(values[1]).strip()
        # Unknown regions are explicit, not silently mapped to an unrelated profile.
        row = {"month": current_month, "account": REGIONS.get(region, region)}
        row["total_new_followers"] = nullable_number(values[2], True)
        for follower_pos, cpf_pos, prefix in ((3, 4, "smm"), (6, 7, "ba"), (9, 10, "paid_social")):
            follows = nullable_number(values[follower_pos], True)
            cpf = nullable_number(values[cpf_pos])
            row[prefix + "_followers"] = follows
            row[prefix + "_spend"] = follows * cpf if follows is not None and cpf is not None else None
        row["organic_followers"] = nullable_number(values[12], True)
        row["influencer_spend"] = nullable_number(values[17])
        if row["total_new_followers"] is not None:
            # Verified source formula: C-D-G-J-M. Sheets evaluates empty
            # channel cells as zero; do not apply this rule to manual inputs.
            for col in ("smm_followers", "ba_followers", "paid_social_followers", "organic_followers"):
                if row[col] is None:
                    row[col] = 0
        if any(row.get(col) is not None for col in INPUT_COLUMNS):
            result.append(row)
    parsed = pd.DataFrame(result)
    if not parsed.empty and parsed.duplicated(["account", "month"]).any():
        raise ValueError("Duplicate account/month rows in CSV.")
    return parsed


def growth_report(month: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    from screens.facebook_ads import _ads_overview_df, _instagram_profile_options, PROFILE_REGION_DEFAULTS
    start, end = month_bounds(month)
    cabinets = db_df("SELECT * FROM fb_ad_accounts WHERE is_active=1").to_dict("records")
    ids = [a["account_id"] for a in cabinets]
    ads = _ads_overview_df(ids, start, end)
    inputs = db_df("SELECT * FROM growth_monthly_inputs WHERE month=?", [month])
    following_inputs = db_df("SELECT * FROM growth_monthly_inputs WHERE month=?", [next_month(month)])
    accounts = set(inputs["account"]) | set(following_inputs["account"])
    accounts |= {p for a in cabinets if (p := account_profile(a.get("novakid_account"), a.get("label")))}
    if not ads.empty:
        accounts |= set(ads["instagram_username"].dropna())
    # Only a sync covering the entire calendar month supports full-month API totals.
    scopes = {**PROFILE_REGION_DEFAULTS, **_instagram_profile_options(ids)}
    snapshots = db_df("SELECT account_id,region_code FROM fb_period_totals WHERE period_start=? AND period_end=?",
                      [start.isoformat(), end.isoformat()])
    coverage = set(zip(snapshots["account_id"], snapshots["region_code"]))
    accounts |= {profile for profile, region in scopes.items() if any((a, region) in coverage for a in ids)}
    organic = db_df("""SELECT account, SUM(final_followers) AS followers FROM final_results
        WHERE period_start=? AND period_end=? GROUP BY account""", [start.isoformat(), end.isoformat()])
    organic_map = dict(zip(organic["account"], organic["followers"]))
    accounts |= set(organic_map)
    if not accounts:
        accounts = set(REGIONS.values())
    by_account = {r["account"]: r for r in inputs.to_dict("records")}
    following_by_account = {r["account"]: r for r in following_inputs.to_dict("records")}
    rows = []
    for account in sorted(accounts):
        row = {"account": account, "month": month}
        saved = by_account.get(account, {})
        following = following_by_account.get(account, {})
        account_ads = ads[ads["instagram_username"] == account] if not ads.empty else ads
        relevant = applicable_accounts(cabinets, account)
        covered = bool(relevant) and all(
            (a["account_id"], "") in coverage or
            (not account_profile(a.get("novakid_account"), a.get("label")) and
             (a["account_id"], scopes.get(account)) in coverage)
            for a in relevant)
        if not account_ads.empty:
            account_ads = account_ads.copy()
            account_ads["growth_channel"] = account_ads.apply(lambda r: growth_channel(r["campaign_name"], r["ad_name"]), axis=1)
        for prefix in ("smm", "ba", "paid_social"):
            auto_followers = auto_spend = None
            if covered:
                subset = account_ads
                if not subset.empty:
                    subset = subset[subset["growth_channel"] == prefix]
                auto_followers = float(subset["followers"].sum()) if not subset.empty else 0
                auto_spend = float(subset["spend"].sum()) if not subset.empty else 0
            row[prefix + "_api_followers"] = auto_followers
            row[prefix + "_api_spend"] = auto_spend
            for suffix, auto in (("followers", auto_followers), ("spend", auto_spend)):
                manual = saved.get(prefix + "_" + suffix)
                row[prefix + "_" + suffix] = manual if pd.notna(manual) else auto
        row["followers_start"] = saved.get("followers_on_first")
        row["followers_end"] = following.get("followers_on_first")
        if pd.notna(row["followers_start"]) and pd.notna(row["followers_end"]):
            row["total_new_followers"] = row["followers_end"] - row["followers_start"]
        else:
            # Keep imported Google Sheet periods usable until both snapshots exist.
            row["total_new_followers"] = saved.get("total_new_followers")
        row["influencer_spend"] = saved.get("influencer_spend")
        manual_organic = saved.get("organic_followers")
        row["organic_followers"] = manual_organic if pd.notna(manual_organic) else organic_map.get(account)
        row["source"] = saved.get("source", "API / Reports")
        rows.append(row)
    result = calculate_growth(pd.DataFrame(rows))
    return result, inputs


def calculate_growth(frame: pd.DataFrame) -> pd.DataFrame:
    result = frame.copy()
    for col in INPUT_COLUMNS:
        result[col] = pd.to_numeric(result[col], errors="coerce")
    parts = ["smm_followers", "ba_followers", "paid_social_followers", "organic_followers"]
    result["mix_followers"] = result["total_new_followers"] - result[parts].sum(axis=1, min_count=4)
    for prefix in ("smm", "ba", "paid_social"):
        result[prefix + "_cpf"] = result[prefix + "_spend"] / result[prefix + "_followers"].where(result[prefix + "_followers"] > 0)
    for prefix in ("smm", "ba", "paid_social", "organic", "mix"):
        result[prefix + "_share"] = 100 * result[prefix + "_followers"] / result["total_new_followers"].where(result["total_new_followers"] > 0)
    return result


def growth_totals(frame: pd.DataFrame) -> pd.DataFrame:
    # Unknown regions must not silently disappear from the total.
    row = {col: frame[col].sum(min_count=len(frame)) for col in INPUT_COLUMNS}
    for col in ("followers_start", "followers_end"):
        if col in frame:
            row[col] = frame[col].sum(min_count=len(frame))
    return calculate_growth(pd.DataFrame([{"account": "TOTAL", "month": "", **row}]))
