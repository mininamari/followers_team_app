from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Optional

from core.config import now_utc
from core.database import connect_db
from integrations.facebook_ads_client import (FacebookApiError, get_ads_by_ids, get_insights,
    get_instagram_accounts, get_ad_links, get_account_totals)

MAX_SYNC_DAYS = 90
SYNC_COOLDOWN_MINUTES = 5
SYNC_LOCK_STALE_MINUTES = 30


def _is_instagram_follow_action(action_type: object) -> bool:
    normalized = str(action_type or "").strip().lower()
    if not normalized or "unfollow" in normalized:
        return False
    if normalized == "like" or "facebook" in normalized or "page" in normalized:
        return False
    return "follow" in normalized


def _instagram_followers_from_insight(row: dict) -> float:
    # The dedicated metric is authoritative when Meta returns it. The same
    # conversions can also be mirrored under one or more action_type aliases,
    # so combining the sources would double count followers.
    if row.get("instagram_profile_follow") is not None:
        return float(row["instagram_profile_follow"] or 0)

    # Dedupe by action_type so an action present in both "actions" and
    # "conversions" isn't counted twice when the dedicated field is absent.
    by_type: dict[str, float] = {}
    for field_name in ("actions", "conversions"):
        for action in row.get(field_name) or []:
            action_type = str(action.get("action_type") or "")
            if action_type and _is_instagram_follow_action(action_type) and action_type not in by_type:
                by_type[action_type] = float(action.get("value", 0) or 0)
    return sum(by_type.values())


def _follow_sync_diagnostics(insights: list[dict]) -> str:
    total_follows = sum(_instagram_followers_from_insight(row) for row in insights)
    message = f"instagram follows: {total_follows:g}"
    follow_action_types = sorted({
        str(action.get("action_type"))
        for row in insights
        for field_name in ("actions", "conversions")
        for action in (row.get(field_name) or [])
        if "follow" in str(action.get("action_type", "")).lower()
        or str(action.get("action_type", "")).lower() == "like"
    })
    if follow_action_types:
        message += f"; follow action types: {', '.join(follow_action_types)}"
    return message


@dataclass
class SyncResult:
    account_id: str
    campaigns: int = 0
    ads: int = 0
    creatives: int = 0
    insight_rows: int = 0
    status: str = "ok"
    message: str = ""


def _parse_utc(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)


def _acquire_sync_lock(conn, account_id: str, enforce_cooldown: bool = True) -> tuple[bool, str]:
    """Atomically acquire an account lock and, by default, enforce a short sync cooldown."""
    now = datetime.utcnow()
    stale_before = (now - timedelta(minutes=SYNC_LOCK_STALE_MINUTES)).isoformat(timespec="seconds") + "Z"
    conn.execute("DELETE FROM fb_sync_locks WHERE acquired_at < ?", (stale_before,))
    cur = conn.execute(
        """
        INSERT INTO fb_sync_locks(account_id, acquired_at) VALUES(?,?)
        ON CONFLICT(account_id) DO NOTHING
        RETURNING account_id
        """,
        (account_id, now_utc()),
    )
    if cur.fetchone() is None:
        conn.commit()
        return False, "Synchronization for this ad account is already running."
    if not enforce_cooldown:
        conn.commit()
        return True, ""

    last = conn.execute(
        """
        SELECT finished_at FROM fb_sync_log
        WHERE account_id=? AND status='ok' AND finished_at IS NOT NULL
        ORDER BY finished_at DESC LIMIT 1
        """,
        (account_id,),
    ).fetchone()
    if last:
        elapsed = now - _parse_utc(last[0])
        if elapsed < timedelta(minutes=SYNC_COOLDOWN_MINUTES):
            remaining = max(1, int((timedelta(minutes=SYNC_COOLDOWN_MINUTES) - elapsed).total_seconds()) + 1)
            conn.execute("DELETE FROM fb_sync_locks WHERE account_id=?", (account_id,))
            conn.commit()
            return False, f"Please wait {remaining} seconds before syncing this ad account again."
    conn.commit()
    return True, ""


def _release_sync_lock(account_id: str) -> None:
    with connect_db() as conn:
        conn.execute("DELETE FROM fb_sync_locks WHERE account_id=?", (account_id,))
        conn.commit()


def _log_start(conn, account_id: str, triggered_by: str, since: date, until: date) -> int:
    cur = conn.execute(
        """INSERT INTO fb_sync_log(
               account_id, started_at, status, triggered_by, period_start, period_end
           ) VALUES(?,?,?,?,?,?) RETURNING id""",
        (account_id, now_utc(), "running", triggered_by, since.isoformat(), until.isoformat()),
    )
    log_id = int(cur.fetchone()[0])
    conn.commit()
    return log_id


