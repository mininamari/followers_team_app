from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import streamlit as st

from core.ads_reporting import enrich_ads, ads_totals
from core.auth import has_permission
from core.ad_accounts import account_profile
from core.config import now_utc
from core.database import connect_db
from core.db import db_df
from core.i18n import tr
from core.style import hero
from screens._shared import ALL_ACCOUNTS, remember_date_range, remember_single_account, shared_date_range, shared_single_account
from integrations.ad_naming import profile_from_ad_names as _profile_from_ad_names
from integrations.ad_naming import region_profile_from_ad_names as _region_profile_from_ad_names
from integrations.facebook_ads_client import is_configured
from integrations.facebook_ads_sync import MAX_SYNC_DAYS, last_sync_for_account, sync_ad_account

FATIGUE_MIN_DAYS = 6
FATIGUE_DECLINE_RATIO = 0.7
MIN_ROWS_FOR_PERFORMANCE_FLAG = 4

PROFILE_REGION_DEFAULTS = {
    "novakid_mena": "arab",
    "novakid_czech": "cz",
    "novakid_de": "de",
    "novakidespana": "es",
    "novakid_france": "fr",
    "novakid_global": "global",
    "novakid_israel": "il",
    "novakiditalia": "it",
    "novakid_jp": "jp",
    "novakid_korea": "kr",
    "novakidpolska": "pl",
    "novakid_romania": "ro",
    "novakid_english": "school",
    "novakidturkiye": "tr",
}


def _sync_validation_error(configured: bool, period_error: str) -> str:
    """Return why sync cannot start while keeping the button responsive."""
    if not configured:
        return tr(
            "META_ACCESS_TOKEN is not configured in Railway.",
            "META_ACCESS_TOKEN не настроен в Railway.",
        )
    return period_error


def _instagram_profile_options(account_ids: list[str]) -> dict[str, str]:
    if not account_ids:
        return {}
    placeholders = ",".join(["?"] * len(account_ids))
    rows = db_df(
        f"""SELECT DISTINCT c.name AS campaign_name, a.name AS ad_name, ia.username
            FROM fb_campaigns c
            JOIN fb_ads a ON a.campaign_id = c.campaign_id
            LEFT JOIN fb_creatives cr ON cr.creative_id = (SELECT cc.creative_id FROM fb_creatives cc WHERE cc.ad_id=a.ad_id ORDER BY cc.updated_at DESC, cc.creative_id DESC LIMIT 1)
            LEFT JOIN fb_instagram_accounts ia
              ON ia.account_id = c.account_id
             AND ia.instagram_user_id = cr.instagram_user_id
            WHERE c.account_id IN ({placeholders})""",
        account_ids,
    )
    profiles: dict[str, str] = {}
    for _, row in rows.iterrows():
        naming_match = _region_profile_from_ad_names(row.get("campaign_name"), row.get("ad_name"))
        api_username = row.get("username")
        profile = (
            str(api_username).strip().lstrip("@").lower()
            if pd.notna(api_username) and str(api_username).strip()
            else naming_match[1] if naming_match else None
        )
        region_code = naming_match[0] if naming_match else PROFILE_REGION_DEFAULTS.get(profile or "")
        if profile and region_code:
            profiles[profile] = region_code
    return dict(sorted(profiles.items()))


def _save_ad_account(account_id: str, label: str, is_active: bool, novakid_account: str | None = None) -> None:
    with connect_db() as conn:
        conn.execute(
            """
            INSERT INTO fb_ad_accounts(account_id, label, novakid_account, is_active, created_at)
            VALUES(?,?,?,?,?)
            ON CONFLICT(account_id) DO UPDATE SET
                label=excluded.label,
                novakid_account=excluded.novakid_account,
                is_active=excluded.is_active
            """,
            (account_id, label, novakid_account, int(is_active), now_utc()),
        )
        conn.commit()


def _save_creative_tags(df: pd.DataFrame) -> None:
    with connect_db() as conn:
        for _, row in df.iterrows():
            conn.execute(
                "UPDATE fb_creatives SET tags=? WHERE creative_id=?",
                (row["tags"] if pd.notna(row["tags"]) and str(row["tags"]).strip() else None, row["creative_id"]),
            )
        conn.commit()


