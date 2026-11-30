"""LaunchAgents for a household Mac.

  install-schedule   refresh at 06:00, 13:00 and 20:00 (launchd runs a missed time when the Mac wakes)
  install-service    keep the local app service running at login, at http://127.0.0.1:8765

Both write a plist into ~/Library/LaunchAgents and print the launchctl commands. Neither loads anything by itself.
"""
import os
import plistlib
import sys

REFRESH_LABEL = "com.household.refresh"
SERVICE_LABEL = "com.household.service"
LABEL = REFRESH_LABEL  # kept for older callers
HOURS = (6, 13, 20)


def _python():
    return "/usr/bin/python3" if os.path.exists("/usr/bin/python3") else sys.executable  # the shim survives Command Line Tools updates


def _stable_repo(repo):
    """Installed copies are reached through <app home>/current. Keep that path in the plist (not the version folder it resolves
    to), so an update that moves the symlink takes effect when the service restarts."""
    from . import update
    cur = os.path.join(update.app_home(), "current")
    if os.path.islink(cur) and os.path.realpath(cur) == os.path.realpath(repo):
        return cur
    return repo


def _base(label, args, repo, logs, stem):
    repo = _stable_repo(repo or os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    logs = logs or os.path.expanduser("~/Library/Logs")
    d = {"Label": label, "ProgramArguments": args, "WorkingDirectory": repo,
         "StandardOutPath": os.path.join(logs, stem + ".log"), "StandardErrorPath": os.path.join(logs, stem + ".err.log"),
         "EnvironmentVariables": {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}}
    if os.environ.get("HOUSEHOLD_DATA"):
        d["EnvironmentVariables"]["HOUSEHOLD_DATA"] = os.environ["HOUSEHOLD_DATA"]
    return d


def plist(python=None, repo=None, hours=HOURS, logs=None):
    d = _base(REFRESH_LABEL, [python or _python(), "-m", "pipeline", "refresh"], repo, logs, "household-refresh")
    d["RunAtLoad"] = False
    d["StartCalendarInterval"] = [{"Hour": h, "Minute": 0} for h in hours]
    return d


def service_plist(python=None, repo=None, port=8765, logs=None):
    d = _base(SERVICE_LABEL, [python or _python(), "-m", "pipeline", "serve", "--port", str(port)], repo, logs, "household-service")
    d["RunAtLoad"] = True
    d["KeepAlive"] = True
    return d


def agents_dir():
    return os.environ.get("HOUSEHOLD_LAUNCHAGENTS") or os.path.expanduser("~/Library/LaunchAgents")


def _write(label, data, quiet=False):
    path = os.path.join(agents_dir(), "%s.plist" % label)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        plistlib.dump(data, f)
    if not quiet:
        print("Wrote %s (not loaded). To start it:\n  launchctl bootstrap gui/$(id -u) %s\nTo stop it:\n  launchctl bootout gui/$(id -u) %s"
              % (path, path, path))
    return path


def install(quiet=False):
    _write(REFRESH_LABEL, plist(), quiet)
    return 0


def install_service(quiet=False):
    _write(SERVICE_LABEL, service_plist(), quiet)
    return 0
