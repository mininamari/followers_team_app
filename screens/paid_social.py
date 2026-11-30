from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd
import streamlit as st

from core.auth import has_permission
from core.csv_import import dataframe_to_excel_bytes
from core.db import db_df
from core.growth import INPUT_COLUMNS, REGIONS, growth_report, growth_totals, reference_rows, save_growth_inputs
from core.i18n import tr
from core.style import hero


def total_new_followers_editor(user: dict, accounts=None, months=None) -> None:
    """The profile's actual new follows are independent from post attribution totals."""
    st.markdown("### " + tr("Total new followers", "Общее количество новых подписчиков"))
    st.caption(tr("Actual new follows for the whole account, including sources outside posts. Enter the account-level value from Business Suite; this is not the sum of post follows or net follower growth.", "Фактические новые подписки всего аккаунта, включая источники вне постов. Введите показатель аккаунта из Business Suite: это не сумма подписок постов и не чистый прирост после отписок."))
    rows = db_df("SELECT * FROM growth_monthly_inputs ORDER BY month DESC, account")
    if accounts is not None:
        rows = rows[rows["account"].isin(accounts)]
    if months is not None:
        rows = rows[rows["month"].isin(months)]
    st.dataframe(rows[["account", "month", "total_new_followers", "updated_by", "updated_at"]], hide_index=True, use_container_width=True)
    if has_permission(user, "edit_reports"):
        with st.form("new_follows_form"):
            account = st.selectbox(tr("Account", "Аккаунт"), sorted(set(accounts or REGIONS.values()) | set(rows["account"])))
            month = st.text_input(tr("Month (YYYY-MM)", "Месяц (ГГГГ-ММ)"), value=(sorted(months)[-1] if months is not None and len(months) else date.today().strftime("%Y-%m")))
            value = st.number_input(tr("New followers", "Новые подписчики"), min_value=0, step=1)
            save = st.form_submit_button(tr("Save account total", "Сохранить итог аккаунта"))
        if save:
            existing = db_df("SELECT * FROM growth_monthly_inputs WHERE account=? AND month=?", [account, month])
            record = existing.iloc[0].to_dict() if not existing.empty else {"account": account, "month": month}
            record["total_new_followers"] = value
            try:
                save_growth_inputs(pd.DataFrame([record]), user, record.get("source") or "manual")
                st.rerun()
            except ValueError as exc:
                st.error(str(exc))


def page_paid_social(user: dict) -> None:
    if not has_permission(user, "view_reports"):
        st.error(tr("Access denied", "Нет доступа"))
        return
    hero("Paid Social & Growth", tr("Monthly growth by region and budget", "Рост по месяцам, регионам и бюджетам"), ["SMM", "BA", "Paid Social", "Organic", "Mix"])
    st.caption(tr(
        "SMM = [c:smm] campaigns excluding a:ba; BA = a:ba campaigns. Paid Social without partnership is entered separately until its methodology is confirmed. Mix = total − SMM − BA − Paid Social − Organic. Blanks are unknown, not zero. Historical spend derived from rounded CPF is approximate.",
        "SMM = кампании [c:smm] без a:ba; BA = кампании a:ba. Paid Social без partnership заполняется отдельно до подтверждения методологии. Mix = total − SMM − BA − Paid Social − Organic. Пусто означает нет данных, а не ноль. Исторические расходы, восстановленные из округлённого CPF, приблизительные."
    ))
    month_date = st.date_input(tr("Reporting month", "Отчётный месяц"), value=date.today().replace(day=1))
    month = month_date.strftime("%Y-%m")
    result, saved = growth_report(month)
    selected = st.multiselect(tr("Regions", "Регионы"), result["account"].tolist())
    shown = result[result["account"].isin(selected)] if selected else result
    columns = ["account", "total_new_followers"]
    for prefix in ("smm", "ba", "paid_social"):
        columns += [prefix + "_followers", prefix + "_spend", prefix + "_cpf", prefix + "_share"]
    columns += ["organic_followers", "organic_share", "mix_followers", "mix_share", "influencer_spend", "source"]
    final = pd.concat([shown, growth_totals(shown)], ignore_index=True)[columns]
    if (shown["mix_followers"] < 0).any():
        st.warning(tr("Some channel counts exceed account new follows. Check attribution overlap and input values.", "В некоторых регионах сумма каналов превышает новые подписки аккаунта. Проверьте пересечения атрибуции и исходные значения."))
    config = {col: st.column_config.NumberColumn(col, format="%.2f%%") for col in columns if col.endswith("_share")}
    config.update({col: st.column_config.NumberColumn(col, format="%.2f") for col in columns if col.endswith(("_spend", "_cpf"))})
    st.dataframe(final, hide_index=True, use_container_width=True, column_config=config)
    st.download_button("CSV", final.to_csv(index=False).encode("utf-8-sig"), "paid_social_growth.csv", "text/csv")
    st.download_button("Excel", dataframe_to_excel_bytes(final), "paid_social_growth.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    with st.expander(tr("Automatic SMM / BA values", "Автоматические значения SMM / BA")):
        st.dataframe(shown[["account", "smm_api_followers", "smm_api_spend", "ba_api_followers", "ba_api_spend"]], hide_index=True)
        st.caption(tr("Full calendar-month Ads sync is required. Imported/manual values take precedence.", "Нужна синхронизация Ads за полный календарный месяц. Импортированные и ручные значения имеют приоритет."))
    if has_permission(user, "edit_reports"):
        with st.expander(tr("Monthly inputs and corrections", "Месячные данные и корректировки")):
            inputs = pd.DataFrame({"account": result["account"], "month": month}).merge(saved.drop(columns="month"), on="account", how="left")
            st.caption(tr("Blank SMM/BA uses API; blank Organic uses Reports. Enter zero explicitly when a channel has no follows.", "Пустые SMM/BA берутся из API, Organic — из Reports. Если у канала нет подписок, укажите ноль явно."))
            edited = st.data_editor(inputs[["account", "month", *INPUT_COLUMNS]], hide_index=True, use_container_width=True,
                disabled=["account", "month"], column_config={col: st.column_config.NumberColumn(col, min_value=0, step=1 if "followers" in col else 0.01) for col in INPUT_COLUMNS}, key="growth_editor")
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
