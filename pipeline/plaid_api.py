"""Plaid's REST API over the standard library only (no plaid-python, no Flask, no venv).

Credentials come from env vars (PLAID_CLIENT_ID / PLAID_SECRET / PLAID_ENV) or the macOS Keychain
(service "household-plaid"). They are never written to the data folder.
"""
import http.client
import json
import socket
import subprocess
import time
import urllib.error
import urllib.request

from . import store

HOSTS = {
    "sandbox": "https://sandbox.plaid.com",
    "trial": "https://production.plaid.com",  # Trial and Production share a host; the secret decides which you get
    "production": "https://production.plaid.com",
}
KEYCHAIN_SERVICE = "household-plaid"
urlopen = urllib.request.urlopen  # tests replace this
sleep = time.sleep


class PlaidError(Exception):
    def __init__(self, code, message="", status=None):
        super().__init__("%s: %s" % (code, message))
        self.code, self.message, self.status = code, message, status


def _keychain_get(account):
    try:
        r = subprocess.run(["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", account, "-w"],
                           capture_output=True, text=True)
    except FileNotFoundError:  # not macOS
        return None
    return r.stdout.strip() or None if r.returncode == 0 else None


def keychain_has():
    """Whether each credential exists in the Keychain, without reading its value."""
    out = {}
    for account in ("client_id", "secret"):
        try:
            r = subprocess.run(["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", account], capture_output=True)
            out[account] = r.returncode == 0
        except FileNotFoundError:
            out[account] = False
    return out


def save_credentials(client_id, secret, env="trial"):
    """Store in the Keychain. (`security` takes the value as an argument, visible in `ps` for a moment on this Mac only.)"""
    for account, value in (("client_id", client_id), ("secret", secret)):
        subprocess.run(["security", "add-generic-password", "-U", "-s", KEYCHAIN_SERVICE, "-a", account, "-w", value],
                       check=True, capture_output=True)
    cfg = store.config()
    cfg["plaid_env"] = env
    store.write_json(store.path("config.json"), cfg, indent=1)


def credentials():
    import os
    cid, sec = os.environ.get("PLAID_CLIENT_ID"), os.environ.get("PLAID_SECRET")
    if not (cid and sec):
        cid, sec = _keychain_get("client_id"), _keychain_get("secret")
    env = (os.environ.get("PLAID_ENV") or store.config().get("plaid_env") or "trial").lower()
    if not (cid and sec):
        raise PlaidError("NO_CREDENTIALS", "Plaid client id and secret are not set up. Run: python3 -m pipeline setup")
    if env not in HOSTS:
        raise PlaidError("BAD_ENV", "plaid_env %r must be sandbox, trial or production" % env)
    return {"client_id": cid, "secret": sec, "env": env}


def wait_for_network(host="production.plaid.com", timeout=300):
    """launchd and wake-from-sleep can start a run before DNS is back."""
    deadline = time.time() + timeout
    while True:
        try:
            socket.getaddrinfo(host, 443)
            return True
        except OSError:
            if time.time() > deadline:
                return False
            sleep(10)


def call(endpoint, payload=None, creds=None, retries=3, timeout=90):
    """POST to Plaid. Retries connection resets, timeouts, 429 and 5xx with backoff; 4xx raises PlaidError at once."""
    creds = creds or credentials()
    body = dict(payload or {}, client_id=creds["client_id"], secret=creds["secret"])
    req = urllib.request.Request(HOSTS[creds["env"]] + endpoint, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    last = None
    for attempt in range(retries + 1):
        try:
            with urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode())
        except urllib.error.HTTPError as e:
            raw = e.read().decode(errors="replace")
            try:
                err = json.loads(raw)
            except ValueError:
                err = {}
            if e.code == 429 or e.code >= 500:
                last = PlaidError(err.get("error_code", "HTTP_%d" % e.code), err.get("error_message", ""), e.code)
            else:
                raise PlaidError(err.get("error_code", "HTTP_%d" % e.code), err.get("error_message", raw[:200]), e.code)
        except (urllib.error.URLError, socket.timeout, ConnectionError, http.client.HTTPException, TimeoutError) as e:
            last = PlaidError("NETWORK", str(e))
        if attempt < retries:
            sleep(2 * (attempt + 1) ** 2)  # 2s, 8s, 18s
    raise last