def _ads_overview_df(
    account_ids: list[str], since: date, until: date, instagram_profile: str | None = None
) -> pd.DataFrame:
    if not account_ids:
        return pd.DataFrame()
    placeholders = ",".join(["?"] * len(account_ids))
    query = f"""
        SELECT
            c.account_id,
            aa.label AS ad_account_label, aa.novakid_account AS mapped_profile,
            c.campaign_id,
            c.name AS campaign_name,
            c.objective,
            c.status AS campaign_status,
            a.ad_id,
            a.name AS ad_name,
            a.status AS ad_status,
            a.created_time, a.instagram_permalink_url, a.preview_shareable_link, a.link_error,
            cr.effective_instagram_media_id,
            cr.creative_id,
            cr.title,
            cr.thumbnail_url,
            cr.tags,
            cr.instagram_user_id,
            ia.username AS instagram_username,
            COALESCE(SUM(i.spend), 0) AS spend,
            COALESCE(SUM(i.impressions), 0) AS impressions,
            COALESCE(SUM(i.reach), 0) AS reach,
            COALESCE(SUM(i.clicks), 0) AS clicks,
            COALESCE(SUM(i.instagram_followers), 0) AS followers,
            CASE
                WHEN COALESCE(SUM(i.instagram_followers), 0) > 0
                THEN COALESCE(SUM(i.spend), 0) / SUM(i.instagram_followers)
                ELSE NULL
            END AS cpf
        FROM fb_campaigns c
        LEFT JOIN fb_ad_accounts aa ON aa.account_id=c.account_id
        JOIN fb_ads a ON a.campaign_id = c.campaign_id
        LEFT JOIN fb_creatives cr ON cr.creative_id = (SELECT cc.creative_id FROM fb_creatives cc WHERE cc.ad_id=a.ad_id ORDER BY cc.updated_at DESC, cc.creative_id DESC LIMIT 1)
        LEFT JOIN fb_instagram_accounts ia
            ON ia.account_id = c.account_id
           AND ia.instagram_user_id = cr.instagram_user_id
        LEFT JOIN fb_insights i ON i.ad_id = a.ad_id
        WHERE c.account_id IN ({placeholders})
          AND i.date_start >= ?
          AND i.date_stop <= ?
        GROUP BY
            c.account_id,
            aa.label, aa.novakid_account,
            c.campaign_id,
            c.name,
            c.objective,
            c.status,
            a.ad_id,
            a.name,
            a.status,
            a.created_time, a.instagram_permalink_url, a.preview_shareable_link, a.link_error,
            cr.effective_instagram_media_id,
            cr.creative_id,
            cr.title,
            cr.thumbnail_url,
            cr.tags,
            cr.instagram_user_id,
            ia.username
        ORDER BY spend DESC
    """
    result = db_df(query, [*account_ids, since.isoformat(), until.isoformat()])
    if result.empty:
        return result

    def resolve_profile(row: pd.Series) -> str | None:
        dedicated = account_profile(row.get("mapped_profile"), row.get("ad_account_label"))
        if dedicated:
            return dedicated
        api_username = row.get("instagram_username")
        if pd.notna(api_username) and str(api_username).strip():
            return str(api_username).strip().lstrip("@").lower()
        return _profile_from_ad_names(row.get("campaign_name"), row.get("ad_name"))

    result["instagram_username"] = result.apply(resolve_profile, axis=1)
    if instagram_profile:
        result = result[result["instagram_username"] == instagram_profile]
    return result


def _fatigued_ad_ids(ad_ids: list[str], since: date, until: date) -> set[str]:
    """Ads whose daily reach dropped off in the second half of their history.

    Mirrors the "creative fatigue" idea from Alison.ai's dashboard: a creative that
    used to reach people well but is tailing off, even if it's still spending.
    """
    if not ad_ids:
        return set()
    placeholders = ",".join(["?"] * len(ad_ids))
    daily = db_df(
        f"""SELECT ad_id, date_start, reach FROM fb_insights
            WHERE ad_id IN ({placeholders}) AND date_start >= ? AND date_stop <= ?
            ORDER BY ad_id, date_start""",
        [*ad_ids, since.isoformat(), until.isoformat()],
    )
    if daily.empty:
        return set()
    fatigued: set[str] = set()
    for ad_id, group in daily.groupby("ad_id"):
        reach = group["reach"].tolist()
        if len(reach) < FATIGUE_MIN_DAYS:
            continue
        midpoint = len(reach) // 2
        early_avg = sum(reach[:midpoint]) / midpoint
        recent_avg = sum(reach[midpoint:]) / (len(reach) - midpoint)
        if early_avg > 0 and recent_avg < early_avg * FATIGUE_DECLINE_RATIO:
            fatigued.add(ad_id)
    return fatigued


