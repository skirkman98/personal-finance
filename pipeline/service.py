"""The local service: serves the app and runs refresh, import, setup and bank linking on this Mac.

    python3 -m pipeline serve        ->  http://127.0.0.1:8765

Security model (this process can read bank data and use Plaid credentials, so a web page must never be able to drive it):
  * binds 127.0.0.1 only (a phone reaches it through `tailscale serve` on this Mac; see `phone` in __main__.py)
  * Host header must be 127.0.0.1 or localhost (blocks DNS rebinding)
  * a browser's cross-origin requests are refused (Origin and Sec-Fetch-Site checks), and no CORS headers are ever sent
  * every /api call needs the per-run token, which only a same-origin page can fetch from /api/session
  * no response ever contains an access token, the Plaid secret or the Anthropic key
  * a statement is sent to Anthropic only when the person drops one on Home (see extract.py)
"""
import hmac
import json
import os
import secrets
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from . import __version__, categorize, dedup, export, extract, importer, ledger, linking, plaid_api, run, store

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(HERE, "web")
APP = os.path.join(os.path.dirname(HERE), "app")
MAX_BODY = 40 * 1024 * 1024
PAGES = {"/": "finance.html", "/networth": "finance.html", "/spending": "finance.html", "/finance": "finance.html",
         "/retirement": "retirement.html"}  # the four tabs: Home, Net Worth and Spending are one page that reads its tab from the address
TYPES = {".html": "text/html; charset=utf-8", ".webmanifest": "application/manifest+json", ".js": "text/javascript", ".css": "text/css", ".json": "application/json",
         ".png": "image/png", ".svg": "image/svg+xml", ".ico": "image/x-icon"}


def valid_remote_host(h):
    """Only a Tailscale machine name: reachable by your own devices, never an open web address."""
    import re
    return bool(re.fullmatch(r"[a-z0-9][a-z0-9-]*(\.[a-z0-9-]+)*\.ts\.net", str(h).lower()))


class Refresh:
    """One background refresh at a time, with a log the app can poll."""

    def __init__(self, runner):
        self.runner, self.lock = runner, threading.Lock()
        self.running, self.log, self.result, self.started = False, [], None, None

    def start(self):
        with self.lock:
            if self.running:
                return False
            self.running, self.log, self.result = True, [], None
            threading.Thread(target=self._work, daemon=True).start()
            return True

    def _work(self):
        try:
            self.result = self.runner(self.log.append)
        except store.Busy:
            self.result = {"ok": False, "errors": [{"institution": "-", "step": "busy", "code": "BUSY",
                                                    "message": "A scheduled refresh is running. Try again in a minute."}]}
        except Exception as e:  # never let a bug leave the app waiting forever
            self.result = {"ok": False, "errors": [{"institution": "-", "step": "refresh", "code": "ERROR", "message": str(e)}]}
        finally:
            self.running = False

    def state(self):
        return {"running": self.running, "log": self.log[-60:], "result": self.result}


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port, app_dir=APP, runner=None):
        super().__init__(("127.0.0.1", port), Handler)
        self.port, self.app_dir = self.server_address[1], app_dir
        self.token = secrets.token_urlsafe(32)
        self.demo = False   # in memory only: a restart always returns to the real data
        self.refresh = Refresh(runner or (lambda log: run.run_refresh(log, wait=False)))


