"""Sync Fridays and the first of each month at 03:00 Europe/Istanbul."""
from __future__ import annotations

import argparse
import logging
import os
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from core.config import now_utc
from core.database import connect_db
from core.csv_import import recalc_final
from integrations.ads_paid_followers import _paid_source_ad_account_ids, _store_paid_from_synced_ads
from integrations.facebook_ads_client import is_configured
from integrations.facebook_ads_sync import sync_ad_account
from integrations.instagram_sync import discover_accounts

log = logging.getLogger(__name__)


def latest_due(now: datetime, tz: str = "Europe/Istanbul", hour: int = 3) -> datetime:
    """Latest due weekly/monthly slot; coincident schedules share one run."""
    local = now.astimezone(ZoneInfo(tz))
    slot = (local - timedelta(days=(local.weekday() - 4) % 7)).replace(hour=hour, minute=0, second=0, microsecond=0)
    if slot > local:
        slot -= timedelta(days=7)
    monthly_slot = local.replace(day=1, hour=hour, minute=0, second=0, microsecond=0)
    if monthly_slot > local:
        monthly_slot = (monthly_slot - timedelta(days=1)).replace(day=1)
    return max(slot, monthly_slot)


def claim_run(slot: str, now: datetime) -> bool:
    stamp = now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    stale = (now - timedelta(hours=12)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    retry = (now - timedelta(hours=1)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with connect_db() as conn:
        cursor = conn.execute("""INSERT INTO scheduled_sync_runs(scheduled_for,started_at,status)
            VALUES(?,?,'running') ON CONFLICT(scheduled_for) DO UPDATE SET
            started_at=excluded.started_at,finished_at=NULL,status='running',message=NULL
            WHERE (scheduled_sync_runs.status='error' AND scheduled_sync_runs.finished_at<?)
               OR (scheduled_sync_runs.status='running' AND scheduled_sync_runs.started_at<?)
            RETURNING scheduled_for""", (slot, stamp, retry, stale))
        claimed = cursor.fetchone() is not None
        conn.commit()
    return claimed


def capture_monthly_follower_snapshots(month: str) -> int:
    """Refresh Instagram account totals and preserve their first-of-month values."""
    accounts = discover_accounts()
    rows = []
    for account in accounts:
        username = str(account.get("username") or "").strip().lstrip("@").lower()
        followers = account.get("followers_count")
        if username and followers is not None:
            rows.append((username, month, int(followers), "automatic first-day snapshot", "scheduled_ads_sync", now_utc()))
    if not rows:
        raise RuntimeError("Instagram API returned no follower counts for the monthly snapshot")
    with connect_db() as conn:
        conn.executemany("""INSERT INTO growth_monthly_inputs
            (account,month,followers_on_first,source,updated_by,updated_at)
            VALUES(?,?,?,?,?,?)
            ON CONFLICT(account,month) DO UPDATE SET
            followers_on_first=excluded.followers_on_first,
            source=excluded.source,updated_by=excluded.updated_by,updated_at=excluded.updated_at""", rows)
        conn.commit()
    return len(rows)


def refresh_recent_periods(today: date, snapshot_month: str | None = None) -> str:
    """Refresh previous full month and current month through yesterday, then reports."""
    snapshot_message = ""
    if snapshot_month:
        snapshot_count = capture_monthly_follower_snapshots(snapshot_month)
        snapshot_message = f"; saved {snapshot_count} follower snapshots for {snapshot_month}"
    end = today - timedelta(days=1)
    previous_end = today.replace(day=1) - timedelta(days=1)
    start = previous_end.replace(day=1)
    windows = [(start, previous_end)]
    if end >= today.replace(day=1):
        windows.append((today.replace(day=1), end))
    with connect_db() as conn:
        ids = [r[0] for r in conn.execute("SELECT account_id FROM fb_ad_accounts WHERE is_active=1")]
    if not ids:
        raise RuntimeError("No active ad accounts configured")
    for since, until in windows:
        for account_id in ids:
            result = sync_ad_account(account_id, since, until, triggered_by="scheduled_ads_sync", enforce_cooldown=False)
            if result.status != "ok":
                raise RuntimeError(f"{account_id}: {result.message}")
    # Rebuild only periods fully inside the successfully refreshed window.
    # SMM paid comes from shared cabinets only; regional cabinets belong to Paid Social.
    paid_ids = _paid_source_ad_account_ids()
    with connect_db() as conn:
        periods = conn.execute("""SELECT DISTINCT period_start,period_end FROM meta_publications
            WHERE period_start>=? AND period_end<=?""", (start.isoformat(), end.isoformat())).fetchall()
    for since, until in periods:
        with connect_db() as conn:
            accounts = {r[0] for r in conn.execute("SELECT DISTINCT account FROM meta_publications WHERE period_start=? AND period_end=?", (since, until))}
        saved, messages = _store_paid_from_synced_ads(since, until, accounts, "scheduled_ads_sync", paid_ids, allow_empty=True)
        if not saved:
            raise RuntimeError("; ".join(messages))
        for account in accounts:
            recalc_final(account, since, until)
    return f"Refreshed {len(ids)} ad accounts, {start}–{end}; recalculated {len(periods)} report periods{snapshot_message}."


def run_due(now: datetime | None = None) -> bool:
    if not is_configured() or os.getenv("ADS_WEEKLY_SYNC_ENABLED", "true").lower() != "true":
        return False
    now = now or datetime.now(timezone.utc)
    tz = os.getenv("ADS_SYNC_TIMEZONE", "Europe/Istanbul")
    hour = int(os.getenv("ADS_SYNC_HOUR", "3"))
    due = latest_due(now, tz, hour)
    slot = due.isoformat()
    if not claim_run(slot, now):
        return False
    try:
        snapshot_month = due.strftime("%Y-%m") if due.day == 1 else None
        message = refresh_recent_periods(now.astimezone(ZoneInfo(tz)).date(), snapshot_month=snapshot_month)
        status = "ok"
    except Exception as exc:
        status, message = "error", str(exc)
        log.exception("Scheduled Ads sync failed")
    with connect_db() as conn:
        conn.execute("UPDATE scheduled_sync_runs SET finished_at=?,status=?,message=? WHERE scheduled_for=?", (now_utc(), status, message, slot))
        conn.commit()
    return status == "ok"


def main() -> None:
    from core.db import init_db
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    init_db()
    if not args.worker:
        run_due()
        return
    while True:
        try:
            run_due()
        except Exception:
            log.exception("Scheduler tick failed")
        time.sleep(60)


if __name__ == "__main__":
    main()