def _add_performance_flags(df: pd.DataFrame, since: date, until: date) -> pd.DataFrame:
    if df.empty:
        df["ctr"] = None
        df["fatigue"] = ""
        df["performance_flag"] = ""
        return df

    df = df.copy()
    df["ctr"] = df.apply(
        lambda r: round(r["clicks"] / r["impressions"] * 100, 2) if r["impressions"] else None,
        axis=1,
    )

    fatigued = _fatigued_ad_ids(df["ad_id"].dropna().unique().tolist(), since, until)
    df["fatigue"] = df["ad_id"].apply(lambda ad_id: "📉 Fatigue" if ad_id in fatigued else "")

    if len(df) >= MIN_ROWS_FOR_PERFORMANCE_FLAG and df["ctr"].notna().any():
        spend_threshold = df["spend"].quantile(0.75)
        ctr_threshold = df["ctr"].quantile(0.25)

        def _flag(row: pd.Series) -> str:
            if row["spend"] >= spend_threshold and pd.notna(row["ctr"]) and row["ctr"] <= ctr_threshold:
                return "⚠️ High spend, low CTR"
            return ""

        df["performance_flag"] = df.apply(_flag, axis=1)
    else:
        df["performance_flag"] = ""
    return df


def _render_account_totals(account_ids: list[str], since: date, until: date, scope: str, technical: bool = False) -> None:
    st.markdown("### " + tr("Ad account totals (API)", "Итоги рекламного кабинета (API)"))
    totals = db_df("SELECT * FROM fb_period_totals WHERE period_start=? AND period_end=? AND region_code=?", [since.isoformat(), until.isoformat(), scope])
    totals = totals[totals["account_id"].isin(account_ids)]
    st.caption(tr("Exact synced period and region. Campaign search, BA and Top filters do not affect these account totals. Reach is deduplicated by Meta within each account.", "Точный период и регион синхронизации. Поиск, BA и Top не изменяют итоги кабинета. Meta устраняет повторы охвата внутри каждого кабинета."))
    if totals.empty:
        st.info(
            tr("Sync this exact period to load account totals.", "Синхронизируйте этот период для загрузки итогов кабинета.")
            if technical else
            tr("No account totals for this exact period yet.", "Итогов кабинета за этот точный период пока нет.")
        )
    else:
        totals["cpf"] = totals["spend"] / totals["followers"].replace(0, float("nan"))
        columns = ["account_id", "currency", "spend", "impressions", "reach", "clicks", "followers", "cpf"]
        st.dataframe(totals[columns + (["updated_at"] if technical else [])], hide_index=True, use_container_width=True)