class Handler(BaseHTTPRequestHandler):
    server_version = "Household"

    def log_message(self, *a):  # keep the terminal quiet; nothing here is worth logging
        pass

    # ---- plumbing ----
    def _send(self, code, body=b"", ctype="application/json", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _err(self, status, message, **extra):
        self._send(status, dict({"error": message}, **extra))

    def _remote_hosts(self):
        """Tailscale names (NAME.ts.net) the person has allowed for phone access: see `python3 -m pipeline phone`."""
        return {h.lower() for h in (store.config().get("remote_hosts") or []) if valid_remote_host(h)}

    def _local_only(self, api=True):
        """Host is always checked. Origin / Sec-Fetch-Site are enforced on /api calls (the only place a hostile web page could
        do harm); merely loading a page cannot read or change anything, because every API call still needs the token."""
        port = self.server.port
        host = (self.headers.get("Host") or "").lower()
        remote = self._remote_hosts()      # reached through `tailscale serve`, which forwards the original host name
        if host not in ("127.0.0.1:%d" % port, "localhost:%d" % port) and host not in remote:
            self._err(400, "bad host")
            return False
        if not api:
            return True
        origin = self.headers.get("Origin")
        if origin and origin not in ("http://127.0.0.1:%d" % port, "http://localhost:%d" % port) and origin not in {"https://" + h for h in remote}:
            self._err(403, "cross-origin request refused")
            return False
        site = self.headers.get("Sec-Fetch-Site")
        if site and site not in ("same-origin", "none"):
            self._err(403, "cross-site request refused")
            return False
        return True

    def _authorized(self):
        if not hmac.compare_digest(self.headers.get("X-Household-Token", ""), self.server.token):
            self._err(403, "missing or wrong token")
            return False
        return True

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            raise ValueError("body too large")
        try:
            return json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            raise ValueError("body is not valid JSON")

    # ---- routing ----
    def do_GET(self):
        path = urlparse(self.path).path
        if not self._local_only(api=path.startswith("/api/")):
            return
        if path.startswith("/api/"):
            if path != "/api/session" and not self._authorized():  # the session endpoint hands out the token
                return
            return self._api_get(path)
        if path == "/setup":
            return self._file(os.path.join(WEB, "setup.html"))
        if path == "/link":
            return self._file(os.path.join(WEB, "link.html"), csp_link=True)
        rel = PAGES.get(path.rstrip("/") or "/", path.lstrip("/"))
        full = os.path.realpath(os.path.join(self.server.app_dir, rel))
        root = os.path.realpath(self.server.app_dir)
        if not (full == root or full.startswith(root + os.sep)) or not os.path.isfile(full):
            return self._err(404, "not found")
        self._file(full)

    def do_POST(self):
        if not self._local_only():
            return
        path = urlparse(self.path).path
        if not path.startswith("/api/") or not self._authorized():
            return self._err(404, "not found") if not path.startswith("/api/") else None
        try:
            body = self._body()
        except ValueError as e:
            return self._err(400, str(e))
        try:
            self._api_post(path, body)
        except plaid_api.PlaidError as e:
            self._err(400, e.message or e.code, code=e.code)
        except extract.ExtractError as e:
            self._err(400, e.message, code=e.code)
        except store.Busy:
            self._err(409, "another refresh or import is running; try again in a minute", code="BUSY")
        except Exception as e:
            self._err(500, "%s: %s" % (type(e).__name__, e))

    def _file(self, full, csp_link=False):
        ctype = TYPES.get(os.path.splitext(full)[1], "application/octet-stream")
        extra = {}
        if ctype.startswith("text/html"):  # the app loads nothing from outside; only the Link page may use Plaid's script
            script = "'self' 'unsafe-inline' https://cdn.plaid.com" if csp_link else "'self' 'unsafe-inline'"
            frames = " frame-src https://cdn.plaid.com;" if csp_link else ""
            extra["Content-Security-Policy"] = ("default-src 'self'; script-src %s; style-src 'self' 'unsafe-inline'; "
                                                "img-src 'self' data: blob:; connect-src 'self' https://*.plaid.com;%s" % (script, frames))
        with open(full, "rb") as f:
            self._send(200, f.read(), ctype, extra)

    # ---- API ----
    def _api_get(self, path):
        if path == "/api/session":
            try:
                plaid_api.credentials()
                configured = True
            except plaid_api.PlaidError:
                configured = False
            return self._send(200, {"token": self.server.token, "configured": configured, "version": __version__, "demo": self.server.demo})
        if path == "/api/status":
            return self._send(200, {"status": store.read_json(store.path("status.json"), {}) or {},
                                    "refresh": self.server.refresh.state(), "items": linking.local_items()})
        if path == "/api/refresh":
            return self._send(200, self.server.refresh.state())
        if path == "/api/bundle":
            if self.server.demo:   # made-up accounts for exploring; the real data is never read or changed
                b = store.read_json(os.path.join(self.server.app_dir, "sample", "sample-bundle.json"))
                return self._send(200, b) if b else self._err(404, "no demo data installed")
            b = store.read_json(store.path("exports", "finance-bundle.json"))
            if b is None:
                return self._err(404, "no bundle yet; run a refresh")
            return self._send(200, b)
        if path == "/api/extract/key":
            return self._send(200, {"present": extract.key_present()})
        if path == "/api/dedup":
            if self.server.demo:
                return self._send(200, {"pairs": [], "typed": [], "plaid": []})
            history = store.read_json(store.path("balances", "history.json"), []) or []
            plaid, typed, choices = dedup.current(history, store.read_json(store.path("manual.json"), []) or [])
            return self._send(200, {"pairs": dedup.find(plaid, typed, choices), "typed": typed,
                                    "plaid": [{k: p[k] for k in ("src", "name", "institution", "balance", "kind")} for p in plaid]})
        if path == "/api/items":
            return self._send(200, {"items": linking.items_health()})
        if path == "/api/retirement-store":   # saved Retirement versions live in the data folder, not only in one browser
            if self.server.demo:
                return self._send(200, {"store": None})
            return self._send(200, {"store": store.read_json(store.path("retirement", "scenarios.json"))})
        self._err(404, "not found")

    def _api_post(self, path, body):
        if path == "/api/retirement-store":
            if self.server.demo:
                return self._err(409, "demo mode does not save", code="DEMO")
            s = body.get("store")
            if not isinstance(s, dict) or not isinstance(s.get("versions"), dict):
                return self._err(400, "expected a store with versions")
            p = store.path("retirement", "scenarios.json")
            old = store.read_json(p)
            if old and old.get("versions"):   # keep the previous copy so a bad save can be undone
                store.write_json(store.path("retirement", "scenarios.previous.json"), old)
            store.write_json(p, s, indent=1)
            return self._send(200, {"ok": True, "versions": len(s["versions"])})
        if path == "/api/demo":
            self.server.demo = bool(body.get("on"))
            return self._send(200, {"demo": self.server.demo})
        if self.server.demo and path in ("/api/refresh", "/api/import", "/api/link/token", "/api/link/exchange", "/api/setup",
                                         "/api/extract", "/api/extract/commit", "/api/extract/key", "/api/rules", "/api/dedup", "/api/account"):
            return self._err(409, "You are exploring demo data. Exit the demo first.", code="DEMO")
        if path == "/api/refresh":
            started = self.server.refresh.start()
            return self._send(202 if started else 200, dict(self.server.refresh.state(), started=started))
        if path == "/api/import":
            n = importer.import_transactions(body.get("accounts"), body.get("transactions"), body.get("source", "csv"),
                                             only_older=bool(body.get("only_older")), raw=body.get("raw"))
            return self._send(200, n)
        if path == "/api/setup":
            cid, secret = str(body.get("client_id", "")).strip(), str(body.get("secret", "")).strip()
            env = str(body.get("env", "trial")).strip().lower()
            if not cid or not secret or env not in plaid_api.HOSTS:
                return self._err(400, "client id, secret and a valid environment are required")
            # prove the keys work before storing them
            plaid_api.call("/institutions/get", {"count": 1, "offset": 0, "country_codes": ["US"]},
                           {"client_id": cid, "secret": secret, "env": env}, retries=1)
            plaid_api.save_credentials(cid, secret, env)
            return self._send(200, {"ok": True})
        if path == "/api/extract/key":
            k = str(body.get("key", "")).strip()
            if not k:
                return self._err(400, "paste your Anthropic API key")
            extract.check_key(k)          # prove it works before storing it
            extract.save_key(k)
            return self._send(200, {"ok": True})
        if path == "/api/extract":
            import base64
            name = str(body.get("name") or "statement")
            try:
                raw = base64.b64decode(body.get("data") or "", validate=True)
            except ValueError:
                return self._err(400, "file data is not valid base64")
            return self._send(200, extract.extract(name, raw))
        if path == "/api/extract/commit":
            sts, ch = body.get("statements"), body.get("choices")
            if not isinstance(sts, list) or not isinstance(ch, list) or len(sts) != len(ch):
                return self._err(400, "expected statements and one choice for each")
            accts, txns = extract.to_import(sts, ch)
            n = importer.import_transactions(accts, txns, "csv", only_older=bool(body.get("only_older")))
            return self._send(200, n)
        if path == "/api/dedup":     # "same account" or "two accounts"; only the choice is stored, so it can be reversed
            pid, same = str(body.get("id") or ""), body.get("same")
            if ">" not in pid or not isinstance(same, bool):
                return self._err(400, "expected an id and whether they are the same account")
            with store.lock():
                history = store.read_json(store.path("balances", "history.json"), []) or []
                plaid, typed, choices = dedup.current(history, store.read_json(store.path("manual.json"), []) or [])
                drop, _, keep = pid.partition(">")
                rows = dict({p["src"]: p for p in plaid}, **{m["id"]: m for m in typed})
                if drop not in rows or keep not in rows or drop == keep or not dedup.compatible(rows[drop]["kind"], rows[keep]["kind"]):
                    return self._err(400, "those two cannot be the same account: they are different kinds")
                cfg = store.config()
                cfg["dedup"] = dedup.choose(choices, pid, same, {m["id"] for m in typed})
                store.write_json(store.path("config.json"), cfg, indent=1)
                export.write()
            return self._send(200, {"ok": True})
        if path == "/api/account":   # rename or remove a typed-in account
            try:
                with store.lock():
                    importer.edit_account(str(body.get("id") or ""), body.get("name"), bool(body.get("remove")))
            except ValueError as e:
                return self._err(400, str(e))
            return self._send(200, {"ok": True})
        if path == "/api/rules":     # teach the app a merchant: one new rule, then everything is recategorized
            try:
                if body.get("dry_run"):
                    return self._send(200, categorize.add_rule(body.get("pattern"), body.get("category"), body.get("match", "contains"),
                                                               ledger.Ledger.load().active(), dry_run=True))
                with store.lock():
                    led = ledger.Ledger.load()
                    res = categorize.add_rule(body.get("pattern"), body.get("category"), body.get("match", "contains"), led.rows)
                    led.save()
                    try:
                        export.write()
                    except RuntimeError:
                        pass
                return self._send(200, res)
            except categorize.RuleError as e:
                return self._err(400, str(e), code="BAD_RULE")
        if path == "/api/open-in-safari":   # lets Home offer "Open in Safari", the first step of Safari's Add to Dock
            if sys.platform != "darwin":
                return self._err(400, "Safari is only on a Mac")
            subprocess.run(["open", "-a", "Safari", "http://127.0.0.1:%d/" % self.server.port], check=False)
            return self._send(200, {"ok": True})
        if path == "/api/link/token":
            return self._send(200, {"link_token": linking.create_link_token(body.get("kind", "bank"), body.get("item_id"))})
        if path == "/api/link/exchange":
            with store.lock(wait=False):
                r = linking.add_item(body.get("public_token", ""), body.get("kind", "bank"), body.get("institution_name", ""))
            return self._send(200, r)
        self._err(404, "not found")


def serve(port=8765, open_browser=False):
    srv = None
    for p in range(port, port + 10):
        try:
            srv = Server(p)
            break
        except OSError:
            continue
    if srv is None:
        raise SystemExit("ports %d-%d are all busy" % (port, port + 9))
    url = "http://127.0.0.1:%d/" % srv.port
    store.write_json(store.path("service.json"), {"port": srv.port, "pid": os.getpid()})
    print("Personal Finance is running at %s  (Ctrl-C to stop)" % url)
    if open_browser:
        import subprocess
        subprocess.run(["open", url], check=False)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        srv.server_close()
