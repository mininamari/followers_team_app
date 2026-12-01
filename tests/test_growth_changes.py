from __future__ import annotations

import tempfile
import unittest
from datetime import date, datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from core import db, database
from core import csv_import
from core.ads_reporting import enrich_ads, ads_totals, report_ad_names
from core.growth import INPUT_COLUMNS, calculate_growth, growth_totals, reference_rows, save_growth_inputs, save_follower_snapshot, growth_report
from integrations.ad_naming import is_ba_campaign, publication_candidates, growth_channel, is_partnership_ad
from integrations import growth_region_sync as region_sync
from integrations.ads_paid_followers import resolve_paid_rows
from integrations import facebook_ads_client as client, facebook_ads_sync as sync, scheduled_ads_sync as worker


class GrowthCalculationTests(unittest.TestCase):
    def test_partnership_comes_from_ad_name_and_budgets_do_not_overlap(self):
        self.assertTrue(is_partnership_ad("video_PARTNERSHIP_teacher"))
        self.assertFalse(is_partnership_ad(None))
        self.assertEqual(growth_channel("[r:de] partnership campaign", "plain"), "paid_social")
        self.assertEqual(growth_channel("[r:de]", "video_Partnership"), "partnership")
        self.assertEqual(growth_channel("[c:smm]", "partnership"), "partnership")
        self.assertEqual(growth_channel("[c:smm][a:ba_reels]", "partnership"), "partnership")

    def test_prefixed_id_keeps_exact_name_first_and_matches_numeric_post(self):
        self.assertEqual(publication_candidates("ukteacher_1903039303", "22"), ["ukteacher_1903039303", "1903039303", "22"])
        self.assertEqual(publication_candidates("1903039303_ukteacher", "22"), ["1903039303_ukteacher", "1903039303", "22"])
        self.assertEqual(publication_candidates("111_promo_222", None), ["111_promo_222", "222", "111"])
        rows, unresolved = resolve_paid_rows([{"ad_name": "ukteacher_1903039303", "followers": 4, "spend": 8}], {"1903039303": {"novakid_de"}}, {}, {"novakid_de"})
        self.assertEqual(rows[("novakid_de", "1903039303")]["followers"], 4)
        self.assertFalse(unresolved)

    def test_ba_boundary_and_case(self):
        for name in ("[a:ba]", "[A:BA_multiplyreels]", "a:ba"):
            self.assertTrue(is_ba_campaign(name))
        for name in ("[a:banner]", "[a:basic]", "a:post", "data:ba"):
            self.assertFalse(is_ba_campaign(name))

    def test_weighted_cpf_and_shares_and_unknown_are_preserved(self):
        rows = []
        for total, follows, spend in [(100, 10, 50), (300, 90, 90)]:
            row = {c: 0 for c in INPUT_COLUMNS}
            row.update(account="x", month="2026-10", total_new_followers=total, smm_followers=follows, smm_spend=spend)
            rows.append(row)
        result = calculate_growth(pd.DataFrame(rows))
        total = growth_totals(result).iloc[0]
        self.assertEqual(total.smm_cpf, 1.4)
        self.assertEqual(total.smm_share, 25)
        self.assertEqual(total.mix_followers, 300)
        result.loc[0, "paid_social_followers"] = None
        self.assertTrue(pd.isna(growth_totals(result).iloc[0].mix_followers))

    def test_zero_denominator_has_no_cpf_and_negative_residual_is_visible(self):
        row = {c: 0 for c in INPUT_COLUMNS}
        row.update(total_new_followers=2, ba_followers=3)
        r = calculate_growth(pd.DataFrame([row])).iloc[0]
        self.assertEqual(r.mix_followers, -1)
        self.assertTrue(pd.isna(r.smm_cpf))

    def test_import_uses_source_blank_channel_semantics_and_excludes_total_rows(self):
        cols = ["Month", "Region", "TOTAL NEW FOLLOWERS", *[f"c{i}" for i in range(15)]]
        frame = pd.DataFrame([["January 2026", "DE", 100, 10, 2.5, None, 0, None, None, 5, 4, None, None, None, 85, None, None, 50], ["TOTAL", None, 100] + [None]*15], columns=cols)
        result = reference_rows(frame)
        self.assertEqual(len(result), 1)
        self.assertEqual(result.iloc[0].account, "novakid_de")
        self.assertEqual(result.iloc[0].smm_spend, 25)
        self.assertEqual(result.iloc[0].organic_followers, 0)
        self.assertIsNone(result.iloc[0].ba_spend)

    def test_weekly_slot_is_friday_in_istanbul_and_before_time_uses_previous_week(self):
        self.assertEqual(worker.latest_due(datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc)).isoformat(), "2026-11-20T03:00:00+03:00")
        self.assertEqual(worker.latest_due(datetime(2026, 11, 19, 23, 59, tzinfo=timezone.utc)).day, 13)

    def test_monthly_slot_starts_at_three_local_and_friday_remains_scheduled(self):
        before = datetime(2026, 11, 30, 23, 59, tzinfo=timezone.utc)
        self.assertEqual(worker.latest_due(before).isoformat(), "2026-11-27T03:00:00+03:00")
        due = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(worker.latest_due(due).isoformat(), "2026-12-01T03:00:00+03:00")
        self.assertEqual(worker.latest_due(due + timedelta(days=1)).day, 1)
        self.assertEqual(worker.latest_due(due + timedelta(days=3)).day, 4)

    @patch.object(worker, "connect_db")
    @patch.object(worker, "refresh_recent_periods", return_value="ok")
    @patch.object(worker, "claim_run", return_value=True)
    @patch.object(worker, "is_configured", return_value=True)
    def test_first_day_run_requests_automatic_follower_snapshot(self, _configured, _claim, refresh, _connect):
        self.assertTrue(worker.run_due(datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)))
        refresh.assert_called_once_with(date(2026, 12, 1), snapshot_month="2026-12")

    def test_first_on_friday_uses_one_slot_across_year_boundary(self):
        due = datetime(2027, 1, 1, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(worker.latest_due(due).isoformat(), "2027-01-01T03:00:00+03:00")
        self.assertEqual(worker.latest_due(due - timedelta(minutes=1)).day, 25)

    @patch.object(client, "_get")
    def test_links_use_individual_ad_and_optional_error_does_not_hide_instagram(self, get):
        get.side_effect = [{"creative": {"instagram_permalink_url": "https://instagram.com/p/a"}}, client.FacebookApiError("permission", 10)]
        r = client.get_ad_links("123")
        self.assertEqual([c.args[0] for c in get.call_args_list], ["123", "123"])
        self.assertEqual(r["instagram_permalink_url"], "https://instagram.com/p/a")
        self.assertIn("permission", r["link_error"])

    @patch.object(client, "_get_all_pages", return_value=[])
    def test_account_total_has_no_daily_increment(self, get):
        client.get_account_totals("act_1", "2026-10-01", "2026-10-31")
        self.assertEqual(get.call_args.args[1]["level"], "account")
        self.assertNotIn("time_increment", get.call_args.args[1])


class GrowthDatabaseTests(unittest.TestCase):
    def add_israel_cabinet(self):
        with database.connect_db() as conn:
            conn.execute("INSERT INTO fb_ad_accounts VALUES('act_il','Novakid Israel',NULL,1,'now')")
            conn.execute("INSERT INTO fb_ad_accounts VALUES('act_fr','Paid France','novakid_france',1,'now')")
            conn.execute("INSERT INTO fb_campaigns VALUES('c_il','act_il','Always on leads','OUTCOME','ACTIVE',NULL,'now')")
            for ad_id, name, follows, spend in [('il_paid','Lead creative',5,20),('il_partner','Teacher Partnership',9,27)]:
                conn.execute("INSERT INTO fb_ads(ad_id,campaign_id,name,updated_at) VALUES(?,'c_il',?,'now')", (ad_id,name))
                conn.execute("INSERT INTO fb_insights VALUES(?,'2026-10-03','2026-10-03',?,100,80,10,?)", (ad_id,spend,follows))
            conn.execute("INSERT INTO fb_creatives(creative_id,ad_id,instagram_user_id,updated_at) VALUES('creator','il_partner','ig_creator','now')")
            conn.execute("INSERT INTO fb_instagram_accounts VALUES('act_il','ig_creator','teacher_partner','now')")

    @patch.object(region_sync, "is_configured", return_value=True)
    @patch.object(region_sync, "today_istanbul", return_value=date(2026,11,30))
    @patch.object(region_sync, "sync_ad_account", return_value=sync.SyncResult(account_id="x"))
    def test_israel_loads_dedicated_cabinet_without_tag_and_skips_france(self, load, *_):
        self.add_israel_cabinet()
        result = region_sync.sync_growth_region("2026-10", "novakid_israel", {"username":"u","role":"admin"},
                                               since=date(2026,10,3), until=date(2026,10,3))
        self.assertTrue(result["ok"])
        calls = {c.args[0]: c.kwargs for c in load.call_args_list}
        self.assertEqual(set(calls), {"act_1","act_il"})
        self.assertEqual(calls["act_1"]["region_code"], "il")
        self.assertIsNone(calls["act_il"]["region_code"])

    def test_untagged_israel_partnership_is_excluded_from_preview_and_monthly_coverage(self):
        self.add_israel_cabinet()
        summary, ads = region_sync.region_preview("novakid_israel", "il", "2026-10-03", "2026-10-03")
        self.assertEqual(set(ads.ad_id), {"il_paid"})
        self.assertEqual(set(ads.instagram_username), {"novakid_israel"})
        self.assertEqual(summary.set_index("category").loc["paid_social","followers"], 5)
        self.assertNotIn("partnership", set(summary.category))
        with database.connect_db() as conn:
            for cabinet, scope in [("act_1","il"),("act_il","")]:
                conn.execute("INSERT INTO fb_period_totals VALUES(?,?,'2026-10-01','2026-10-31',0,0,0,0,0,'USD','now')", (cabinet,scope))
        report, _ = growth_report("2026-10")
        row = report[report.account=='novakid_israel'].iloc[0]
        self.assertEqual(row.paid_social_api_followers, 5)
        self.assertEqual(row.paid_social_api_spend, 20)

    def test_account_region_can_be_saved_and_reloaded(self):
        from screens.facebook_ads import _save_ad_account
        from core.ad_accounts import account_profile
        _save_ad_account('act_fr', 'Paid France', True, 'novakid_france')
        row = db.db_df("SELECT * FROM fb_ad_accounts WHERE account_id='act_fr'").iloc[0]
        self.assertEqual(account_profile(row.novakid_account, row.label), 'novakid_france')
        self.assertNotIn('act_fr', {a['account_id'] for a in region_sync.region_sources('novakid_israel')})

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        for target, field, value in [(database, "DB_PATH", root/"test.db"), (database, "IS_POSTGRES", False), (db, "DB_PATH", root/"test.db"), (db, "IS_POSTGRES", False), (db, "UPLOAD_DIR", root/"uploads"), (db, "BACKUP_DIR", root/"backups")]:
            p = patch.object(target, field, value)
            p.start()
            self.addCleanup(p.stop)
        with patch.object(db, "maybe_create_weekly_backup"), patch.object(db, "ensure_default_admin"):
            db.init_db()
        with database.connect_db() as conn:
            conn.execute("INSERT INTO fb_ad_accounts VALUES('act_1','Main',NULL,1,'now')")
            conn.execute("INSERT INTO fb_campaigns VALUES('c1','act_1','[r:de][c:smm]','OUTCOME','ACTIVE',NULL,'now')")
            conn.execute("INSERT INTO fb_ads(ad_id,campaign_id,name,updated_at) VALUES('a1','c1','teacher_111','now')")
            conn.execute("INSERT INTO fb_ads(ad_id,campaign_id,name,updated_at) VALUES('a2','c1','111','now')")
            for ad, spend in (("a1", 30), ("a2", 70)):
                conn.execute("INSERT INTO fb_insights VALUES(?, '2026-10-03','2026-10-03',?,100,80,10,5)", (ad, spend))
            conn.execute("""INSERT INTO meta_publications(account,period_start,period_end,month,publication_id,meta_followers,uploaded_by,uploaded_at)
                VALUES('novakid_de','2026-10-01','2026-10-31','2026-10','111',20,'u','now')""")
            conn.commit()

    def test_schema_upgrade_is_idempotent(self):
        with database.connect_db() as conn:
            db.ensure_schema_columns(conn)
            db.ensure_growth_schema(conn)
            db.ensure_growth_schema(conn)
            self.assertIn("created_time", db._table_columns(conn, "fb_ads"))
            self.assertIn("followers_on_first", db._table_columns(conn, "growth_monthly_inputs"))

    def test_regional_sync_enables_paid_social_excluding_partnership_and_keeps_manual(self):
        with database.connect_db() as conn:
            conn.execute("UPDATE fb_campaigns SET name='[r:de][c:performance]'")
            conn.execute("UPDATE fb_ads SET name='video_PARTNERSHIP' WHERE ad_id='a2'")
            conn.execute("INSERT INTO fb_period_totals VALUES('act_1','de','2026-10-01','2026-10-31',100,200,100,20,10,'USD','now')")
        result, _ = growth_report("2026-10")
        row = result[result.account == "novakid_de"].iloc[0]
        self.assertEqual(row.paid_social_api_followers, 5)
        self.assertEqual(row.paid_social_spend, 30)
        self.assertEqual(row.smm_followers, 0)
        self.assertEqual(row.ba_followers, 0)
        save_growth_inputs(pd.DataFrame([dict(account="novakid_de", month="2026-10", paid_social_followers=12)]), {"role":"manager", "username":"u"})
        result, _ = growth_report("2026-10")
        row = result[result.account == "novakid_de"].iloc[0]
        self.assertEqual(row.paid_social_followers, 12)
        self.assertEqual(row.paid_social_api_followers, 5)
        summary, detail = region_sync.region_preview("novakid_de", "de", "2026-10-01", "2026-10-31")
        self.assertNotIn("partnership", set(summary.category))
        self.assertEqual(len(detail), 1)

    @patch.object(region_sync, "is_configured", return_value=True)
    @patch.object(region_sync, "today_istanbul", return_value=date(2026, 10, 15))
    @patch.object(region_sync, "sync_ad_account", return_value=sync.SyncResult(account_id="act_1"))
    def test_manual_region_load_is_scoped_and_clamps_current_month(self, load, *_):
        result = region_sync.sync_growth_region("2026-10", "novakid_de", {"username":"u", "role":"admin"})
        self.assertTrue(result["ok"])
        self.assertEqual(result["until"], "2026-10-15")
        load.assert_called_once_with("act_1", date(2026,10,1), date(2026,10,15), triggered_by="u", region_code="de", profile_name="novakid_de")
        result, _ = growth_report("2026-10")
        self.assertTrue(result.paid_social_api_followers.isna().all())

    @patch.object(region_sync, "is_configured", return_value=True)
    @patch.object(region_sync, "today_istanbul", return_value=date(2026, 11, 30))
    @patch.object(region_sync, "sync_ad_account", side_effect=[sync.SyncResult(account_id="act_1"), sync.SyncResult(account_id="act_2", status="error", message="failed")])
    def test_failed_region_account_does_not_produce_success_preview(self, load, *_):
        with database.connect_db() as conn:
            conn.execute("INSERT INTO fb_ad_accounts VALUES('act_2','Other',NULL,1,'now')")
        result = region_sync.sync_growth_region("2026-10", "novakid_de", {"username":"u", "role":"admin"})
        self.assertFalse(result["ok"])
        self.assertIn("failed", result["messages"][-1])

    @patch.object(region_sync, "today_istanbul", return_value=date(2026, 11, 30))
    @patch.object(region_sync, "sync_ad_account")
    def test_region_sync_rejects_viewer_and_future_before_api(self, load, _today):
        for role in ("viewer", "manager"):
            with self.subTest(role=role), self.assertRaises(PermissionError):
                region_sync.sync_growth_region("2026-10", "novakid_de", {"username":"u", "role":role})
        with self.assertRaises(ValueError):
            region_sync.sync_growth_region("2026-12", "novakid_de", {"username":"u", "role":"admin"})
        load.assert_not_called()

    @patch.object(region_sync, "is_configured", return_value=True)
    @patch.object(region_sync, "today_istanbul", return_value=date(2026, 11, 30))
    @patch.object(region_sync, "sync_ad_account", return_value=sync.SyncResult(account_id="act_1"))
    def test_api_test_accepts_one_day_and_rejects_invalid_ranges(self, load, *_):
        user = {"username":"u", "role":"admin"}
        day = date(2026, 11, 29)
        result = region_sync.sync_growth_region("2026-11", "novakid_de", user, since=day, until=day)
        self.assertTrue(result["ok"])
        self.assertEqual(result["since"], "2026-11-29")
        self.assertEqual(result["until"], "2026-11-29")
        self.assertEqual(load.call_args.args, ("act_1", day, day))
        for start, end in [(day, date(2026,11,28)), (day, date(2026,12,1)), (date(2026,1,1), day)]:
            with self.subTest(start=start, end=end), self.assertRaises(ValueError):
                region_sync.sync_growth_region("2026-11", "novakid_de", user, since=start, until=end)
        self.assertEqual(load.call_count, 1)

    def test_shared_post_cpf_uses_combined_spend_and_matching_period_only(self):
        from screens.facebook_ads import _ads_overview_df
        ads = _ads_overview_df(["act_1"], date(2026, 10, 1), date(2026, 10, 31))
        result = enrich_ads(ads, "2026-10-01", "2026-10-31")
        self.assertEqual(result.cpf_meta.tolist(), [5, 5])
        self.assertEqual(ads_totals(result)["cpf"], 10)
        other = enrich_ads(ads, "2026-10-01", "2026-10-30")
        self.assertTrue(other.cpf_meta.isna().all())

    def test_paid_followers_use_manual_correction_or_fall_back_to_api(self):
        from screens.facebook_ads import _ads_overview_df
        ads = _ads_overview_df(["act_1"], date(2026, 10, 1), date(2026, 10, 31))
        result = enrich_ads(ads, "2026-10-01", "2026-10-31")
        self.assertEqual(result.paid_followers.tolist(), result.followers.astype(float).tolist())
        self.assertEqual(result.cpf_paid.tolist(), result.cpf.tolist())
        with database.connect_db() as conn:
            conn.execute("INSERT INTO follower_overrides VALUES('novakid_de','2026-10-01','2026-10-31','111',4,'u','now')")
            conn.commit()
        result = enrich_ads(ads, "2026-10-01", "2026-10-31")
        self.assertEqual(result.paid_followers.tolist(), [4, 4])
        self.assertEqual(result.cpf_paid.tolist(), [25, 25])
        self.assertTrue(result.manual_override.all())

    def test_meta_post_matches_by_id_when_ad_account_is_unknown(self):
        ads = pd.DataFrame([dict(ad_name="111_teacher", campaign_name="c", instagram_username=None,
                                 effective_instagram_media_id=None, spend=10.0, followers=2, cpf=5.0)])
        result = enrich_ads(ads, "2026-10-01", "2026-10-31")
        self.assertEqual(result.meta_followers.tolist(), [20])
        self.assertEqual(result.cpf_meta.tolist(), [0.5])
    def test_renamed_account_history_moves_to_current_name(self):
        with database.connect_db() as conn:
            for month, pub, follows in (("2026-09", "900", 5), ("2026-10", "111", 99)):
                start = month + "-01"
                end = "2026-09-30" if month == "2026-09" else "2026-10-31"
                conn.execute("""INSERT INTO meta_publications(account,period_start,period_end,month,publication_id,meta_followers,uploaded_by,uploaded_at)
                    VALUES('novakidschool',?,?,?,?,?,'u','now')""", (start, end, month, pub, follows))
            conn.execute("""INSERT INTO meta_publications(account,period_start,period_end,month,publication_id,meta_followers,uploaded_by,uploaded_at)
                VALUES('novakid_english','2026-10-01','2026-10-31','2026-10','111',7,'u','now')""")
            conn.execute("INSERT INTO follower_overrides VALUES('novakidschool','2026-09-01','2026-09-30','900',2,'u','now')")
            conn.execute("INSERT INTO growth_monthly_inputs(account,month,total_new_followers,updated_by,updated_at) VALUES('novakidschool','2026-09',40,'u','now')")
            db.merge_known_account_aliases(conn)
        meta = db.db_df("SELECT account, publication_id, meta_followers FROM meta_publications WHERE account IN ('novakidschool','novakid_english') ORDER BY publication_id")
        self.assertEqual(meta.values.tolist(), [["novakid_english", "111", 7], ["novakid_english", "900", 5]])
        self.assertEqual(db.db_df("SELECT account FROM follower_overrides").account.tolist(), ["novakid_english"])
        self.assertEqual(db.db_df("SELECT account FROM growth_monthly_inputs WHERE month='2026-09'").account.tolist(), ["novakid_english"])

    def test_old_username_in_meta_export_maps_to_current(self):
        self.assertEqual(csv_import.canonical_account("novakidschool"), "novakid_english")
        self.assertEqual(csv_import.canonical_account("@NovakidSchool"), "novakid_english")
        self.assertEqual(csv_import.canonical_account("novakid_de"), "novakid_de")

    def test_report_names_keep_prefix(self):
        result = report_ad_names(pd.DataFrame([dict(account="novakid_de", period_start="2026-10-01", period_end="2026-10-31", publication_id="111")]))
        self.assertEqual(result.iloc[0].ad_name, "111; teacher_111")

    def test_scheduler_claim_once_retries_errors_but_not_success(self):
        now = datetime(2026, 11, 20, tzinfo=timezone.utc)
        slot = now.isoformat()
        self.assertTrue(worker.claim_run(slot, now))
        self.assertFalse(worker.claim_run(slot, now))
        with database.connect_db() as conn:
            conn.execute("UPDATE scheduled_sync_runs SET status='error',finished_at=?", ("2026-11-20T00:00:00Z",))
        self.assertFalse(worker.claim_run(slot, now + timedelta(minutes=30)))
        self.assertTrue(worker.claim_run(slot, now + timedelta(hours=2)))
        with database.connect_db() as conn:
            conn.execute("UPDATE scheduled_sync_runs SET status='ok'")
        self.assertFalse(worker.claim_run(slot, now + timedelta(days=2)))

    def test_manual_inputs_do_not_change_api_and_viewer_cannot_save(self):
        frame = pd.DataFrame([dict(account="novakid_de", month="2026-10", total_new_followers=100, smm_followers=30)])
        with self.assertRaises(PermissionError):
            save_growth_inputs(frame, {"role": "viewer", "username": "x"})
        save_growth_inputs(frame, {"role": "manager", "username": "x"})
        report, _ = growth_report("2026-10")
        row = report[report.account == "novakid_de"].iloc[0]
        self.assertEqual(row.total_new_followers, 100)
        self.assertEqual(row.smm_followers, 30)
        self.assertTrue(pd.isna(row.smm_api_followers))  # no completed sync log
        self.assertEqual(db.db_df("SELECT SUM(instagram_followers) AS n FROM fb_insights").iloc[0].n, 10)

    def test_monthly_growth_uses_consecutive_first_day_snapshots(self):
        user = {"role": "manager", "username": "x"}
        save_follower_snapshot("novakid_de", "2026-10", 1000, user)
        save_follower_snapshot("novakid_de", "2026-11", 1125, user)
        report, _ = growth_report("2026-10")
        row = report[report.account == "novakid_de"].iloc[0]
        self.assertEqual(row.followers_start, 1000)
        self.assertEqual(row.followers_end, 1125)
        self.assertEqual(row.total_new_followers, 125)

    @patch.object(sync, "get_instagram_accounts", return_value=[])
    @patch.object(sync, "get_account_totals", return_value={"spend": "80", "reach": "90", "instagram_profile_follow": "8", "account_currency": "USD"})
    @patch.object(sync, "get_ad_links", return_value={"preview_shareable_link": "https://fb.me/ad", "link_error": None})
    @patch.object(sync, "get_ads_by_ids", return_value=[{"id": "a1", "name": "teacher_111", "created_time": "2026-01-01", "campaign": {"id": "c1", "name": "[r:de][c:smm]"}}])
    @patch.object(sync, "get_insights", return_value=[{"ad_id": "a1", "date_start": "2026-10-03", "date_stop": "2026-10-03", "spend": "80", "instagram_profile_follow": "8"}])
    def test_sync_replaces_snapshot_stores_links_and_deduped_total(self, *_):
        r = sync.sync_ad_account("act_1", date(2026, 10, 1), date(2026, 10, 31), enforce_cooldown=False)
        self.assertEqual(r.status, "ok", r.message)
        self.assertEqual(db.db_df("SELECT * FROM fb_insights").ad_id.tolist(), ["a1"])
        self.assertEqual(db.db_df("SELECT * FROM fb_period_totals").iloc[0].reach, 90)
        self.assertEqual(db.db_df("SELECT * FROM fb_ads WHERE ad_id='a1'").iloc[0].preview_shareable_link, "https://fb.me/ad")

    @patch.object(sync, "get_insights", side_effect=client.FacebookApiError("fail"))
    def test_failed_api_read_preserves_snapshot(self, _):
        result = sync.sync_ad_account("act_1", date(2026, 10, 1), date(2026, 10, 31), enforce_cooldown=False)
        self.assertEqual(result.status, "error")
        self.assertEqual(len(db.db_df("SELECT * FROM fb_insights")), 2)

    @patch.object(worker, "sync_ad_account", return_value=sync.SyncResult(account_id="act_1"))
    def test_first_of_month_refreshes_only_previous_complete_month(self, sync_account):
        worker.refresh_recent_periods(date(2026, 11, 1))
        sync_account.assert_called_once_with(
            "act_1", date(2026, 10, 1), date(2026, 10, 31),
            triggered_by="scheduled_ads_sync", enforce_cooldown=False,
        )

    @patch.object(worker, "discover_accounts", return_value=[
        {"username": "Novakid_DE", "followers_count": 1200},
        {"username": "novakid_israel", "followers_count": 800},
    ])
    def test_monthly_worker_captures_instagram_follower_totals(self, _discover):
        saved = worker.capture_monthly_follower_snapshots("2026-12")
        rows = db.db_df("SELECT account,month,followers_on_first FROM growth_monthly_inputs ORDER BY account")
        self.assertEqual(saved, 2)
        self.assertEqual(rows.to_dict("records"), [
            {"account": "novakid_de", "month": "2026-12", "followers_on_first": 1200},
            {"account": "novakid_israel", "month": "2026-12", "followers_on_first": 800},
        ])

    @patch.object(worker, "sync_ad_account", return_value=sync.SyncResult(account_id="act_1"))
    def test_weekly_refresh_updates_report_but_preserves_manual_followers(self, sync_account):
        with database.connect_db() as conn:
            conn.execute("INSERT INTO follower_overrides VALUES('novakid_de','2026-10-01','2026-10-31','111',3,'u','now')")
        worker.refresh_recent_periods(date(2026, 11, 2))
        row = db.db_df("SELECT * FROM final_results").iloc[0]
        self.assertEqual(row.imported_pr_followers, 10)
        self.assertEqual(row.manual_pr_followers, 3)
        self.assertEqual(row.pr_followers, 3)
        self.assertEqual(sync_account.call_count, 2)

    @patch.object(worker, "_store_paid_from_synced_ads")
    @patch.object(worker, "sync_ad_account", side_effect=[sync.SyncResult(account_id="act_1"), sync.SyncResult(account_id="act_2", status="error", message="failed")])
    def test_weekly_partial_failure_does_not_rebuild_reports(self, sync_account, store):
        with database.connect_db() as conn:
            conn.execute("INSERT INTO fb_ad_accounts VALUES('act_2','Other',NULL,1,'now')")
        with self.assertRaisesRegex(RuntimeError, "failed"):
            worker.refresh_recent_periods(date(2026, 11, 2))
        store.assert_not_called()

    @patch.object(worker, "_store_paid_from_synced_ads", return_value=(True, []))
    @patch.object(worker, "sync_ad_account", side_effect=lambda account_id, *a, **k: sync.SyncResult(account_id=account_id))
    def test_weekly_refresh_syncs_regions_but_rebuilds_paid_from_shared_only(self, sync_account, store):
        with database.connect_db() as conn:
            conn.execute("INSERT INTO fb_ad_accounts VALUES('act_il','Novakid Israel',NULL,1,'now')")
            conn.execute("INSERT INTO fb_ad_accounts VALUES('act_fr','Paid France','novakid_france',1,'now')")
        worker.refresh_recent_periods(date(2026, 11, 2))
        synced = {call.args[0] for call in sync_account.call_args_list}
        self.assertEqual(synced, {"act_1", "act_il", "act_fr"})
        self.assertEqual(store.call_args.args[4], ["act_1"])


if __name__ == "__main__":
    unittest.main()
