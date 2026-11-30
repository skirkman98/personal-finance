"""Whole-pipeline operations shared by the command line, the scheduler and the local service."""
import subprocess
import sys
from datetime import datetime

from . import export, plaid_api, store, sync


def write_status(ok, **extra):
    s = store.read_json(store.path("status.json"), {}) or {}
    now = datetime.now().isoformat(timespec="seconds")
    s.update(dict(extra, last_run=now, ok=ok))
    if ok:
        s["last_success"] = now
    store.write_json(store.path("status.json"), s, indent=1)


def notify(title, message):
    """macOS notification so a failed scheduled run is not silent. Best effort."""
    if sys.platform != "darwin":
        return
    esc = lambda t: t.replace("\\", "\\\\").replace('"', '\\"')
    subprocess.run(["osascript", "-e", 'display notification "%s" with title "%s"' % (esc(message), esc(title))], check=False)


def run_refresh(log=print, wait=True, notify_on_failure=False):
    """Plaid sync -> ledger -> categorize -> bundle. Returns {"ok", "errors", "counts"}. Raises store.Busy if wait=False and
    another process holds the data lock."""
    try:
        plaid_api.credentials()
    except plaid_api.PlaidError as e:
        if e.code != "NO_CREDENTIALS":
            raise
        s = store.read_json(store.path("status.json"), {}) or {}   # Plaid not set up: nothing to refresh, nothing to report
        s.update(last_run=datetime.now().isoformat(timespec="seconds"), ok=True, plaid="not set up", errors=[])
        store.write_json(store.path("status.json"), s, indent=1)
        return {"ok": True, "errors": [], "counts": {}, "skipped": "Plaid is not set up"}
    with store.lock(wait=wait):
        if not plaid_api.wait_for_network():
            res = {"ok": False, "errors": [{"institution": "-", "step": "network", "code": "NETWORK",
                                            "message": "production.plaid.com does not resolve"}], "counts": {}}
        else:
            res = sync.refresh(log)
            export.write(log)
        write_status(res["ok"], errors=res["errors"], counts=res["counts"],
                     failed_step=None if res["ok"] else "; ".join("%s/%s" % (e["institution"], e["step"]) for e in res["errors"]))
    if not res["ok"] and notify_on_failure:
        notify("Refresh failed", "Personal Finance refresh failed: %s" % "; ".join("%s/%s" % (e["institution"], e["step"]) for e in res["errors"])[:120])
    return res
