from __future__ import annotations

import unittest
from datetime import date
from unittest.mock import patch

import streamlit as st

from core.auth import has_permission
from integrations import ads_paid_followers as paid
from screens import _shared as shared

API_PERMISSIONS = ("run_api_sync", "manage_fb_ads", "sync_instagram", "view_technical")


class AdminOnlyApiTests(unittest.TestCase):
    def test_only_admin_can_call_apis_and_see_technical_details(self):
        for permission in API_PERMISSIONS:
            self.assertTrue(has_permission({"role": "admin"}, permission), permission)
            for role in ("manager", "viewer"):
                with self.subTest(role=role, permission=permission):
                    self.assertFalse(has_permission({"role": role}, permission))

    def test_manager_still_uploads_and_edits_manual_values(self):
        for permission in ("upload_meta", "edit_reports", "view_reports", "view_fb_ads", "export_reports"):
            self.assertTrue(has_permission({"role": "manager"}, permission), permission)

    @patch.object(paid, "save_paid_from_ads_api")
    def test_manager_cannot_reload_paid_from_meta(self, api):
        with self.assertRaises(PermissionError):
            paid.refresh_paid_from_ads_api("2026-11-01", "2026-11-30", {"role": "manager", "username": "m"})
        api.assert_not_called()


class SharedFilterTests(unittest.TestCase):
    def setUp(self):
        self.state = {}
        patcher = patch.object(shared.st, "session_state", self.state)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_month_chosen_on_one_page_becomes_date_range_on_another(self):
        shared.remember_month("2026-11")
        self.assertEqual(shared.shared_date_range(date(2026, 1, 1), date(2026, 1, 2)), (date(2026, 11, 1), date(2026, 11, 30)))

    def test_partial_range_is_kept_while_its_month_stays_selected(self):
        shared.remember_date_range(date(2026, 11, 3), date(2026, 11, 10))
        self.assertEqual(self.state["filter_periods"], ["2026-11"])
        self.assertEqual(shared.shared_month("2026-01"), "2026-11")
        self.assertEqual(shared.shared_date_range(date(2026, 1, 1), date(2026, 1, 2)), (date(2026, 11, 3), date(2026, 11, 10)))
        shared.remember_month("2026-10")
        self.assertEqual(shared.shared_date_range(date(2026, 1, 1), date(2026, 1, 2)), (date(2026, 10, 1), date(2026, 10, 31)))

    def test_range_is_capped_to_max_date(self):
        shared.remember_month("2026-12")
        self.assertEqual(shared.shared_date_range(date(2026, 1, 1), date(2026, 1, 2), max_until=date(2026, 12, 1)),
                         (date(2026, 12, 1), date(2026, 12, 1)))

    def test_region_choice_is_shared_and_kept_for_pages_without_it(self):
        self.state["filter_accounts"] = ["novakid_de", "novakid_france"]
        self.state["w"] = ["novakid_israel"]
        shared.remember_shared_accounts("w", ["novakid_de", "novakid_israel"])
        self.assertEqual(self.state["filter_accounts"], ["novakid_israel", "novakid_france"])

    def test_single_region_picker_follows_shared_choice(self):
        self.state["filter_accounts"] = ["novakid_france", "novakid_de"]
        self.assertEqual(shared.shared_single_account(["novakid_de", "novakid_israel"]), "novakid_de")
        shared.remember_single_account("novakid_israel")
        self.assertEqual(self.state["filter_accounts"], ["novakid_israel"])
        self.assertEqual(shared.shared_single_account(["novakid_de", "novakid_israel"]), "novakid_israel")
        shared.remember_single_account(None)
        self.assertIsNone(shared.shared_single_account(["novakid_de", "novakid_israel"]))
        self.assertEqual(self.state["filter_accounts"], ["novakid_israel"])


if __name__ == "__main__":
    unittest.main()
