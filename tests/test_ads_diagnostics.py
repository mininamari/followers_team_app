from __future__ import annotations

import unittest
from datetime import date
from unittest.mock import patch

import pandas as pd

from integrations import ads_diagnostics as diagnostic

USER = {"role": "manager", "username": "maria"}


class DiagnosticsTests(unittest.TestCase):
    @patch.object(diagnostic, "_get_all_pages", return_value=[
        {"id": "act_20", "name": "Novakid Israel", "currency": "USD", "account_status": 2},
        {"id": "act_10", "name": "Main", "currency": "EUR", "account_status": 1},
        {"id": "act_20", "name": "Novakid Israel", "currency": "USD", "account_status": 2},
    ])
    def test_discovers_token_accounts_without_database_or_status_filter(self, get):
        accounts = diagnostic.list_accessible_cabinets(USER)
        self.assertEqual([a["id"] for a in accounts], ["act_10", "act_20"])
        self.assertEqual(accounts[1]["account_status"], 2)
        path, params = get.call_args.args
        self.assertEqual(path, "me/adaccounts")
        self.assertNotIn("filtering", params)
        self.assertEqual(params["limit"], 100)

    @patch.object(diagnostic, "get_ad_links", return_value={"preview_shareable_link": "https://fb.me/ad"})
    @patch.object(diagnostic, "get_ads_by_ids", return_value=[
        {"id": "1", "name": "Teacher partnership", "campaign": {"name": "Untagged campaign"}, "creative": {"thumbnail_url": "https://example.com/a.png"}},
        {"id": "2", "name": "Other", "campaign": {"name": "[r:fr] Campaign"}},
        {"id": "3", "name": "Zero"},
    ])
    @patch.object(diagnostic, "get_insights", return_value=[
        {"ad_id": "1", "spend": "10", "instagram_profile_follow": "4"},
        {"ad_id": "1", "spend": "5", "instagram_profile_follow": "3"},
        {"ad_id": "2", "spend": "6", "actions": [{"action_type": "like", "value": "50"}]},
        {"ad_id": "3", "spend": "1", "instagram_profile_follow": "0"},
    ])
    def test_preview_has_no_region_filter_and_preserves_missing_vs_zero(self, insights, details, links):
        result = diagnostic.inspect_cabinet("act_20", date(2026,10,1), date(2026,10,2), USER).set_index("ad_id")
        insights.assert_called_once_with("act_20", "2026-10-01", "2026-10-02")
        self.assertEqual(set(result.index), {"1", "2", "3"})
        self.assertEqual(result.loc["1", "followers"], 7)
        self.assertEqual(result.loc["1", "spend"], 15)
        self.assertEqual(result.loc["1", "campaign_name"], "Untagged campaign")
        self.assertEqual(result.loc["1", "preview_shareable_link"], "https://fb.me/ad")
        self.assertTrue(pd.isna(result.loc["2", "followers"]))
        self.assertIn("blank is not zero", result.loc["2", "api_note"])
        self.assertEqual(result.loc["3", "followers"], 0)

    @patch.object(diagnostic, "get_ad_links", return_value={"link_error": "Preview not accessible"})
    @patch.object(diagnostic, "get_ads_by_ids", return_value=[])
    @patch.object(diagnostic, "get_insights", return_value=[
        {"ad_id":"1","instagram_profile_follow":"4"}, {"ad_id":"1"}])
    def test_partial_metric_coverage_and_missing_details_stay_visible(self, *_):
        row = diagnostic.inspect_cabinet("act_20", date(2026,10,1), date(2026,10,2), USER).iloc[0]
        self.assertIsNone(row.followers)
        self.assertEqual(row.ad_name, "1")
        self.assertIn("Ad details", row.api_note)
        self.assertIn("Preview not accessible", row.api_note)

    @patch.object(diagnostic, "get_ads_by_ids")
    @patch.object(diagnostic, "get_insights", return_value=[])
    def test_empty_period_returns_empty_preview(self, insights, details):
        frame = diagnostic.inspect_cabinet("act_20", date(2026,10,1), date(2026,10,1), USER)
        self.assertTrue(frame.empty)
        self.assertIn("campaign_name", frame.columns)
        details.assert_not_called()

    @patch.object(diagnostic, "get_insights")
    @patch.object(diagnostic, "today_istanbul", return_value=date(2026,11,30))
    def test_invalid_periods_rejected_before_network(self, today, insights):
        for account, start, end in [("bad", date(2026,11,1), date(2026,11,1)),
                                    ("act_1",date(2026,11,2), date(2026,11,1)),
                                    ("act_1",date(2026,10,1), date(2026,11,30)),
                                    ("act_1",date(2026,12,1), date(2026,12,1))]:
            with self.subTest(account=account,start=start), self.assertRaises(ValueError):
                diagnostic.inspect_cabinet(account,start,end,USER)
        insights.assert_not_called()

    @patch.object(diagnostic, "_get_all_pages")
    @patch.object(diagnostic, "get_insights")
    def test_viewer_cannot_discover_or_request_data(self, insights, get):
        viewer = {"role":"viewer", "username":"v"}
        with self.assertRaises(PermissionError):
            diagnostic.list_accessible_cabinets(viewer)
        with self.assertRaises(PermissionError):
            diagnostic.inspect_cabinet("act_20",date(2026,10,1),date(2026,10,1),viewer)
        get.assert_not_called()
        insights.assert_not_called()


if __name__ == "__main__":
    unittest.main()
