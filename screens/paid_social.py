from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import streamlit as st

from core.auth import has_permission
from core.csv_import import dataframe_to_excel_bytes
from core.db import db_df
from core.growth import INPUT_COLUMNS, REGIONS, growth_report, growth_totals, reference_rows, save_growth_inputs, save_follower_snapshot, month_bounds
from core.i18n import tr
from core.style import hero
from integrations.growth_region_sync import region_options, region_preview, region_sources, sync_growth_region, today_istanbul
from core.ad_accounts import account_profile
from screens._shared import remember_month, remember_shared_accounts, shared_month


def manual_region_sync(user: dict, month: str) -> None:
    if not has_permission(user, "manage_fb_ads"):
        return
    st.markdown("### " + tr("Test a region now", "Проверить регион сейчас"))
    options = region_options()
    profile = st.selectbox(tr("Region to load", "Регион для загрузки"), sorted(options),
                           format_func=lambda p: f"{options[p].upper()} · @{p}", key="growth_sync_region")
    sources = region_sources(profile)
    st.caption(tr("Ad accounts included in this request:", "Кабинеты, которые будут загружены:"))
    for source in sources:
        scope = tr("whole dedicated cabinet", "весь кабинет региона") if account_profile(source.get("novakid_account"), source.get("label")) else f"[r:{options[profile]}]"
        st.write(f"{source.get('label') or source['account_id']} · {source['account_id']} · {scope}")
    if not any(account_profile(a.get("novakid_account"), a.get("label")) for a in sources):
        st.warning(tr("No dedicated Paid Social cabinet is configured for this region. Add it in Facebook Ads → Facebook Ad Accounts and assign its region.",
                      "Для региона не настроен отдельный кабинет Paid Social. Добавьте его в Facebook Ads → Рекламные аккаунты Facebook и выберите регион."))
    today = today_istanbul()
    yesterday = today - timedelta(days=1)
    mode = st.radio(tr("API test period", "Период проверки API"), ["day", "range", "month"],
                    format_func=lambda v: {"day": tr("One day", "Один день"), "range": tr("Date range", "Период"),
                                           "month": tr("Reporting month", "Отчётный месяц")}[v],
                    horizontal=True, key="growth_sync_period_mode")
    if mode == "day":
        since = until = st.date_input(tr("Day to check", "День для проверки"), value=yesterday, max_value=today, key="growth_sync_day")
    elif mode == "range":
        left, right = st.columns(2)
        since = left.date_input(tr("From", "С"), value=yesterday, max_value=today, key="growth_test_since")
        until = right.date_input(tr("To", "По"), value=yesterday, max_value=today, key="growth_test_until")
    else:
        since, until = month_bounds(month)
        until = min(until, today)
    st.caption(tr(
        f"Direct Meta API request for {since} – {until}, for this region across active ad accounts. No file upload needed. Today's data may still change. The preview shows each ad's category and partnership flag.",
        f"Прямой запрос к Meta API за {since} – {until}, по выбранному региону из активных рекламных кабинетов. Файл не нужен. Данные за сегодня ещё могут меняться. В предпросмотре будут категории каждого объявления и метка partnership."
    ))
    if st.button(tr("Check API and load region", "Проверить API и загрузить регион"), type="primary", key="growth_sync_now"):
        st.session_state.pop("growth_sync_preview", None)
        try:
            with st.spinner(tr("Loading region from Meta…", "Загружаю регион из Meta…")):
                result = sync_growth_region(month, profile, user, since=since, until=until)
            if result["ok"]:
                st.session_state["growth_sync_preview"] = result
                st.success(tr("Meta API connection succeeded. Region loaded; check the breakdown below.", "Соединение с Meta API успешно. Регион загружен; распределение показано ниже."))
            else:
                st.error(tr("Region sync did not finish. Retry after resolving the error.", "Загрузка региона не завершена. Повторите после устранения ошибки."))
            for message in result["messages"]:
                st.caption(message)
        except (ValueError, PermissionError) as exc:
            st.error(str(exc))
    preview = st.session_state.get("growth_sync_preview")
    if (preview and preview["month"] == month and preview["profile"] == profile
            and preview["since"] == since.isoformat() and preview["until"] == until.isoformat()):
        st.caption(f"@{profile} · {preview['since']} — {preview['until']}")
        st.info(tr("API preview for these dates only, not a replacement for monthly totals or manual inputs. Partnership rows outside SMM/BA are excluded from Paid Social.",
                   "Предпросмотр API только за указанные даты — он не заменяет месячные итоги и ручные значения. Partnership вне SMM/BA исключены из Paid Social."))
        summary, ads = region_preview(profile, preview["region_code"], preview["since"], preview["until"])
        st.dataframe(summary, hide_index=True, use_container_width=True)
        if ads.empty:
            st.info(tr("No ads found for this region and period.", "За этот период в регионе нет объявлений."))
        else:
            st.dataframe(ads[["ad_account_label", "account_id", "ad_id", "campaign_name", "ad_name", "category", "partnership", "followers", "spend", "cpf"]],
                         hide_index=True, use_container_width=True)


