from __future__ import annotations

import pandas as pd

from core.db import db_df
from integrations.ad_naming import publication_candidates, is_ba_campaign


def enrich_ads(ads: pd.DataFrame, since: str, until: str) -> pd.DataFrame:
    """Match only identical reporting periods; never allocate post totals to ads."""
    result = ads.copy()
    meta = db_df("SELECT account, publication_id, meta_followers FROM meta_publications WHERE period_start=? AND period_end=?", [since, until])
    lookup = {(str(r.account), str(r.publication_id)): float(r.meta_followers) for r in meta.itertuples()}
    result["budget"] = result["campaign_name"].map(lambda name: "BA" if is_ba_campaign(name) else "Non-BA")
    result["meta_key"] = None
    result["meta_followers"] = float("nan")
    result["cpf_meta"] = float("nan")
    for idx, row in result.iterrows():
        for candidate in publication_candidates(row.get("ad_name"), row.get("effective_instagram_media_id")):
            key = (str(row.get("instagram_username")), candidate)
            if key in lookup:
                result.at[idx, "meta_key"] = "|".join(key)
                result.at[idx, "meta_followers"] = lookup[key]
                break
    matched = result[result["meta_key"].notna()]
    for _, group in matched.groupby("meta_key"):
        follows = group["meta_followers"].iloc[0]
        if follows > 0:
            result.loc[group.index, "cpf_meta"] = group["spend"].sum() / follows
    return result


def report_ad_names(report: pd.DataFrame) -> pd.DataFrame:
    """Display full ad names while retaining publication IDs as stable edit keys."""
    result = report.copy()
    result["ad_name"] = ""
    from core.database import connect_db
    from integrations.ads_paid_followers import _period_ads, resolve_paid_rows
    for (start, end), group in result.groupby(["period_start", "period_end"]):
        with connect_db() as conn:
            ids = [r[0] for r in conn.execute("SELECT DISTINCT account_id FROM fb_campaigns")]
            ads = _period_ads(conn, ids, start, end) if ids else []
            meta_ids: dict[str, set[str]] = {}
            for pub, account in conn.execute("SELECT publication_id,account FROM meta_publications WHERE period_start=? AND period_end=?", (start, end)):
                meta_ids.setdefault(str(pub), set()).add(str(account))
            media_accounts = {str(r[0]): str(r[1]) for r in conn.execute("SELECT media_id,account FROM ig_media")}
        names: dict[tuple[str, str], set[str]] = {}
        for ad in ads:
            matched, _ = resolve_paid_rows([ad], meta_ids, media_accounts, set(group["account"]))
            for key in matched:
                names.setdefault(key, set()).add(str(ad["ad_name"] or ""))
        for idx, row in group.iterrows():
            result.at[idx, "ad_name"] = "; ".join(sorted(names.get((row["account"], str(row["publication_id"])), set())))
    return result


def ads_totals(ads: pd.DataFrame) -> dict:
    totals = {col: ads[col].sum() for col in ("spend", "impressions", "clicks", "followers")}
    totals["ad_name"] = "TOTAL"
    totals["cpf"] = totals["spend"] / totals["followers"] if totals["followers"] > 0 else None
    totals["ctr"] = totals["clicks"] / totals["impressions"] * 100 if totals["impressions"] > 0 else None
    # Post totals shared between ads are intentionally not summed in this row.
    return totals
