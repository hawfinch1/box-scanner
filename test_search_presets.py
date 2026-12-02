import copy
import json
import unittest
from unittest.mock import Mock, patch

import account_ui
import preset_ui
import search_presets as presets
from paper_client import AccountError
from streamlit.testing.v1 import AppTest


class PresetTests(unittest.TestCase):
    def test_multiple_names_default_and_legacy_fallback(self):
        original = {"scan_region": "kr", "unrelated": "preserve"}
        first = presets.save_named(original, "국내", {"scan_region": "kr"}, make_default=True)
        second = presets.save_named(first, "미국", {"scan_region": "us"})
        self.assertEqual(len(presets.library(second)["items"]), 2)
        self.assertEqual(presets.initial_settings(second)["scan_region"], "kr")
        self.assertEqual(second["unrelated"], "preserve")
        self.assertNotIn(presets.KEY, original)
        cleared = presets.set_default(second, None)
        self.assertEqual(presets.initial_settings(cleared)["scan_region"], "us")

    def test_overwrite_needs_explicit_choice_and_keeps_default_identity(self):
        saved = presets.save_named({}, "A", {"scan_min_days": 10}, make_default=True)
        with self.assertRaises(ValueError):
            presets.save_named(saved, " A ", {"scan_min_days": 20})
        updated = presets.save_named(saved, "A", {"scan_min_days": 20}, overwrite=True)
        self.assertEqual(presets.library(saved)["default_id"], presets.library(updated)["default_id"])
        self.assertEqual(presets.initial_settings(updated)["scan_min_days"], 20)
        self.assertEqual(presets.initial_settings(saved)["scan_min_days"], 10)

    def test_empty_name_and_limit(self):
        for name in (" ", "a"*41):
            with self.assertRaises(ValueError): presets.save_named({}, name, {})
        doc = {}
        for i in range(presets.LIMIT): doc = presets.save_named(doc, str(i), {})
        with self.assertRaises(ValueError): presets.save_named(doc, "extra", {})
        self.assertEqual(len(presets.library(presets.save_named(doc, "0", {}, overwrite=True))["items"]), presets.LIMIT)

    def test_full_library_fits_existing_database_limit(self):
        settings = copy.deepcopy(account_ui.SETTING_DEFAULTS)
        settings.update(scan_ma_periods=[5,10,20,60,120], history_chart_ma=[5,10,20,60,120,240],
                        scan_basis="고가·저가(꼬리 포함)")
        doc = {}
        for i in range(presets.LIMIT):
            doc = presets.save_named(doc, str(i)+"가"*39, settings)
        self.assertLess(len(json.dumps(doc, ensure_ascii=False).encode("utf-8")), 16000)
        client = Mock()
        with self.assertRaises(ValueError):
            preset_ui.write_document(client, "a", {"oversized": "가"*6000})
        client.save_settings.assert_not_called()

    def test_bad_library_and_missing_default_are_ignored(self):
        for malformed in (None, [], {"version": 2}, {"version": 1, "items": None}):
            self.assertEqual(presets.library({presets.KEY: malformed})["items"], [])
        with self.assertRaises(ValueError): presets.set_default({}, "absent")

    def test_restore_validates_default_values_and_does_not_run_scan(self):
        doc = presets.save_named({"scan_region": "kr"}, "US", {
            "scan_region": "us", "scan_min_days": 200, "main_run": True,
            "history_count": 2500}, make_default=True)
        state = {}
        with patch.object(account_ui.st, "session_state", state):
            account_ui.restore_settings(doc)
        self.assertEqual(state["scan_region"], "us")
        self.assertEqual(state["scan_min_days"], 10)
        self.assertEqual(state["history_count"], 2500)
        self.assertNotIn("main_run", state)
        self.assertEqual(state["paper_condition_document"], doc)

    def test_legacy_save_preserves_named_conditions_and_failed_write_local_state(self):
        doc = presets.save_named({}, "A", {"scan_region": "kr"}, make_default=True)
        client = Mock()
        client.rows.return_value = [{"settings": doc}]
        state = {"paper_condition_document": copy.deepcopy(doc)}
        with patch.object(preset_ui.st, "session_state", state):
            preset_ui.save_current(client, "user-a", {"scan_region": "us"})
            written = client.save_settings.call_args.args
            self.assertEqual(written[0], "user-a")
            self.assertEqual(presets.library(written[1]), presets.library(doc))
            previous = copy.deepcopy(state)
            client.save_settings.side_effect = AccountError("write failed")
            with self.assertRaises(AccountError):
                preset_ui.write_document(client, "user-a", {})
            self.assertEqual(state, previous)


class PresetScreenTests(unittest.TestCase):
    def app(self, client):
        app = AppTest.from_file("app.py", default_timeout=15)
        app.session_state["paper_auth"] = {"user": {"id": "test-user"}}
        return app

    def test_save_apply_and_default_on_real_scan_screen(self):
        client = Mock()
        document = {}
        client.rows.side_effect = lambda *a, **k: [{"settings": copy.deepcopy(document)}]
        def write(uid, value):
            self.assertEqual(uid, "test-user")
            document.clear()
            document.update(copy.deepcopy(value))
        client.save_settings.side_effect = write
        with patch("browser_auth.sync"), patch.object(preset_ui, "AccountClient", return_value=client):
            app = self.app(client).run()
            self.assertFalse(app.exception)
            app.slider(key="scan_min_days").set_value(25).run()
            next(x for x in app.text_input if x.label == "조건 이름").set_value("내 국내조건")
            next(x for x in app.checkbox if x.label == "다음 접속 시 기본 조건으로 사용").check()
            next(x for x in app.button if x.label == "현재 조건 저장").click().run()
            self.assertFalse(app.exception)
            self.assertEqual(presets.initial_settings(document)["scan_min_days"], 25)
            app.slider(key="scan_min_days").set_value(10).run()
            app.button(key="preset_apply").click().run()
            self.assertFalse(app.exception)
            self.assertEqual(app.slider(key="scan_min_days").value, 25)
            self.assertFalse(app.button(key="main_run").value)
            app.radio(key="scan_region").set_value("us").run()
            next(x for x in app.text_input if x.label == "조건 이름").set_value("미국조건")
            next(x for x in app.checkbox if x.label == "다음 접속 시 기본 조건으로 사용").uncheck()
            next(x for x in app.button if x.label == "현재 조건 저장").click().run()
            self.assertFalse(app.exception)
            self.assertEqual(len(presets.library(document)["items"]), 2)
            us_id = next(x["id"] for x in presets.library(document)["items"] if x["name"] == "미국조건")
            app.selectbox(key="paper_condition_choice").select(us_id).run()
            app.button(key="preset_default").click().run()
            self.assertFalse(app.exception)
            # A new server session receives the account document, as login restore does.
            reopened = self.app(client)
            reopened.session_state["paper_restore_settings"] = copy.deepcopy(document)
            reopened.run()
            self.assertFalse(reopened.exception)
            self.assertEqual(reopened.slider(key="scan_min_days").value, 25)
            self.assertEqual(reopened.radio(key="scan_region").value, "us")
            self.assertFalse(reopened.button(key="main_run").value)


if __name__ == "__main__":
    unittest.main()
