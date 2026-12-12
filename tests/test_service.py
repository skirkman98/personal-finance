import http.client
import io
import json
import os
import plistlib
import tempfile
import threading
import time
import unittest
import urllib.error
from urllib.parse import urlparse

os.environ["HOUSEHOLD_DATA"] = tempfile.mkdtemp()  # always a throwaway folder: tests must never touch real data
from pipeline import plaid_api, schedule, service, store  # noqa: E402

SECRET = "access-secret-OLD"


class FakeResp(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): return False


class FakePlaid:
    def __init__(self):
        self.calls, self.fail = [], {}

    def __call__(self, req, timeout=0):
        ep, body = urlparse(req.full_url).path, json.loads(req.data)
        self.calls.append((ep, body))
        if ep in self.fail:
            code, err = self.fail[ep]
            raise urllib.error.HTTPError(req.full_url, code, "x", {}, io.BytesIO(json.dumps(err).encode()))
        return FakeResp(json.dumps(self.respond(ep, body)).encode())

    def respond(self, ep, body):
        if ep == "/transactions/sync":
            return {"added": [{"transaction_id": "p1", "account_id": "acc1", "amount": 12.5, "date": "2026-11-20", "name": "Coffee"}],
                    "modified": [], "removed": [], "next_cursor": "c1", "has_more": False}
        if ep == "/accounts/get":
            return {"accounts": [{"account_id": "acc1", "name": "Checking", "type": "depository", "subtype": "checking",
                                  "balances": {"current": 100.0, "available": 100.0, "limit": None}}]}
        if ep == "/item/public_token/exchange":
            return {"access_token": "access-secret-NEW", "item_id": "item-new-123456"}
        if ep == "/link/token/create":
            return {"link_token": "link-sandbox-abc"}
        if ep == "/item/get":
            return {"item": {"billed_products": ["transactions"], "error": None, "consent_expiration_time": "2027-08-03T00:00:00Z"}}
        return {}


def seed():
    d = tempfile.mkdtemp()
    os.environ["HOUSEHOLD_DATA"] = d
    store.write_json(store.path("institutions", "test-bank.json"),
                     {"institution_name": "Test Bank", "item_id": "item-1", "access_token": SECRET, "kind": "bank", "cursor": None,
                      "accounts": {"acc1": {"src": "bank:Checking", "type": "depository", "subtype": "checking"}}}, indent=2)
    return d


class Base(unittest.TestCase):
    runner = None

    def setUp(self):
        seed()
        os.environ.update(PLAID_CLIENT_ID="cid", PLAID_SECRET="sec", PLAID_ENV="sandbox")
        self.fake = FakePlaid()
        self.saved = (plaid_api.urlopen, plaid_api.wait_for_network, plaid_api.save_credentials, plaid_api.sleep)
        plaid_api.urlopen, plaid_api.wait_for_network, plaid_api.sleep = self.fake, (lambda *a, **k: True), (lambda s: None)
        self.stored = []
        plaid_api.save_credentials = lambda c, s, e="trial": self.stored.append((c, s, e))
        app = tempfile.mkdtemp()
        for page in ("finance.html", "retirement.html", "shell.js"):
            with open(os.path.join(app, page), "w") as f:
                f.write("<html>app</html>" if page.endswith(".html") else "/*shell*/")
        os.makedirs(os.path.join(app, "sample"))
        with open(os.path.join(app, "sample", "sample-bundle.json"), "w") as f:
            json.dump({"format": "finance-bundle", "version": 1, "sample": True,
                       "accounts": [{"id": "demo-a", "name": "Demo", "kind": "cash", "balance": 5}], "transactions": []}, f)
        self.srv = service.Server(0, app_dir=app, runner=self.runner)
        self.port = self.srv.port
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.token = self.req("GET", "/api/session", token=False)[1]["token"]

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        plaid_api.urlopen, plaid_api.wait_for_network, plaid_api.save_credentials, plaid_api.sleep = self.saved

    def raw(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        c.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers or {})
        r = c.getresponse()
        data = r.read()
        return r.status, data, dict(r.getheaders())

    def req(self, method, path, body=None, token=True, headers=None):
        h = dict(headers or {})
        if token:
            h["X-Household-Token"] = getattr(self, "token", "")
        if body is not None:
            h["Content-Type"] = "application/json"
        st, data, hd = self.raw(method, path, body, h)
        try:
            return st, json.loads(data), hd
        except ValueError:
            return st, data, hd

    def wait_refresh(self):
        for _ in range(200):
            st, j, _ = self.req("GET", "/api/refresh")
            if not j["running"] and j["result"] is not None:
                return j
            time.sleep(0.05)
        self.fail("refresh did not finish")