def page_facebook_ads(user: dict) -> None:
    if not has_permission(user, "view_fb_ads"):
        st.error(tr("You do not have permission to view Facebook Ads.", "У вас нет прав для просмотра Facebook Ads."))
        return

    hero(
        "Facebook Ads",
        tr(
            "Campaigns, ads, creatives, and performance from the Facebook Marketing API.",
            "Кампании, объявления, креативы и показатели из Facebook Marketing API.",
        ),
        ["Campaigns", "Creatives", "Spend", "API data"],
    )

    technical = has_permission(user, "view_technical")
    if technical and not is_configured():
        st.warning(
            tr(
                "META_ACCESS_TOKEN is not configured. Sync is unavailable until a Facebook Marketing API system user token is created in Business Manager and added to environment variables.",
                "META_ACCESS_TOKEN не настроен. Синхронизация недоступна, пока не будет создан "
                "системный токен Facebook Marketing API (System User token в Business Manager) "
                "и добавлен в переменные окружения.",
            )
        )

    can_manage = has_permission(user, "manage_fb_ads")
    if technical:
        with st.expander(tr("Automatic Ads updates", "Автоматическое обновление рекламы")):
            import os
            st.caption(tr("Every Friday and the 1st of each month", "Каждую пятницу и 1-го числа каждого месяца")
                       + f" · {int(os.getenv('ADS_SYNC_HOUR', '3')):02d}:00 · {os.getenv('ADS_SYNC_TIMEZONE', 'Europe/Istanbul')}")
            runs = db_df("SELECT * FROM scheduled_sync_runs ORDER BY scheduled_for DESC LIMIT 8")
            if runs.empty:
                st.info(tr("No worker runs recorded. Start the server with python scripts/run_app.py.", "Запусков ещё нет. Сервер должен запускаться командой python scripts/run_app.py."))
            else:
                st.dataframe(runs, hide_index=True, use_container_width=True)

    if can_manage:
        with st.expander(tr("Facebook Ad Accounts", "Рекламные аккаунты Facebook"), expanded=False):
            accounts_df = db_df("SELECT * FROM fb_ad_accounts ORDER BY label")
            if not accounts_df.empty:
                st.dataframe(
                    accounts_df[["account_id", "label", "novakid_account", "is_active", "created_at"]],
                    use_container_width=True,
                    hide_index=True,
                )
            labels = dict(zip(accounts_df["account_id"], accounts_df["label"]))
            edit_id = st.selectbox(tr("Configure cabinet", "Настроить кабинет"), [None, *labels],
                                  format_func=lambda v: f"{labels[v] or v} · {v}" if v else tr("Add cabinet", "Добавить кабинет"))
            existing = accounts_df[accounts_df["account_id"] == edit_id].iloc[0].to_dict() if edit_id else {}
            existing_profile = account_profile(existing.get("novakid_account"), existing.get("label"))
            profile_choices = [None, *sorted(set(PROFILE_REGION_DEFAULTS) | ({existing_profile} if existing_profile else set()))]
            with st.form("fb_account_mapping"):
                st.caption(
                    tr(
                        "Add the Meta ad account once. Ads for all Instagram accounts inside it will be synchronized together.",
                        "Добавьте рекламный кабинет Meta один раз. Объявления всех Instagram-аккаунтов внутри него синхронизируются вместе.",
                    )
                )
                account_id = st.text_input(tr("Ad account ID", "ID рекламного аккаунта"), value=edit_id or "", placeholder="act_1234567890")
                label = st.text_input(tr("Label", "Название"), value=existing.get("label") or "", placeholder=tr("Main Meta ad account", "Основной кабинет Meta"))
                mapped_profile = st.selectbox(tr("Dedicated region (Paid Social cabinet)", "Регион отдельного кабинета (Paid Social)"),
                    profile_choices, index=profile_choices.index(existing_profile),
                    format_func=lambda p: f"@{p}" if p else tr("Shared cabinet — campaign tags", "Общий кабинет — по меткам кампаний"))
                st.caption(tr("A dedicated cabinet is loaded in full for its region, even without campaign tags. Novakid Israel is recognized as IL by its exact label.",
                              "Отдельный кабинет загружается целиком для своего региона, даже без меток кампаний. Novakid Israel распознаётся как IL по точному названию."))
                is_active = st.checkbox(tr("Active", "Активен"), value=bool(existing.get("is_active", True)))
                submitted = st.form_submit_button(tr("Save", "Сохранить"), use_container_width=True)
            if submitted:
                if not account_id.strip().startswith("act_"):
                    st.error(tr("Ad account ID must start with act_.", "ID рекламного аккаунта должен начинаться с act_."))
                else:
                    _save_ad_account(account_id.strip(), label.strip(), is_active, mapped_profile)
                    st.success(tr("Saved.", "Сохранено."))
                    st.rerun()

    accounts_df = db_df("SELECT * FROM fb_ad_accounts WHERE is_active=1 ORDER BY label")
    if accounts_df.empty:
        st.info(
            tr("Add a Facebook ad account to start syncing.", "Добавьте рекламный аккаунт Facebook, чтобы начать синхронизацию.")
            if can_manage else tr("No ad accounts are configured yet.", "Рекламные кабинеты пока не настроены.")
        )
        return

    st.markdown("### " + tr("Period And Region", "Период и регион"))
    period_col1, period_col2 = st.columns(2)
    default_until = date.today()
    default_since = default_until - timedelta(days=29)
    # Follow the period chosen on any page; a change here is shared back.
    st.session_state["fb_ads_since"], st.session_state["fb_ads_until"] = shared_date_range(
        default_since, default_until, max_until=date.today(),
    )

    def _remember_period(changed: str) -> None:
        since_value, until_value = st.session_state["fb_ads_since"], st.session_state["fb_ads_until"]
        if since_value > until_value:
            # Moving one end past the other drags the other end along.
            since_value, until_value = (since_value, since_value) if changed == "since" else (until_value, until_value)
        remember_date_range(since_value, until_value)

    since = period_col1.date_input(tr("From", "С"), key="fb_ads_since", on_change=_remember_period, args=("since",))
    until = period_col2.date_input(tr("To", "По"), key="fb_ads_until", on_change=_remember_period, args=("until",))

    period_error = ""
    if since > until:
        period_error = tr("The start date must not be later than the end date.", "Дата начала не может быть позже даты окончания.")
    elif until > date.today():
        period_error = tr("The end date cannot be in the future.", "Дата окончания не может быть в будущем.")
    elif (until - since).days + 1 > MAX_SYNC_DAYS:
        period_error = tr(
            f"Select no more than {MAX_SYNC_DAYS} days.",
            f"Выберите период не более {MAX_SYNC_DAYS} дней.",
        )
    if period_error:
        st.error(period_error)

    account_ids = accounts_df["account_id"].tolist()
    instagram_profile_regions = _instagram_profile_options(account_ids)
    # A sentinel instead of None: a None selectbox value renders as "no choice".
    region_options: dict[str, str] = {
        ALL_ACCOUNTS: tr("All Instagram accounts", "Все Instagram-аккаунты"),
        **{profile: f"@{profile}" for profile in instagram_profile_regions},
    }
    st.session_state["fb_ads_instagram_account"] = shared_single_account(list(instagram_profile_regions)) or ALL_ACCOUNTS
    selected_instagram_profile = st.selectbox(
        tr("Instagram account / region", "Instagram-аккаунт / регион"),
        options=list(region_options),
        format_func=lambda value: region_options[value],
        key="fb_ads_instagram_account",
        on_change=lambda: remember_single_account(
            None if st.session_state["fb_ads_instagram_account"] == ALL_ACCOUNTS else st.session_state["fb_ads_instagram_account"]
        ),
    )
    if selected_instagram_profile == ALL_ACCOUNTS:
        selected_instagram_profile = None
    if technical and selected_instagram_profile:
        selected_region_code = instagram_profile_regions[selected_instagram_profile]
        st.caption(
            tr(
                f"Sync scope: only @{selected_instagram_profile} campaigns marked [r:{selected_region_code}].",
                f"Объём синхронизации: только кампании @{selected_instagram_profile} с меткой [r:{selected_region_code}].",
            )
        )
    if technical and not instagram_profile_regions:
        st.caption(
            tr(
                "Run the first sync for the selected period to discover Instagram accounts connected to this ad account.",
                "Запустите первую синхронизацию за выбранный период, чтобы определить Instagram-аккаунты, подключённые к кабинету.",
            )
        )

    if can_manage:
        st.markdown("### " + tr("Sync", "Синхронизация"))
        for _, row in accounts_df.iterrows():
            dedicated_profile = account_profile(row.get("novakid_account"), row.get("label"))
            if selected_instagram_profile and dedicated_profile and dedicated_profile != selected_instagram_profile:
                continue
            col1, col2 = st.columns([3, 1])
            last_sync = last_sync_for_account(row["account_id"])
            status_text = (
                tr("not synced yet", "ещё не синхронизировано") if not last_sync else f"{last_sync['status']} — {last_sync['started_at']}"
            )
            if last_sync and last_sync.get("triggered_by"):
                status_text += f" — {tr('started by', 'запустил(а)')}: {last_sync['triggered_by']}"
            col1.write(f"**{row['label'] or row['account_id']}** ({row['account_id']}) — {status_text}")
            if last_sync and last_sync.get("message"):
                col1.caption(last_sync["message"])
            sync_validation_error = _sync_validation_error(is_configured(), period_error)
            sync_clicked = col2.button(
                "Sync now",
                key=f"sync_{row['account_id']}",
                help=sync_validation_error or tr("Start synchronization", "Запустить синхронизацию"),
                use_container_width=True,
            )
            if sync_clicked and sync_validation_error:
                st.error(sync_validation_error)
            elif sync_clicked:
                with st.spinner(tr("Syncing...", "Синхронизация...")):
                    selected_region_code = None if dedicated_profile else instagram_profile_regions.get(selected_instagram_profile)
                    result = sync_ad_account(
                        row["account_id"],
                        since,
                        until,
                        triggered_by=user["username"],
                        region_code=selected_region_code,
                        profile_name=selected_instagram_profile,
                    )
                if result.status == "ok":
                    st.success(result.message)
                elif result.status == "skipped":
                    st.warning(result.message)
                else:
                    st.error(result.message)
                st.rerun()

    st.markdown("### " + tr("Campaigns And Ads", "Кампании и объявления"))
    overview = _ads_overview_df(account_ids, since, until, selected_instagram_profile)
    if overview.empty:
        st.info(
            tr("No ad rows for this period. Run sync above if needed.", "Нет строк объявлений за этот период. При необходимости запустите синхронизацию.")
            if can_manage else
            tr("No ad rows for this period yet.", "За этот период пока нет строк объявлений.")
        )
        _render_account_totals(account_ids, since, until, instagram_profile_regions.get(selected_instagram_profile, ""), technical)
        return

    overview = enrich_ads(overview, since.isoformat(), until.isoformat())
    search_col, budget_col = st.columns([2, 1])
    search = search_col.text_input(tr("Search campaigns", "Поиск по названиям кампаний"))
    budget = budget_col.selectbox(tr("Budget", "Бюджет"), ["All", "BA", "Non-BA"])
    if search:
        overview = overview[overview["campaign_name"].fillna("").str.contains(search, case=False, regex=False)]
    if budget != "All":
        overview = overview[overview["budget"] == budget]
    st.caption(tr(
        "CPF Ads = spend / Ads follows. CPF Meta (post) = spend of all linked ads / Business Suite post follows for the exact same period; this includes organic follows. Followers paid (manual) = the post's manual correction from Reports; without one it equals the API value. Shared post values must not be added across ads. BA uses the a:ba campaign tag.",
        "CPF Ads = расходы / подписки Ads. CPF Meta (пост) = расходы всех связанных объявлений / подписки поста Business Suite за тот же период, включая органические. Подписчики paid (ручн.) = ручная корректировка поста из Reports; без неё совпадает со значением API. Значения одного поста не суммируются по объявлениям. BA определяется по метке a:ba в кампании."
    ))
    overview = _add_performance_flags(overview, since, until)
    overview_full = overview

    sort_options = {
        "Spend": "spend",
        "Reach": "reach",
        "CTR": "ctr",
        "Followers": "followers",
        tr("CPF (lower is better)", "CPF (ниже — лучше)"): "cpf",
    }
    filter_col, sort_col = st.columns([2, 1])
    view_filter = filter_col.radio(
        tr("Show", "Показать"),
        [tr("All", "Все"), "Top followers", "Best CPF", "Top spend", "Fatigue", "High spend / low CTR"],
        horizontal=True,
    )
    sort_label = sort_col.selectbox(tr("Sort by", "Сортировать по"), list(sort_options.keys()))

    if view_filter == "Top followers":
        overview = overview.sort_values("followers", ascending=False).head(10)
    elif view_filter == "Best CPF":
        overview = overview[overview["followers"] > 0].sort_values("cpf").head(10)
    elif view_filter == "Top spend":
        overview = overview.sort_values("spend", ascending=False).head(10)
    elif view_filter == "Fatigue":
        overview = overview[overview["fatigue"] != ""]
    elif view_filter == "High spend / low CTR":
        overview = overview[overview["performance_flag"] != ""]

    sort_key = {"Top followers": "followers", "Best CPF": "cpf", "Top spend": "spend"}.get(view_filter, sort_options[sort_label])
    overview = overview.sort_values(sort_key, ascending=(sort_key == "cpf"), na_position="last")

    if overview.empty:
        st.info(tr("No ads match the selected filter.", "Нет объявлений под выбранный фильтр."))
    else:
        display_cols = [
            "instagram_username", "campaign_name", "ad_name", "budget", "created_time", "ad_status", "instagram_permalink_url", "preview_shareable_link", "thumbnail_url", "spend", "impressions",
            "reach", "clicks", "ctr", "meta_followers", "cpf_meta", "followers", "cpf", "paid_followers", "cpf_paid",
            "fatigue", "performance_flag", "tags",
        ]
        displayed = pd.concat([overview[display_cols], pd.DataFrame([ads_totals(overview)])], ignore_index=True)
        selection = st.dataframe(
            displayed,
            on_select="rerun", selection_mode="single-row", key="ads_selected_row",
            use_container_width=True,
            hide_index=True,
            column_config={
                "instagram_username": tr("Instagram / region", "Instagram / регион"),
                "campaign_name": tr("Campaign", "Кампания"),
                "ad_name": tr("Ad", "Объявление"),
                "ad_status": tr("Status", "Статус"),
                "created_time": tr("Created", "Создано"),
                "reach": tr("Sum of daily reach", "Сумма дневного охвата"),
                "instagram_permalink_url": st.column_config.LinkColumn("Instagram", display_text="Instagram ↗"),
                "preview_shareable_link": st.column_config.LinkColumn("Facebook preview", display_text="Preview ↗"),
                "meta_followers": "Followers Meta (post)",
                "cpf_meta": st.column_config.NumberColumn("CPF Meta (post)", format="%.2f"),
                "thumbnail_url": st.column_config.ImageColumn("Creative"),
                "spend": st.column_config.NumberColumn("Spend, USD", format="$%.2f"),
                "ctr": st.column_config.NumberColumn("CTR, %", format="%.2f%%"),
                "followers": st.column_config.NumberColumn(tr("Followers (API)", "Подписчики (API)"), format="%.0f"),
                "cpf": st.column_config.NumberColumn("CPF (API), USD", format="$%.2f"),
                "paid_followers": st.column_config.NumberColumn(
                    tr("Followers paid (manual)", "Подписчики paid (ручн.)"), format="%.0f",
                ),
                "cpf_paid": st.column_config.NumberColumn(tr("CPF paid (manual), USD", "CPF paid (ручн.), USD"), format="$%.2f"),
                "fatigue": "",
                "performance_flag": "",
                "tags": tr("Tags", "Теги"),
            },
        )

        selected = selection.selection.rows
        if selected and selected[0] < len(overview):
            ad = overview.iloc[selected[0]]
            with st.container(border=True):
                st.subheader(str(ad["ad_name"]))
                st.write(str(ad["campaign_name"]))
                st.caption(f"Ad ID: {ad['ad_id']} · {ad['created_time'] or '—'}")
                for field, label in (("instagram_permalink_url", "Instagram ↗"), ("preview_shareable_link", "Facebook preview ↗")):
                    if pd.notna(ad[field]) and str(ad[field]).startswith("https://"):
                        st.link_button(label, ad[field])
                if technical and ad.get("link_error"):
                    st.caption(str(ad["link_error"]))
                st.line_chart(db_df("SELECT date_start, spend, instagram_followers FROM fb_insights WHERE ad_id=? AND date_start>=? AND date_stop<=? ORDER BY date_start", [ad["ad_id"], since.isoformat(), until.isoformat()]).set_index("date_start"))

    _render_account_totals(account_ids, since, until, instagram_profile_regions.get(selected_instagram_profile, ""), technical)

    st.markdown("### " + tr("Creative Tags", "Теги креативов"))
    st.caption(
        tr(
            "Free-form tags, for example carousel, UGC, testimonial, will help select the best creatives for a targeting presentation later.",
            "Свободные теги (например: carousel, UGC, testimonial) — пригодятся позже для отбора "
            "лучших креативов в презентацию для таргетолога.",
        )
    )
    taggable = (
        overview_full[overview_full["creative_id"].notna()][["creative_id", "ad_name", "title", "tags"]]
        .drop_duplicates("creative_id")
    )
    if taggable.empty:
        st.info(tr("No creatives linked to ads yet.", "Пока нет креативов с привязкой к объявлению."))
    else:
        edited_tags = st.data_editor(
            taggable,
            use_container_width=True,
            hide_index=True,
            disabled=["creative_id", "ad_name", "title"],
            column_config={
                "creative_id": None,
                "ad_name": tr("Ad", "Объявление"),
                "title": tr("Creative title", "Заголовок креатива"),
                "tags": st.column_config.TextColumn(tr("Tags", "Теги"), help=tr("Comma separated", "Через запятую")),
            },
            key="fb_creative_tags_editor",
        )
        if st.button(tr("Save tags", "Сохранить теги"), use_container_width=True):
            _save_creative_tags(edited_tags)
            st.success(tr("Tags saved.", "Теги сохранены."))
            st.rerun()
