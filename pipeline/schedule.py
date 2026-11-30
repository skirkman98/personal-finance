"""A LaunchAgent that refreshes at 06:00, 13:00 and 20:00. launchd runs a missed time when the Mac wakes."""
import os
import plistlib
import sys

LABEL = "com.household.refresh"
HOURS = (6, 13, 20)


def plist(python=None, repo=None, hours=HOURS, logs=None):
    repo = repo or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    logs = logs or os.path.expanduser("~/Library/Logs")
    env = {"HOUSEHOLD_DATA": os.environ["HOUSEHOLD_DATA"]} if os.environ.get("HOUSEHOLD_DATA") else {}
    d = {"Label": LABEL, "ProgramArguments": [python or sys.executable, "-m", "pipeline", "refresh"], "WorkingDirectory": repo,
         "RunAtLoad": False, "StartCalendarInterval": [{"Hour": h, "Minute": 0} for h in hours],
         "StandardOutPath": os.path.join(logs, "household-refresh.log"),
         "StandardErrorPath": os.path.join(logs, "household-refresh.err.log")}
    if env:
        d["EnvironmentVariables"] = env
    return d


def install():
    path = os.path.expanduser("~/Library/LaunchAgents/%s.plist" % LABEL)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        plistlib.dump(plist(), f)
    print("Wrote %s (not loaded). To start it:\n  launchctl bootstrap gui/$(id -u) %s\nTo stop it:\n  launchctl bootout gui/$(id -u) %s"
          % (path, path, path))
    return 0