def follower_snapshots_editor(user: dict, accounts=None, months=None) -> None:
    """Store one cumulative follower-count snapshot per account and month."""
    st.markdown("### " + tr("Followers on the 1st", "Подписчики на 1-е число"))
    st.caption(tr("Enter the account's total follower count observed on the first day of each month. Monthly growth is calculated as the next snapshot minus the current snapshot.", "Укажите общее число подписчиков аккаунта на 1-е число каждого месяца. Прирост месяца считается как следующий снимок минус текущий."))
    rows = db_df("SELECT * FROM growth_monthly_inputs ORDER BY month DESC, account")
    if accounts is not None:
        rows = rows[rows["account"].isin(accounts)]
    if months is not None:
        rows = rows[rows["month"].isin(months)]
    snapshots = rows[rows["followers_on_first"].notna()] if "followers_on_first" in rows else rows.iloc[0:0]
    st.dataframe(snapshots[["account", "month", "followers_on_first", "updated_by", "updated_at"]], hide_index=True, use_container_width=True,
                 column_config={"account": tr("Account", "Аккаунт"), "month": tr("Snapshot month", "Месяц снимка"), "followers_on_first": tr("Total followers on the 1st", "Всего подписчиков на 1-е")})
    if has_permission(user, "edit_reports"):
        with st.form("new_follows_form"):
            account = st.selectbox(tr("Account", "Аккаунт"), sorted(set(accounts or REGIONS.values()) | set(rows["account"])))
            month = st.text_input(tr("Month (YYYY-MM)", "Месяц (ГГГГ-ММ)"), value=(sorted(months)[-1] if months is not None and len(months) else date.today().strftime("%Y-%m")))
            value = st.number_input(tr("Total followers on the 1st", "Всего подписчиков на 1-е"), min_value=0, step=1)
            save = st.form_submit_button(tr("Save snapshot", "Сохранить снимок"))
        if save:
            try:
                save_follower_snapshot(account, month, value, user)
                st.rerun()
            except ValueError as exc:
                st.error(str(exc))


