from __future__ import annotations

from datetime import timedelta

import pandas as pd
import streamlit as st

from core.auth import has_permission
from core.i18n import tr
from integrations.ads_diagnostics import list_accessible_cabinets, inspect_cabinet
from integrations.facebook_ads_client import FacebookApiError
from integrations.growth_region_sync import today_istanbul


def cabinet_diagnostics(user: dict) -> None:
    if not has_permission(user, "manage_fb_ads"):
        return
    key = f"cabinet_diagnostics_{user['username']}"
    st.markdown("### " + tr("Temporary check: Meta ad accounts", "Временная проверка: рекламные кабинеты Meta"))
    st.caption(tr("Lists cabinets accessible to the application's Meta token, including those not registered here. Reads raw API data without region/category filters and does not save it to reports.",
                  "Показывает кабинеты, доступные токену Meta приложения, включая ещё не добавленные в программу. Читает исходные данные API без фильтров региона и категорий; в отчёты они не записываются."))
    if st.button(tr("Show accessible cabinets", "Показать доступные кабинеты"), key=key+"_list"):
        st.session_state.pop(key+"_accounts", None)
        st.session_state.pop(key+"_result", None)
        try:
            with st.spinner(tr("Checking Meta access…", "Проверяю доступ Meta…")):
                st.session_state[key+"_accounts"] = list_accessible_cabinets(user)
        except (FacebookApiError, ValueError) as exc:
            st.error(str(exc))
    accounts = st.session_state.get(key+"_accounts")
    if accounts is None:
        return
    if not accounts:
        st.warning(tr("Meta returned no accessible cabinets for this token. Check the system user's assigned ad accounts.",
                      "Meta не вернула доступных кабинетов для этого токена. Проверьте назначение рекламных кабинетов системному пользователю."))
        return
    st.dataframe(pd.DataFrame(accounts), hide_index=True, use_container_width=True,
                 column_config={"id": "Ad account ID", "name": tr("Cabinet name", "Название кабинета"), "currency": tr("Currency", "Валюта"), "account_status": tr("Meta status code", "Код статуса Meta")})
    by_id = {a["id"]: a for a in accounts}
    account_id = st.selectbox(tr("Cabinet to inspect", "Кабинет для проверки"), list(by_id),
                              format_func=lambda value: f"{by_id[value].get('name') or value} · {value}", key=key+"_account")
    today = today_istanbul()
    left, right = st.columns(2)
    since = left.date_input(tr("From", "С"), value=today-timedelta(days=1), max_value=today, key=key+"_since")
    until = right.date_input(tr("To", "По"), value=today-timedelta(days=1), max_value=today, key=key+"_until")
    if st.button(tr("Load campaigns and previews via API", "Загрузить кампании и превью по API"), type="primary", key=key+"_load"):
        st.session_state.pop(key+"_result", None)
        try:
            with st.spinner(tr("Loading ads and previews…", "Загружаю объявления и превью…")):
                frame = inspect_cabinet(account_id, since, until, user)
            st.session_state[key+"_result"] = {"account_id": account_id, "since": since, "until": until, "rows": frame}
        except (FacebookApiError, ValueError) as exc:
            st.error(str(exc))
    result = st.session_state.get(key+"_result")
    if not result or (result["account_id"], result["since"], result["until"]) != (account_id, since, until):
        return
    frame = result["rows"]
    st.success(tr("Meta API request completed.", "Запрос к Meta API выполнен."))
    st.markdown(f"**{by_id[account_id].get('name') or account_id} · {account_id} · {since} — {until}**")
    st.caption(tr("Only ads with Insights rows in the selected period are shown. Followers are Instagram follows returned by Ads API. A blank means no metric was returned, not zero. Spend is in the cabinet's currency.",
                  "Показаны объявления, для которых Meta вернула статистику за выбранный период. Подписчики — Instagram-подписки из Ads API. Пусто означает, что метрика не получена, а не ноль. Расходы — в валюте кабинета."))
    if frame.empty:
        st.info(tr("The account is accessible, but Meta returned no ad insights for these dates. Try a wider period.",
                   "Доступ к кабинету есть, но Meta не вернула статистику объявлений за эти даты. Попробуйте более широкий период."))
        return
    st.dataframe(frame[["campaign_name", "ad_name", "thumbnail_url", "followers", "spend", "instagram_permalink_url", "preview_shareable_link"]],
                 hide_index=True, use_container_width=True, row_height=85,
                 column_config={"campaign_name": tr("Campaign", "Кампания"), "ad_name": tr("Ad", "Объявление"),
                                "thumbnail_url": st.column_config.ImageColumn(tr("Preview", "Превью")),
                                "followers": st.column_config.NumberColumn(tr("IG followers (API)", "IG-подписчики (API)"), format="%.0f"),
                                "spend": st.column_config.NumberColumn(f"Spend ({by_id[account_id].get('currency') or 'account currency'})", format="%.2f"),
                                "instagram_permalink_url": st.column_config.LinkColumn("Instagram", display_text="Instagram ↗"),
                                "preview_shareable_link": st.column_config.LinkColumn("Facebook preview", display_text="Preview ↗")})
    ad_id = st.selectbox(tr("Open ad preview for screenshot", "Открыть превью объявления для скриншота"), frame["ad_id"].tolist(),
                        format_func=lambda value: str(frame.loc[frame.ad_id == value, "ad_name"].iloc[0]), key=key+"_ad")
    row = frame.loc[frame.ad_id == ad_id].iloc[0]
    with st.container(border=True):
        st.markdown(f"**{row['campaign_name']}**")
        st.write(row["ad_name"])
        st.caption(f"Ad ID: {ad_id}")
        st.metric(tr("IG followers (API)", "IG-подписчики (API)"), "—" if pd.isna(row["followers"]) else f"{row['followers']:g}")
        if isinstance(row["thumbnail_url"], str) and row["thumbnail_url"].startswith("https://"):
            st.image(row["thumbnail_url"], width=320)
        for field, label in (("instagram_permalink_url", "Instagram ↗"), ("preview_shareable_link", "Facebook preview ↗")):
            if isinstance(row[field], str) and row[field].startswith("https://"):
                st.link_button(label, row[field])
        if row["api_note"]:
            st.caption(row["api_note"])
    with st.expander(tr("API metric diagnostics", "Диагностика метрик API")):
        st.dataframe(frame[["ad_id", "ad_name", "metric_fields", "api_note"]], hide_index=True, use_container_width=True)