def _log_finish(conn, log_id: int, status: str, message: str) -> None:
    conn.execute(
        "UPDATE fb_sync_log SET finished_at=?, status=?, message=? WHERE id=?",
        (now_utc(), status, message, log_id),
    )
    conn.commit()


def sync_ad_account(
    account_id: str,
    since: date,
    until: date,
    triggered_by: str = "system",
    region_code: str | None = None,
    profile_name: str | None = None,
    enforce_cooldown: bool = True,
) -> SyncResult:
    result = SyncResult(account_id=account_id)
    if since > until:
        result.status = "error"
        result.message = "The period start must not be later than its end."
        return result
    if (until - since).days + 1 > MAX_SYNC_DAYS:
        result.status = "error"
        result.message = f"Select a period of no more than {MAX_SYNC_DAYS} days."
        return result
    with connect_db() as conn:
        acquired, reason = _acquire_sync_lock(conn, account_id, enforce_cooldown)
        if not acquired:
            result.status = "skipped"
            result.message = reason
            return result
        log_id = _log_start(conn, account_id, triggered_by, since, until)
        try:
            updated_at = now_utc()

            insights = get_insights(
                account_id,
                since.isoformat(),
                until.isoformat(),
                region_code=region_code,
            )
            ads = get_ads_by_ids([row["ad_id"] for row in insights if row.get("ad_id")])
            # Complete remote reads before opening a long database write transaction.
            for ad in ads:
                ad.update(get_ad_links(ad["id"]))
            totals = None
            totals_error = ""
            try:
                totals = get_account_totals(account_id, since.isoformat(), until.isoformat(), region_code)
            except FacebookApiError as exc:
                totals_error = f"; account totals unavailable: {exc}"
            campaigns_by_id = {
                ad["campaign"]["id"]: ad["campaign"]
                for ad in ads
                if ad.get("campaign", {}).get("id")
            }
            campaigns = list(campaigns_by_id.values())
            for campaign in campaigns:
                conn.execute(
                    """
                    INSERT INTO fb_campaigns(campaign_id, account_id, name, objective, status, created_time, updated_at)
                    VALUES(?,?,?,?,?,?,?)
                    ON CONFLICT(campaign_id) DO UPDATE SET
                        account_id=excluded.account_id,
                        name=excluded.name,
                        objective=excluded.objective,
                        status=excluded.status,
                        created_time=excluded.created_time,
                        updated_at=excluded.updated_at
                    """,
                    (
                        campaign["id"], account_id, campaign.get("name"), campaign.get("objective"),
                        campaign.get("status"), campaign.get("created_time"), updated_at,
                    ),
                )
            result.campaigns = len(campaigns)

            for ad in ads:
                campaign_id = ad.get("campaign", {}).get("id")
                if not campaign_id:
                    continue
                conn.execute(
                    """
                    INSERT INTO fb_ads(ad_id, campaign_id, adset_id, name, status, updated_at)
                    VALUES(?,?,?,?,?,?)
                    ON CONFLICT(ad_id) DO UPDATE SET
                        campaign_id=excluded.campaign_id,
                        adset_id=excluded.adset_id,
                        name=excluded.name,
                        status=excluded.status,
                        updated_at=excluded.updated_at
                    """,
                    (ad["id"], campaign_id, ad.get("adset_id"), ad.get("name"), ad.get("status"), updated_at),
                )
                conn.execute("""UPDATE fb_ads SET created_time=?,
                    instagram_permalink_url=COALESCE(?, instagram_permalink_url),
                    preview_shareable_link=COALESCE(?, preview_shareable_link), link_error=?
                    WHERE ad_id=?""", (ad.get("created_time"), ad.get("instagram_permalink_url"),
                    ad.get("preview_shareable_link"), ad.get("link_error"), ad["id"]))

                creative = ad.get("creative")
                if not creative:
                    continue
                conn.execute(
                    """
                    INSERT INTO fb_creatives(
                        creative_id, ad_id, title, body, image_url, thumbnail_url,
                        video_id, instagram_user_id, effective_instagram_media_id, updated_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(creative_id) DO UPDATE SET
                        ad_id=excluded.ad_id,
                        title=excluded.title,
                        body=excluded.body,
                        image_url=excluded.image_url,
                        thumbnail_url=excluded.thumbnail_url,
                        video_id=excluded.video_id,
                        instagram_user_id=excluded.instagram_user_id,
                        effective_instagram_media_id=excluded.effective_instagram_media_id,
                        updated_at=excluded.updated_at
                    """,
                    (
                        creative["id"], ad["id"], creative.get("title"), creative.get("body"),
                        creative.get("image_url"), creative.get("thumbnail_url"), creative.get("video_id"),
                        creative.get("instagram_user_id"), creative.get("effective_instagram_media_id"), updated_at,
                    ),
                )
                result.creatives += 1
            result.ads = len(ads)

            # Remove old daily rows in the successfully fetched scope, including
            # ads which now have zero delivery. Failed API reads never reach here.
            scope_sql = " AND LOWER(c.name) LIKE ?" if region_code else ""
            scope_params = [f"%[r:{region_code.lower()}]%"] if region_code else []
            conn.execute(f"""DELETE FROM fb_insights WHERE date_start>=? AND date_stop<=?
                AND ad_id IN (SELECT a.ad_id FROM fb_ads a JOIN fb_campaigns c
                ON c.campaign_id=a.campaign_id WHERE c.account_id=?{scope_sql})""",
                [since.isoformat(), until.isoformat(), account_id, *scope_params])
            for row in insights:
                conn.execute(
                    """
                    INSERT INTO fb_insights(
                        ad_id, date_start, date_stop, spend, impressions, reach, clicks, instagram_followers
                    ) VALUES(?,?,?,?,?,?,?,?)
                    ON CONFLICT(ad_id, date_start, date_stop) DO UPDATE SET
                        spend=excluded.spend,
                        impressions=excluded.impressions,
                        reach=excluded.reach,
                        clicks=excluded.clicks,
                        instagram_followers=excluded.instagram_followers
                    """,
                    (
                        row["ad_id"], row["date_start"], row["date_stop"],
                        float(row.get("spend", 0) or 0), int(row.get("impressions", 0) or 0),
                        int(row.get("reach", 0) or 0), int(row.get("clicks", 0) or 0),
                        _instagram_followers_from_insight(row),
                    ),
                )
            result.insight_rows = len(insights)
            # Replace the exact snapshot, including a genuinely empty account period.
            conn.execute("""DELETE FROM fb_period_totals WHERE account_id=? AND region_code=?
                AND period_start=? AND period_end=?""",
                (account_id, region_code or "", since.isoformat(), until.isoformat()))
            if totals is not None:
                conn.execute("""INSERT INTO fb_period_totals VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                    (account_id, region_code or "", since.isoformat(), until.isoformat(),
                     float(totals.get("spend", 0)), int(totals.get("impressions", 0)),
                     int(totals["reach"]) if totals.get("reach") is not None else None,
                     int(totals.get("clicks", 0)), _instagram_followers_from_insight(totals),
                     totals.get("account_currency"), updated_at))

            try:
                instagram_accounts = get_instagram_accounts(account_id)
                for instagram_account in instagram_accounts:
                    if not instagram_account.get("id"):
                        continue
                    conn.execute(
                        """
                        INSERT INTO fb_instagram_accounts(account_id, instagram_user_id, username, updated_at)
                        VALUES(?,?,?,?)
                        ON CONFLICT(account_id, instagram_user_id) DO UPDATE SET
                            username=excluded.username,
                            updated_at=excluded.updated_at
                        """,
                        (account_id, instagram_account["id"], instagram_account.get("username"), updated_at),
                    )
            except FacebookApiError:
                # Account discovery is optional: insights should still be saved when
                # the token cannot list connected Instagram profiles.
                pass

            conn.commit()
            result.status = "ok"
            result.message = (
                f"{result.campaigns} campaigns, {result.ads} ads, "
                f"{result.creatives} creatives, {result.insight_rows} insight rows"
            )
            result.message += f"; {_follow_sync_diagnostics(insights)}"
            result.message += totals_error
            if profile_name:
                result.message = f"@{profile_name}: {result.message}"
            _log_finish(conn, log_id, "ok", result.message)
        except FacebookApiError as exc:
            conn.rollback()
            result.status = "error"
            result.message = str(exc)
            _log_finish(conn, log_id, "error", result.message)
        except Exception as exc:
            conn.rollback()
            result.status = "error"
            result.message = f"Unexpected error: {exc}"
            _log_finish(conn, log_id, "error", result.message)
        finally:
            _release_sync_lock(account_id)
    return result


def sync_all_active_accounts(since: date, until: date) -> list[SyncResult]:
    with connect_db() as conn:
        account_ids = [
            row[0]
            for row in conn.execute("SELECT account_id FROM fb_ad_accounts WHERE is_active=1").fetchall()
        ]
    return [sync_ad_account(account_id, since, until, triggered_by="system") for account_id in account_ids]


def last_sync_for_account(account_id: str) -> Optional[dict]:
    with connect_db() as conn:
        row = conn.execute(
            """
            SELECT started_at, finished_at, status, message, triggered_by, period_start, period_end
            FROM fb_sync_log
            WHERE account_id=?
            ORDER BY started_at DESC
            LIMIT 1
            """,
            (account_id,),
        ).fetchone()
        return dict(row) if row else None