def page_paid_social(user: dict) -> None:
    if not has_permission(user, "view_reports"):
        st.error(tr("Access denied", "Нет доступа"))
        return
    hero("Paid Social & Growth", tr("Monthly growth by region and budget", "Рост по месяцам, регионам и бюджетам"), ["SMM", "BA", "Paid Social", "Organic", "Mix"])
    st.caption(tr(
        "Monthly growth is the difference between follower snapshots on the first day of consecutive months. SMM = [c:smm] campaigns excluding a:ba; BA = a:ba campaigns. Partnership ads are excluded entirely, including their follows and spend. Other ads enter Paid Social. Mix = growth − SMM − BA − Paid Social − Organic.",
        "Месячный прирост — разница числа подписчиков на 1-е число двух соседних месяцев. SMM = кампании [c:smm] без a:ba; BA = кампании a:ba. Partnership-объявления полностью исключаются вместе с подписчиками и расходами. Остальные объявления попадают в Paid Social. Mix = прирост − SMM − BA − Paid Social − Organic."
    ))
    # Month and regions follow the choice made on any page and are shared back.
    current = shared_month(today_istanbul().strftime("%Y-%m"))
    st.session_state["growth_month"] = date.fromisoformat(current + "-01")
    month_date = st.date_input(
        tr("Reporting month", "Отчётный месяц"), key="growth_month",
        on_change=lambda: remember_month(st.session_state["growth_month"].strftime("%Y-%m")),
    )
    month = month_date.strftime("%Y-%m")
    manual_region_sync(user, month)
    result, saved = growth_report(month)
    region_choices = result["account"].tolist()
    st.session_state["growth_regions"] = [
        account for account in st.session_state.get("filter_accounts", []) if account in region_choices
    ]
    selected = st.multiselect(
        tr("Regions", "Регионы"), region_choices, key="growth_regions",
        on_change=remember_shared_accounts, args=("growth_regions", region_choices),
    )
    shown = result[result["account"].isin(selected)] if selected else result
    columns = ["account", "followers_start", "followers_end", "total_new_followers"]
    for prefix in ("smm", "ba", "paid_social"):
        columns += [prefix + "_followers", prefix + "_spend", prefix + "_cpf", prefix + "_share"]
    columns += ["organic_followers", "organic_share", "mix_followers", "mix_share", "source"]
    final = pd.concat([shown, growth_totals(shown)], ignore_index=True)[columns]
    if (shown["mix_followers"] < 0).any():
        st.warning(tr("Some channel counts exceed account new follows. Check attribution overlap and input values.", "В некоторых регионах сумма каналов превышает новые подписки аккаунта. Проверьте пересечения атрибуции и исходные значения."))
    config = {col: st.column_config.NumberColumn(col, format="%.2f%%") for col in columns if col.endswith("_share")}
    config.update({"followers_start": tr("Followers on month start", "Подписчики на начало"),
                   "followers_end": tr("Followers on next month start", "Подписчики на начало следующего месяца"),
                   "total_new_followers": tr("Monthly follower growth", "Прирост подписчиков за месяц")})
    config.update({col: st.column_config.NumberColumn(col, format="%.2f") for col in columns if col.endswith(("_spend", "_cpf"))})
    st.dataframe(final, hide_index=True, use_container_width=True, column_config=config)
    st.download_button("CSV", final.to_csv(index=False).encode("utf-8-sig"), "paid_social_growth.csv", "text/csv")
    st.download_button("Excel", dataframe_to_excel_bytes(final), "paid_social_growth.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    with st.expander(tr("Automatic SMM / BA / Paid Social values", "Автоматические значения SMM / BA / Paid Social")):
        st.dataframe(shown[["account", "smm_api_followers", "smm_api_spend", "ba_api_followers", "ba_api_spend", "paid_social_api_followers", "paid_social_api_spend"]], hide_index=True)
        if has_permission(user, "view_technical"):
            st.caption(tr("Full calendar-month Ads sync is required, for all regions or this region. Imported/manual values take precedence.", "Нужна синхронизация Ads за полный календарный месяц: всех регионов или выбранного региона. Импортированные и ручные значения имеют приоритет."))
    if has_permission(user, "edit_reports"):
        with st.expander(tr("Monthly inputs and corrections", "Месячные данные и корректировки")):
            inputs = pd.DataFrame({"account": result["account"], "month": month}).merge(saved.drop(columns="month"), on="account", how="left")
            st.caption(tr("Blank SMM/BA/Paid Social uses API; blank Organic uses Reports. Enter zero explicitly when a channel has no follows.", "Пустые SMM/BA/Paid Social берутся из API, Organic — из Reports. Если у канала нет подписок, укажите ноль явно."))
            editor_columns = ["account", "month", *INPUT_COLUMNS]
            editor_config = {col: st.column_config.NumberColumn(col, min_value=0, step=1 if "followers" in col else 0.01) for col in INPUT_COLUMNS}
            editor_config["total_new_followers"] = st.column_config.NumberColumn(tr("Imported monthly growth", "Импортированный месячный прирост"), disabled=True)
            editor_config["influencer_spend"] = None
            edited = st.data_editor(inputs[editor_columns], hide_index=True, use_container_width=True,
                disabled=["account", "month", "total_new_followers", "influencer_spend"], column_config=editor_config, key="growth_editor")
            if st.button(tr("Save monthly inputs", "Сохранить месячные данные")):
                try:
                    save_growth_inputs(edited, user)
                    st.rerun()
                except ValueError as exc:
                    st.error(str(exc))
        with st.expander(tr("Import targeting team's table", "Импорт таблицы таргетолога")):
            st.caption(tr("Export the 2026_IG sheet as CSV. Blank follower categories in rows with known totals become zero, as in the source formulas. Preview before saving. Existing account/month records are replaced; other months stay unchanged.", "Экспортируйте лист 2026_IG в CSV. При известном total пустые категории подписчиков становятся нулём, как в формулах источника. Перед сохранением показан предпросмотр. Строки с тем же аккаунтом и месяцем заменяются, остальные месяцы сохраняются."))
            upload = st.file_uploader("2026_IG CSV", type="csv")
            local = Path("data/reference_growth_2026_ig.csv")
            use_snapshot = local.exists() and st.checkbox(tr("Use supplied reference snapshot (16 Nov 2026)", "Использовать снимок предоставленной таблицы (16 ноября 2026)"))
            if upload is not None or use_snapshot:
                try:
                    imported = reference_rows(pd.read_csv(upload if upload is not None else local))
                    st.dataframe(imported, hide_index=True)
                    if st.button(tr("Import previewed rows", "Импортировать показанные строки")):
                        save_growth_inputs(imported, user, "2026_IG CSV; spend ≈ follows × rounded CPF")
                        st.rerun()
                except (ValueError, pd.errors.ParserError) as exc:
                    st.error(str(exc))