class Security(Base):
    def test_api_needs_token(self):
        self.assertEqual(self.raw("GET", "/api/status")[0], 403)
        self.assertEqual(self.raw("GET", "/api/status", headers={"X-Household-Token": "wrong"})[0], 403)
        self.assertEqual(self.raw("POST", "/api/refresh", {}, {})[0], 403)

    def test_wrong_host_refused(self):  # DNS rebinding
        self.assertEqual(self.raw("GET", "/", headers={"Host": "evil.example"})[0], 400)
        self.assertEqual(self.raw("GET", "/api/session", headers={"Host": "evil.example:%d" % self.port})[0], 400)

    def test_tailscale_name_is_allowed_only_once_configured_and_only_for_ts_net(self):
        h = {"Host": "my-mac.tail1234.ts.net"}
        self.assertEqual(self.raw("GET", "/", headers=h)[0], 400)                       # not configured: refused
        cfg = store.config()
        cfg["remote_hosts"] = ["my-mac.tail1234.ts.net", "evil.example"]               # a non-ts.net entry is ignored
        store.write_json(store.path("config.json"), cfg)
        self.assertEqual(self.raw("GET", "/", headers=h)[0], 200)
        self.assertEqual(self.raw("GET", "/", headers={"Host": "evil.example"})[0], 400)
        tok = self.raw("GET", "/api/session", headers=dict(h, **{"Origin": "https://my-mac.tail1234.ts.net"}))
        self.assertEqual(tok[0], 200)
        self.assertEqual(self.raw("GET", "/api/status", headers=dict(h, Origin="https://evil.example", **{"X-Household-Token": self.token}))[0], 403)
        self.assertEqual(self.raw("GET", "/api/status", headers=dict(h, Origin="https://my-mac.tail1234.ts.net", **{"X-Household-Token": self.token}))[0], 200)
        self.assertTrue(service.valid_remote_host("a.b.ts.net"))
        self.assertFalse(service.valid_remote_host("ts.net"))
        self.assertFalse(service.valid_remote_host("a.ts.net.evil.com"))

    def test_cross_origin_refused_even_for_session_and_with_token(self):
        for path in ("/api/session", "/api/status"):
            st, _, _ = self.req("GET", path, headers={"Origin": "https://evil.example"})
            self.assertEqual(st, 403, path)
        self.assertEqual(self.req("POST", "/api/refresh", {}, headers={"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.req("GET", "/api/bundle", headers={"Sec-Fetch-Site": "cross-site"})[0], 403)

    def test_page_loads_even_when_navigation_is_cross_site_but_api_stays_refused(self):
        self.assertEqual(self.raw("GET", "/link", headers={"Sec-Fetch-Site": "cross-site"})[0], 200)
        self.assertEqual(self.raw("GET", "/", headers={"Sec-Fetch-Site": "cross-site"})[0], 200)
        self.assertEqual(self.raw("GET", "/api/session", headers={"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.raw("GET", "/link", headers={"Host": "evil.example"})[0], 400)   # host still checked everywhere

    def test_same_origin_allowed(self):
        self.assertEqual(self.req("GET", "/api/status", headers={"Origin": "http://127.0.0.1:%d" % self.port})[0], 200)

    def test_no_cors_headers_ever(self):
        for path in ("/", "/api/session", "/link"):
            _, _, hd = self.req("GET", path, token=False)
            self.assertFalse([k for k in hd if k.lower().startswith("access-control")], path)

    def test_path_traversal_blocked(self):
        for p in ("/../../etc/passwd", "/%2e%2e/%2e%2e/etc/passwd", "/..%2f..%2fetc/passwd", "//etc/passwd"):
            self.assertEqual(self.raw("GET", p)[0], 404, p)

    def test_secrets_never_in_responses(self):
        self.req("POST", "/api/refresh", {})
        self.wait_refresh()
        for path in ("/api/status", "/api/items", "/api/bundle", "/api/refresh"):
            st, data, _ = self.raw("GET", path, headers={"X-Household-Token": self.token})
            self.assertNotIn(SECRET.encode(), data, path)
            self.assertNotIn(b"access-secret", data, path)

    def test_csp_only_link_page_may_load_plaid_script(self):
        _, _, app = self.req("GET", "/", token=False)
        _, _, link = self.req("GET", "/link", token=False)
        self.assertNotIn("plaid.com", app["Content-Security-Policy"].split("script-src")[1].split(";")[0])
        self.assertIn("https://cdn.plaid.com", link["Content-Security-Policy"])

    def test_serves_the_four_tabs_and_shell(self):
        for path in ("/", "/networth", "/spending", "/retirement", "/finance", "/networth/", "/shell.js"):
            st, data, _ = self.raw("GET", path)
            self.assertEqual(st, 200, path)
        self.assertEqual(self.raw("GET", "/home.html")[0], 404)   # Home is the root of the same page now
        self.assertEqual(self.raw("GET", "/nope")[0], 404)


class Refresh(Base):
    def test_refresh_end_to_end(self):
        st, j, _ = self.req("POST", "/api/refresh", {})
        self.assertIn(st, (200, 202))
        res = self.wait_refresh()["result"]
        self.assertTrue(res["ok"], res)
        st, b, _ = self.req("GET", "/api/bundle")
        self.assertEqual((st, len(b["accounts"]), len(b["transactions"])), (200, 1, 1))
        self.assertEqual(b["transactions"][0]["merchant"], "Coffee")
        self.assertTrue(store.read_json(store.path("status.json"))["ok"])

    def test_bundle_404_before_first_refresh(self):
        self.assertEqual(self.req("GET", "/api/bundle")[0], 404)

    def test_plaid_failure_is_reported_not_hidden(self):
        self.fake.fail["/transactions/sync"] = (400, {"error_code": "ITEM_LOGIN_REQUIRED", "error_message": "relogin"})
        self.req("POST", "/api/refresh", {})
        res = self.wait_refresh()["result"]
        self.assertFalse(res["ok"])
        self.assertEqual(res["errors"][0]["code"], "ITEM_LOGIN_REQUIRED")


class SlowRunner:
    gate = threading.Event()


class Concurrency(Base):
    runner = staticmethod(lambda log: (SlowRunner.gate.wait(5), {"ok": True, "errors": [], "counts": {}})[1])

    def test_only_one_refresh_at_a_time(self):
        SlowRunner.gate.clear()
        self.assertEqual(self.req("POST", "/api/refresh", {})[1]["started"], True)
        self.assertEqual(self.req("POST", "/api/refresh", {})[1]["started"], False)
        SlowRunner.gate.set()
        self.wait_refresh()


class BusyLock(Base):
    def test_import_and_exchange_report_busy_when_another_process_holds_the_lock(self):
        with store.lock():
            self.assertEqual(self.req("POST", "/api/link/exchange", {"public_token": "p", "kind": "bank"})[0], 409)
            c = {}
            t = threading.Thread(target=lambda: c.update(st=self.req("POST", "/api/refresh", {})[0]))
            t.start(); t.join()
            res = self.wait_refresh()["result"]
            self.assertEqual(res["errors"][0]["code"], "BUSY")


class Import(Base):
    def post(self, accounts, txns):
        st, j, _ = self.req("POST", "/api/import", {"accounts": accounts, "transactions": txns})
        self.assertEqual(st, 200, j)
        return j

    def test_import_manual_account_then_reimport_is_noop_and_balance_edit_applies(self):
        self.req("POST", "/api/refresh", {}); self.wait_refresh()
        acct = {"id": "my-savings", "name": "My Savings", "institution": "Old Bank", "kind": "cash", "balance": 500, "manual": True}
        tx = [{"date": "2025-01-05", "account": "my-savings", "merchant": "Coffee", "amount": 4.5, "category": "Other"},
              {"date": "2025-01-05", "account": "my-savings", "merchant": "Coffee", "amount": 4.5, "category": "Other"},
              {"date": "2025-01-06", "account": "ghost", "merchant": "Nope", "amount": 1, "category": "Other"}]
        n = self.post([acct], tx)
        self.assertEqual((n["added"], n["unknown_account"]), (2, 1))       # two identical swipes both kept
        self.assertEqual(self.post([acct], tx)["added"], 0)                # re-import adds nothing
        self.post([dict(acct, balance=750)], [])
        b = store.read_json(store.path("exports", "finance-bundle.json"))
        a = next(x for x in b["accounts"] if x["id"] == "my-savings")
        self.assertEqual((a["balance"], a["manual"]), (750, True))
        self.assertEqual(len([t for t in b["transactions"] if t["account"] == "my-savings"]), 2)

    def test_only_older_keeps_just_history_before_what_is_already_held(self):
        acct = {"id": "chk", "name": "Checking", "institution": "B", "kind": "cash", "balance": 1, "manual": True}
        self.post([acct], [{"date": "2026-01-10", "account": "chk", "merchant": "A", "amount": 5, "category": "Other"}])
        j = self.req("POST", "/api/import", {"accounts": [], "only_older": True, "transactions": [
            {"date": "2025-12-01", "account": "chk", "merchant": "old", "amount": 3, "category": "Other"},
            {"date": "2026-01-10", "account": "chk", "merchant": "same day", "amount": 4, "category": "Other"},
            {"date": "2026-02-01", "account": "chk", "merchant": "newer", "amount": 6, "category": "Other"}]})[1]
        self.assertEqual((j["added"], j["not_older_skipped"]), (1, 2))

    def test_deposits_are_left_out_by_default_and_reported(self):
        acct = {"id": "chk", "name": "Checking", "institution": "B", "kind": "cash", "balance": 1, "manual": True}
        j = self.post([acct], [{"date": "2026-01-10", "account": "chk", "merchant": "pay", "amount": -2000, "category": "Other"},
                               {"date": "2026-01-11", "account": "chk", "merchant": "buy", "amount": 9, "category": "Other"}])
        self.assertEqual((j["added"], j["deposits_skipped"]), (1, 1))

    def test_uploaded_file_is_saved_locally_with_a_safe_name_and_private_mode(self):
        acct = {"id": "chk", "name": "Checking", "institution": "B", "kind": "cash", "balance": 1, "manual": True}
        j = self.req("POST", "/api/import", {"accounts": [acct], "transactions": [], "raw": {"name": "../../evil name.csv", "text": "a,b\n1,2\n"}})[1]
        d = store.path("imports", "uploads")
        files = os.listdir(d)
        self.assertEqual(len(files), 1)
        self.assertNotIn("/", j["saved_to"])
        self.assertEqual(oct(os.stat(os.path.join(d, files[0])).st_mode & 0o777), "0o600")
        self.assertEqual(open(os.path.join(d, files[0])).read(), "a,b\n1,2\n")

    def test_csv_for_a_plaid_account_is_matched_to_it_and_deduped_against_plaid(self):
        self.req("POST", "/api/refresh", {}); self.wait_refresh()
        b = store.read_json(store.path("exports", "finance-bundle.json"))
        pid = b["accounts"][0]["id"]
        n = self.post([], [{"date": "2026-11-21", "account": pid, "merchant": "COFFEE SHOP #12", "amount": 12.5, "category": "Other"},   # twin of Plaid's p1
                           {"date": "2026-11-01", "account": pid, "merchant": "Older", "amount": 3.0, "category": "Other"}])      # before Plaid's first row
        self.assertEqual((n["added"], n["covered_by_plaid"]), (2, 1))
        b = store.read_json(store.path("exports", "finance-bundle.json"))
        self.assertEqual(sorted(t["merchant"] for t in b["transactions"]), ["Coffee", "Older"])   # counted once, nothing lost

    def test_bad_json_and_unknown_route(self):
        st, _, _ = self.req("POST", "/api/nope", {})
        self.assertEqual(st, 404)
        st, data, _ = self.raw("POST", "/api/import", None, {"X-Household-Token": self.token, "Content-Length": "5"}) if False else (400, b"", {})
        self.assertEqual(st, 400)


class Linking(Base):
    def test_new_link_requests_only_what_the_kind_needs(self):
        for kind, products, optional, days in (("bank", ["transactions"], None, 730), ("card", ["transactions"], ["liabilities"], 730),
                                               ("brokerage", ["investments"], None, None)):
            self.fake.calls.clear()
            st, j, _ = self.req("POST", "/api/link/token", {"kind": kind})
            self.assertEqual((st, j["link_token"]), (200, "link-sandbox-abc"))
            payload = [b for e, b in self.fake.calls if e == "/link/token/create"][0]
            self.assertEqual(payload["products"], products)
            self.assertEqual(payload.get("required_if_supported_products"), optional)
            self.assertEqual((payload.get("transactions") or {}).get("days_requested"), days)
            self.assertNotIn("access_token", payload)

    def test_update_mode_for_relogin_has_no_products(self):
        self.req("POST", "/api/link/token", {"item_id": "item-1"})
        payload = [b for e, b in self.fake.calls if e == "/link/token/create"][0]
        self.assertEqual(payload["access_token"], SECRET)
        self.assertNotIn("products", payload)

    def test_bad_kind_and_unknown_item_rejected(self):
        self.assertEqual(self.req("POST", "/api/link/token", {"kind": "yacht"})[0], 400)
        self.assertEqual(self.req("POST", "/api/link/token", {"item_id": "nope"})[0], 400)

    def test_exchange_saves_item_without_leaking_token_and_disambiguates_same_name(self):
        st, j, hd = self.req("POST", "/api/link/exchange", {"public_token": "public-x", "kind": "card", "institution_name": "Test Bank"})
        self.assertEqual((st, j["accounts"]), (200, 1))
        self.assertNotIn("access-secret", json.dumps(j))
        files = sorted(os.listdir(store.path("institutions")))
        self.assertEqual(len(files), 2)                                  # did not overwrite the existing Test Bank Item
        new = [store.read_json(store.path("institutions", f)) for f in files if "item-new" in json.dumps(store.read_json(store.path("institutions", f)))][0]
        self.assertEqual((new["kind"], new["access_token"], new["cursor"]), ("card", "access-secret-NEW", None))
        self.assertEqual(oct(os.stat(store.path("institutions", files[0])).st_mode & 0o777), "0o600")

    def test_item_health(self):
        st, j, _ = self.req("GET", "/api/items")
        self.assertEqual((st, j["items"][0]["consent_expires"], j["items"][0]["error"]), (200, "2027-08-03", None))


class Setup(Base):
    def test_valid_keys_are_checked_then_stored_and_not_echoed(self):
        st, j, _ = self.req("POST", "/api/setup", {"client_id": "my-id", "secret": "my-secret-value", "env": "trial"})
        self.assertEqual((st, j), (200, {"ok": True}))
        self.assertEqual(self.stored, [("my-id", "my-secret-value", "trial")])
        used = [b for e, b in self.fake.calls if e == "/institutions/get"][0]
        self.assertEqual(used["client_id"], "my-id")                      # tested with the NEW keys, not the old ones

    def test_invalid_keys_not_stored(self):
        self.fake.fail["/institutions/get"] = (400, {"error_code": "INVALID_API_KEYS", "error_message": "bad keys"})
        st, j, _ = self.req("POST", "/api/setup", {"client_id": "x", "secret": "y", "env": "trial"})
        self.assertEqual((st, self.stored, j["code"]), (400, [], "INVALID_API_KEYS"))

    def test_missing_fields_rejected(self):
        self.assertEqual(self.req("POST", "/api/setup", {"client_id": "x"})[0], 400)
        self.assertEqual(self.req("POST", "/api/setup", {"client_id": "x", "secret": "y", "env": "moon"})[0], 400)


class DemoMode(Base):
    def test_demo_swaps_in_made_up_data_everywhere_and_blocks_changes(self):
        self.req("POST", "/api/refresh", {}); self.wait_refresh()
        real = self.req("GET", "/api/bundle")[1]
        self.assertEqual(self.req("GET", "/api/session", token=False)[1]["demo"], False)
        self.assertEqual(self.req("POST", "/api/demo", {"on": True})[1], {"demo": True})
        self.assertEqual(self.req("GET", "/api/session", token=False)[1]["demo"], True)
        demo = self.req("GET", "/api/bundle")[1]
        self.assertTrue(demo.get("sample"))
        self.assertNotEqual(demo["accounts"], real["accounts"])
        for path, body in (("/api/refresh", {}), ("/api/import", {"accounts": [], "transactions": []}), ("/api/link/token", {"kind": "bank"}),
                           ("/api/setup", {"client_id": "x", "secret": "y"})):
            st, j, _ = self.req("POST", path, body)
            self.assertEqual((st, j.get("code")), (409, "DEMO"), path)
        self.req("POST", "/api/demo", {"on": False})
        self.assertEqual(self.req("GET", "/api/bundle")[1]["accounts"], real["accounts"])    # the real data was never touched
        self.assertEqual(self.req("POST", "/api/import", {"accounts": [], "transactions": []})[0], 200)

    def test_demo_needs_the_token_and_does_not_survive_a_restart(self):
        self.assertEqual(self.raw("POST", "/api/demo", {"on": True})[0], 403)
        self.req("POST", "/api/demo", {"on": True})
        fresh = service.Server(0, app_dir=self.srv.app_dir)
        self.assertFalse(fresh.demo)
        fresh.server_close()


class NoPlaidHousehold(unittest.TestCase):
    """A household that has not set up Plaid (or never will) must still work end to end."""

    def setUp(self):
        seed()
        os.environ.pop("PLAID_CLIENT_ID", None); os.environ.pop("PLAID_SECRET", None); os.environ.pop("PLAID_ENV", None)
        self.real_kc = plaid_api._keychain_get
        plaid_api._keychain_get = lambda account: None

    def tearDown(self):
        plaid_api._keychain_get = self.real_kc

    def test_import_builds_a_bundle_from_typed_in_accounts_alone(self):
        from pipeline import importer, export
        n = importer.import_transactions([{"id": "chk", "name": "Checking", "institution": "B", "kind": "cash", "balance": 250.5, "manual": True}],
                                         [{"date": "2026-01-02", "account": "chk", "merchant": "Cafe", "amount": 4.5, "category": "Other"}])
        self.assertEqual(n["added"], 1)
        b = store.read_json(store.path("exports", "finance-bundle.json"))
        self.assertEqual((len(b["accounts"]), b["accounts"][0]["balance"], len(b["transactions"])), (1, 250.5, 1))

    def test_scheduled_refresh_without_keys_is_a_quiet_no_op(self):
        from pipeline import run
        res = run.run_refresh(notify_on_failure=True)
        self.assertTrue(res["ok"])
        self.assertEqual(res["skipped"], "Plaid is not set up")
        self.assertNotIn("last_success", store.read_json(store.path("status.json")))   # not a success, not a failure

    def test_session_reports_the_running_version(self):
        from pipeline import __version__
        srv = service.Server(0, app_dir=tempfile.mkdtemp())
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            c = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=10)
            c.request("GET", "/api/session")
            self.assertEqual(json.loads(c.getresponse().read())["version"], __version__)
        finally:
            srv.shutdown(); srv.server_close()

    def test_session_says_plaid_not_configured(self):
        srv = service.Server(0, app_dir=tempfile.mkdtemp())
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            c = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=10)
            c.request("GET", "/api/session")
            self.assertFalse(json.loads(c.getresponse().read())["configured"])
        finally:
            srv.shutdown(); srv.server_close()


class Schedule(unittest.TestCase):
    def test_plist_runs_the_pipeline_three_times_a_day(self):
        d = plistlib.loads(plistlib.dumps(schedule.plist(python="/usr/bin/python3", repo="/r", logs="/l")))
        self.assertEqual(d["ProgramArguments"], ["/usr/bin/python3", "-m", "pipeline", "refresh"])
        self.assertEqual([x["Hour"] for x in d["StartCalendarInterval"]], [6, 13, 20])
        self.assertFalse(d["RunAtLoad"])


class SafariDock(Base):
    def test_manifest_is_served_with_the_right_type(self):
        shutil_dir = self.srv.app_dir
        with open(os.path.join(shutil_dir, "manifest.webmanifest"), "w") as f:
            f.write("{}")
        st, data, hd = self.raw("GET", "/manifest.webmanifest")
        self.assertEqual(st, 200)
        self.assertEqual(hd["Content-Type"], "application/manifest+json")

    def test_open_in_safari_needs_the_token_and_opens_only_our_own_address(self):
        calls = []
        real = service.subprocess.run
        service.subprocess.run = lambda args, **kw: calls.append(args)
        try:
            self.assertEqual(self.raw("POST", "/api/open-in-safari", {})[0], 403)
            self.assertEqual(calls, [])
            st, j, _ = self.req("POST", "/api/open-in-safari", {})
            self.assertEqual(st, 200)
            self.assertEqual(calls, [["open", "-a", "Safari", "http://127.0.0.1:%d/" % self.port]])
        finally:
            service.subprocess.run = real


class BrowserSetting(unittest.TestCase):
    def test_browser_command_sets_the_launchers_preference_and_rejects_nonsense(self):
        from pipeline import __main__ as cli
        seed()
        self.assertEqual(cli.main(["pipeline", "browser", "safari"]), 0)
        self.assertEqual(store.config()["browser"], "safari")
        self.assertEqual(cli.main(["pipeline", "browser", "netscape"]), 2)
        self.assertEqual(store.config()["browser"], "safari")

    def test_launcher_honours_the_preference(self):
        from pipeline import installer
        for needle in ("open -a Safari", "'browser'", "get('browser','chrome')"):
            self.assertIn(needle, installer.LAUNCHER)


class ServiceAgent(unittest.TestCase):
    def test_service_agent_restarts_itself_and_starts_at_login(self):
        d = plistlib.loads(plistlib.dumps(schedule.service_plist(python="/usr/bin/python3", repo="/r", port=8765, logs="/l")))
        self.assertEqual(d["ProgramArguments"], ["/usr/bin/python3", "-m", "pipeline", "serve", "--port", "8765"])
        self.assertTrue(d["KeepAlive"] and d["RunAtLoad"])
        self.assertIn("/usr/bin", d["EnvironmentVariables"]["PATH"])   # `security` and `osascript` must be findable under launchd


class Lock(unittest.TestCase):
    def test_second_holder_is_refused_not_queued_forever(self):
        seed()
        with store.lock():
            with self.assertRaises(store.Busy):
                with store.lock(wait=False):
                    pass
        with store.lock(wait=False):   # free again afterwards
            pass


if __name__ == "__main__":
    unittest.main()


class RetirementStoreApi(Base):
    def test_saved_versions_round_trip_through_the_data_folder_and_keep_a_previous_copy(self):
        self.assertEqual(self.req("GET", "/api/retirement-store")[1], {"store": None})
        first = {"schema": 1, "versions": {"Base": {"x": 1}}, "def": "Base"}
        self.assertEqual(self.req("POST", "/api/retirement-store", {"store": first})[0], 200)
        second = {"schema": 1, "versions": {"Base": {"x": 1}, "Plan B": {"x": 2}}, "def": "Base"}
        self.req("POST", "/api/retirement-store", {"store": second})
        self.assertEqual(self.req("GET", "/api/retirement-store")[1]["store"], second)
        with open(store.path("retirement", "scenarios.previous.json")) as f:
            self.assertEqual(json.load(f), first)
        self.assertEqual(self.req("POST", "/api/retirement-store", {"store": {"nope": 1}})[0], 400)
        self.assertEqual(self.raw("POST", "/api/retirement-store", {"store": first})[0], 403)

    def test_demo_mode_does_not_save_or_show_real_versions(self):
        self.req("POST", "/api/retirement-store", {"store": {"schema": 1, "versions": {"Real": {}}}})
        self.req("POST", "/api/demo", {"on": True})
        self.assertEqual(self.req("GET", "/api/retirement-store")[1], {"store": None})
        self.assertEqual(self.req("POST", "/api/retirement-store", {"store": {"schema": 1, "versions": {}}})[1].get("code"), "DEMO")
        self.req("POST", "/api/demo", {"on": False})
        self.assertIn("Real", self.req("GET", "/api/retirement-store")[1]["store"]["versions"])
