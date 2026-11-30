from __future__ import annotations

import pandas as pd
import streamlit as st

from core.ads_reporting import report_ad_names
from core.auth import has_permission
from core.csv_import import dataframe_to_excel_bytes, save_follower_overrides, save_monthly_follower_totals
from core.db import db_df
from core.i18n import tr
from core.style import hero
from screens._shared import filtered_results_ui
from screens.paid_social import total_new_followers_editor


def page_report(user: dict) -> None:
    if not has_permission(user, "view_reports"):
        st.error(tr("You do not have permission to view reports.", "У вас нет прав для просмотра отчетов."))
        return
    hero(
        "Reports",
        tr(
            "Follower report with monthly totals and post-level Meta/ads matching. Monthly corrections feed the Dashboard.",
            "Отчёт по подписчикам с месячными итогами и матчинга Meta + реклама на уровне постов. Месячные корректировки попадают в Dashboard.",
        ),
        ["Followers total − followers paid", "Monthly manual correction", "Export CSV / Excel"],
    )
    total_new_followers_editor(user)
    f = filtered_results_ui()
    if f.empty:
        st.info(tr("No final data yet, or the filters returned nothing.", "Пока нет финальных данных или фильтры ничего не нашли."))
        return
    f = report_ad_names(f)
    f["match_type"] = f["meta_uploaded_by"].apply(
        lambda value: tr("Paid-only", "Только paid")
        if pd.isna(value) or value == ""
        else tr("Meta matched", "Есть пара в Meta")
    )

    monthly = db_df("SELECT * FROM monthly_follower_totals ORDER BY period_start DESC, account")
    monthly = monthly[monthly["account"].isin(f["account"].unique()) & monthly["month"].isin(f["month"].unique())].copy()
    st.markdown("### " + tr("Monthly follower totals", "Месячные итоги подписчиков"))
    st.caption(tr(
        "This is the dashboard source of truth. Paid-only followers have no matching Meta publication: they increase paid and total while organic stays unchanged. Leave a manual field empty to use the imported value.",
        "Это источник данных для Dashboard. Paid-only подписчики не имеют пары в Meta: они увеличивают paid и total, а organic остаётся без изменений. Пустое ручное поле использует импортированное значение.",
    ))
    monthly_cols = ["account", "month", "imported_total_followers", "imported_paid_followers", "paid_only_followers", "manual_total_followers", "manual_paid_followers", "total_followers", "paid_followers", "organic_followers", "period_start", "period_end"]
    if has_permission(user, "edit_reports"):
        edited_monthly = st.data_editor(monthly[monthly_cols], use_container_width=True, hide_index=True,
            disabled=[c for c in monthly_cols if c not in ("manual_total_followers", "manual_paid_followers")],
            column_config={
                "account": tr("Region", "Регион"), "month": tr("Month", "Месяц"),
                "imported_total_followers": "Followers total — imported", "imported_paid_followers": "Followers paid — imported",
                "paid_only_followers": "Followers paid-only",
                "manual_total_followers": st.column_config.NumberColumn("Followers total — manual", min_value=0, step=1, format="%d"),
                "manual_paid_followers": st.column_config.NumberColumn("Followers paid — manual", min_value=0, step=1, format="%d"),
                "total_followers": "Followers total", "paid_followers": "Followers paid", "organic_followers": "Followers organic",
                "period_start": None, "period_end": None,
            }, key="monthly_follower_totals_editor")
        if st.button(tr("Save monthly totals", "Сохранить месячные итоги"), type="primary", use_container_width=True):
            try:
                changed = save_monthly_follower_totals(edited_monthly, user)
                st.success(tr(f"Saved months: {changed}.", f"Сохранено месяцев: {changed}."))
                st.rerun()
            except Exception as exc:
                st.error(str(exc))
    else:
        st.dataframe(monthly[["account", "month", "total_followers", "paid_followers", "organic_followers"]], use_container_width=True, hide_index=True)

    total_followers = int(f["final_followers"].sum())
    total_spend = float(f["spend_usd"].sum())
    total_pr = int(f["pr_followers"].sum())
    cpf = total_spend / total_pr if total_pr > 0 else None
    metric_columns = st.columns(4 if user.get("role") == "admin" else 3)
    c1, c2, c3 = metric_columns[:3]
    c1.metric("Rows", f"{len(f):,}")
    c2.metric("Followers organic", f"{total_followers:,}")
    c3.metric("Spend", f"${total_spend:,.2f}")
    if user.get("role") == "admin":
        metric_columns[3].metric("CPF", "—" if cpf is None else f"${cpf:,.2f}")

    if has_permission(user, "edit_reports"):
        selector_state = st.session_state.get("followers_override_selector", {})
        keep_adjustment_open = isinstance(selector_state, dict) and bool(selector_state.get("edited_rows"))
        adjustment = st.expander(
            tr("Manual Ad Account Follower Adjustment", "Ручное уточнение подписчиков из рекламного кабинета"),
            expanded=keep_adjustment_open,
        )
        adjustment.caption(
            tr(
                "Select the rows you need first. They will appear in a separate block above where you can enter the actual paid follower count. "
                "Rows with warnings are selected automatically. Clear the manual field and save the row to return to the Ads API value.",
                "Сначала отметьте нужные строки. Они появятся в отдельном блоке сверху, где можно указать фактическое число paid-подписчиков. "
                "Строки с предупреждением выбраны автоматически. "
                "Чтобы вернуть значение Ads API, очистите ручное поле и сохраните строку.",
            )
        )
        selection_cols = [
            "Выбрать", "match_type", "account", "publication_date", "ad_name", "publication_id", "publication_link",
            "post_reach", "meta_followers", "pr_followers", "final_followers", "warning", "period_start", "period_end",
        ]
        # A stable positional index keeps data_editor checkbox edits attached to
        # the same rows across Streamlit reruns.
        selection_data = f.reset_index(drop=True).copy()
        selection_data.insert(0, "Выбрать", selection_data["warning"].fillna("") != "")
        selected_rows_container = adjustment.container()

        adjustment.markdown("#### " + tr("All Rows", "Все строки"))
        selected_rows = adjustment.data_editor(
            selection_data[selection_cols],
            use_container_width=True,
            hide_index=True,
            disabled=[c for c in selection_cols if c != "Выбрать"],
            column_config={
                "Выбрать": st.column_config.CheckboxColumn(tr("Select", "Выбрать"), help=tr("Add row to the manual input block", "Добавить строку в блок ручного ввода")),
                "match_type": tr("Row type", "Тип строки"),
                "account": tr("Account", "Аккаунт"),
                "publication_date": tr("Publication date", "Дата публикации"),
                "ad_name": "Ads name",
                "publication_id": None,
                "publication_link": st.column_config.LinkColumn(tr("Link", "Ссылка")),
                "post_reach": tr("Post reach", "Охват поста"),
                "meta_followers": "Followers total",
                "pr_followers": "Followers paid — effective",
                "final_followers": "Followers organic",
                "warning": tr("Comment", "Комментарий"),
                "period_start": None,
                "period_end": None,
            },
            key="followers_override_selector",
        )
        selected_rows = selected_rows[selected_rows["Выбрать"] == True].copy()  # noqa: E712

        with selected_rows_container:
            st.markdown("#### " + tr("Selected Rows For Manual Input", "Выбранные строки для ручного ввода"))
            if selected_rows.empty:
                st.info(tr("Select rows in the list below. Rows with warnings are selected automatically.", "Отметьте строки в списке ниже. Строки с предупреждением отмечаются автоматически."))
            else:
                selected_keys = ["account", "period_start", "period_end", "publication_id"]
                selected_source = f.merge(selected_rows[selected_keys], on=selected_keys, how="inner")
                selected_editor_cols = [
                    "match_type", "account", "publication_date", "ad_name", "publication_id", "publication_link",
                    "post_reach", "meta_followers", "imported_pr_followers", "manual_pr_followers", "pr_followers",
                    "final_followers", "warning", "period_start", "period_end",
                ]
                edited = st.data_editor(
                    selected_source[selected_editor_cols],
                    use_container_width=True,
                    hide_index=True,
                    disabled=[c for c in selected_editor_cols if c != "manual_pr_followers"],
                    column_config={
                        "account": tr("Account", "Аккаунт"),
                        "match_type": tr("Row type", "Тип строки"),
                        "publication_date": tr("Publication date", "Дата публикации"),
                        "ad_name": "Ads name",
                        "publication_id": None,
                        "publication_link": st.column_config.LinkColumn(tr("Link", "Ссылка")),
                        "post_reach": tr("Post reach", "Охват поста"),
                        "meta_followers": "Followers total",
                        "imported_pr_followers": "Followers paid — Ads API",
                        "manual_pr_followers": st.column_config.NumberColumn(
                            tr("Followers paid — manual", "Followers paid — вручную"), min_value=0, step=1, format="%d",
                            help=tr("Empty means use the Ads API value", "Пусто — использовать значение Ads API"),
                        ),
                        "pr_followers": "Followers paid — effective",
                        "final_followers": "Followers organic",
                        "warning": tr("Comment", "Комментарий"),
                        "period_start": None,
                        "period_end": None,
                    },
                    key="followers_override_editor",
                )
                if adjustment.button(tr("Save manual values and recalculate", "Сохранить ручные значения и пересчитать"), type="primary", use_container_width=True):
                    try:
                        edited.insert(0, "Изменить", True)
                        changed = save_follower_overrides(edited, user)
                        st.success(tr(f"Saved rows: {changed}. The report was recalculated.", f"Сохранено строк: {changed}. Отчет пересчитан."))
                        st.rerun()
                    except Exception as exc:
                        st.error(str(exc))
    else:
        st.info(tr("View-only mode: your role cannot edit manual values.", "Режим просмотра: ваша роль не позволяет менять ручные значения."))

    st.markdown("### " + tr("Final Report", "Финальный отчет"))
    display_cols = [
        "match_type", "account", "month", "publication_date", "ad_name", "publication_id", "publication_link",
        "post_reach", "meta_followers", "imported_pr_followers", "manual_pr_followers", "pr_followers", "final_followers", "spend_usd", "cpf_usd",
        "meta_uploaded_by", "pr_uploaded_by", "override_updated_by", "updated_at",
    ]
    final_report = f[display_cols].drop(columns=["publication_id"])
    st.dataframe(
        final_report,
        use_container_width=True,
        hide_index=True,
        column_config={
            "publication_link": st.column_config.LinkColumn(tr("Publication link", "Ссылка на публикацию")),
            "match_type": tr("Row type", "Тип строки"),
            "account": tr("Account", "Аккаунт"),
            "month": tr("Month", "Месяц"),
            "publication_date": tr("Publication date", "Дата публикации"),
            "ad_name": "Ads name",
            "publication_id": None,
            "post_reach": tr("Post reach", "Охват поста"),
            "meta_followers": "Followers total",
            "imported_pr_followers": "Followers paid — Ads API",
            "manual_pr_followers": "Followers paid — manual",
            "pr_followers": "Followers paid — effective",
            "final_followers": "Followers organic",
            "spend_usd": st.column_config.NumberColumn("Spend, USD", format="$%.2f"),
            "cpf_usd": st.column_config.NumberColumn("CPF, USD", format="$%.2f"),
            "meta_uploaded_by": tr("Meta uploaded by", "Meta загрузил"),
            "pr_uploaded_by": tr("Paid loaded by", "Paid загрузил"),
            "override_updated_by": tr("Manual value updated by", "Ручное значение обновил"),
            "updated_at": tr("Updated at", "Обновлено"),
        },
    )
    csv_col, excel_col = st.columns(2)
    csv_col.download_button(
        tr("Download report CSV", "Скачать отчет CSV"),
        data=final_report.to_csv(index=False).encode("utf-8-sig"),
        file_name="instagram_followers_report.csv",
        mime="text/csv",
        use_container_width=True,
    )
    excel_col.download_button(
        tr("Download report Excel", "Скачать отчет Excel"),
        data=dataframe_to_excel_bytes(final_report),
        file_name="instagram_followers_report.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        use_container_width=True,
    )
