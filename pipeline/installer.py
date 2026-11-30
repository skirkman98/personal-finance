"""Install Personal Finance on a Mac: the Dock app, the background service and the scheduled refresh. Safe to run again.

    python3 -m pipeline install        (run from the installed copy: <app home>/current)
    python3 -m pipeline uninstall      removes the app, the agents and the installed code; the data folder is never touched

Environment overrides, used by tests: HOUSEHOLD_APPS_DIR, HOUSEHOLD_APP_HOME, HOUSEHOLD_LAUNCHAGENTS, HOUSEHOLD_NO_LAUNCHD=1.
"""
import json
import os
import plistlib
import shutil
import subprocess
import tempfile
import time
import urllib.request

from . import __version__, schedule, store, update

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_NAME = "Personal Finance"
OLD_APP_NAMES = ("Household",)   # earlier name of the Dock app, removed when the renamed one is built
LAUNCHER = r'''-- Personal Finance launcher. Makes sure the local service is running, then opens the app in its own window.
on serviceUp(p)
	try
		do shell script "curl -fs --max-time 2 http://127.0.0.1:" & p & "/api/session >/dev/null"
		return true
	on error
		return false
	end try
end serviceUp

on readPort(dataHome)
	try
		return do shell script "/usr/bin/python3 -c \"import json,sys;print(json.load(open(sys.argv[1]))['port'])\" " & quoted form of (dataHome & "/service.json")
	on error
		return "8765"
	end try
end readPort

set homeDir to do shell script "echo $HOME"
set appHome to homeDir & "/Library/Application Support/Household-App"
set dataHome to homeDir & "/Library/Application Support/Household"
set thePort to readPort(dataHome)

if not serviceUp(thePort) then
	try
		do shell script "launchctl kickstart gui/$(id -u)/com.household.service"
	on error
		try
			do shell script "launchctl bootstrap gui/$(id -u) " & quoted form of (homeDir & "/Library/LaunchAgents/com.household.service.plist")
		end try
	end try
	repeat 30 times
		delay 0.5
		set thePort to readPort(dataHome)
		if serviceUp(thePort) then exit repeat
	end repeat
end if

-- look for a newer release in the background; it takes effect the next time the app opens
try
	do shell script "cd " & quoted form of (appHome & "/current") & " && nohup /usr/bin/python3 -m pipeline update --quiet >> " & quoted form of (dataHome & "/update.log") & " 2>&1 &"
end try

set theURL to "http://127.0.0.1:" & thePort & "/"
set pref to "chrome"
try
	set pref to do shell script "/usr/bin/python3 -c \"import json,sys;print(json.load(open(sys.argv[1])).get('browser','chrome'))\" " & quoted form of (dataHome & "/config.json")
end try
if pref is "safari" then
	do shell script "open -a Safari " & quoted form of theURL
else if pref is "browser" then
	do shell script "open " & quoted form of theURL
else
	try
		do shell script "open -na 'Google Chrome' --args --app=" & quoted form of theURL
	on error
		do shell script "open " & quoted form of theURL
	end try
end if
'''


def apps_dir():
    return os.environ.get("HOUSEHOLD_APPS_DIR") or os.path.expanduser("~/Applications")


def build_app(log=print):
    out = os.path.join(apps_dir(), APP_NAME + ".app")
    os.makedirs(apps_dir(), exist_ok=True)
    for old in OLD_APP_NAMES:
        shutil.rmtree(os.path.join(apps_dir(), old + ".app"), ignore_errors=True)
    if os.path.exists(out):
        shutil.rmtree(out)
    with tempfile.TemporaryDirectory() as d:
        src = os.path.join(d, "launcher.applescript")
        with open(src, "w") as f:
            f.write(LAUNCHER)
        subprocess.run(["osacompile", "-o", out, src], check=True, capture_output=True)
    icon = os.path.join(ROOT, "app", "icon.icns")
    res = os.path.join(out, "Contents", "Resources")
    if os.path.exists(icon):
        shutil.copyfile(icon, os.path.join(res, "applet.icns"))
        assets = os.path.join(res, "Assets.car")  # newer osacompile adds an asset-catalog icon that would override ours
        if os.path.exists(assets):
            os.unlink(assets)
    plist = os.path.join(out, "Contents", "Info.plist")
    with open(plist, "rb") as f:
        info = plistlib.load(f)
    info.pop("CFBundleIconName", None)
    info["CFBundleName"] = APP_NAME
    info["CFBundleIdentifier"] = "com.household.launcher"
    with open(plist, "wb") as f:
        plistlib.dump(info, f)
    subprocess.run(["codesign", "--force", "--deep", "-s", "-", out], capture_output=True, check=False)
    log("Dock app: %s" % out)
    return out


def _uid():
    return os.getuid()


def _loaded(label):
    r = subprocess.run(["launchctl", "print", "gui/%d/%s" % (_uid(), label)], capture_output=True)
    return r.returncode == 0


def load_agent(label, log=print, tries=6):
    """Replace a background job with the freshly written one. launchd removes a job asynchronously, so wait until the old one
    is really gone before loading the new one, and retry a transient failure (error 5) instead of reporting it."""
    if os.environ.get("HOUSEHOLD_NO_LAUNCHD"):
        return True
    path = os.path.join(schedule.agents_dir(), label + ".plist")
    subprocess.run(["launchctl", "bootout", "gui/%d/%s" % (_uid(), label)], capture_output=True, check=False)
    for _ in range(40):                      # up to ~10 s for the old job to disappear
        if not _loaded(label):
            break
        time.sleep(0.25)
    err = ""
    for attempt in range(tries):
        r = subprocess.run(["launchctl", "bootstrap", "gui/%d" % _uid(), path], capture_output=True, text=True)
        if r.returncode == 0:
            return True
        err = r.stderr.strip()
        if _loaded(label):                   # it did get loaded: the error was only the tail of the earlier removal
            subprocess.run(["launchctl", "kickstart", "-k", "gui/%d/%s" % (_uid(), label)], capture_output=True, check=False)
            return True
        time.sleep(1)
    log("could not start %s: %s" % (label, err[:120]))
    return False


def service_version(port):
    try:
        with urllib.request.urlopen("http://127.0.0.1:%s/api/session" % port, timeout=2) as r:
            return json.loads(r.read()).get("version")
    except Exception:
        return None


def wait_for_service(seconds=20, expect=None):
    """Port the service answers on, once it answers (and, if `expect` is given, is running that version); else None."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        port = (store.read_json(store.path("service.json"), {}) or {}).get("port", 8765)
        v = service_version(port)
        if v is not None and (expect is None or v == expect):
            return port
        time.sleep(0.5)
    return None


def install(open_app=True, log=print):
    log("Personal Finance %s" % (update.installed_tag() or ""))
    d = store.data_dir()
    os.makedirs(d, mode=0o700, exist_ok=True)
    os.chmod(d, 0o700)
    log("Data folder (private to you): %s" % d)
    app = build_app(log)
    schedule.install_service(quiet=True)
    schedule.install(quiet=True)
    load_agent(schedule.SERVICE_LABEL, log)
    load_agent(schedule.REFRESH_LABEL, log)
    if not os.environ.get("HOUSEHOLD_NO_LAUNCHD"):
        port = wait_for_service(expect=__version__)
        if port is None and wait_for_service(seconds=2) is not None:   # an older copy is still answering: restart it onto this version
            subprocess.run(["launchctl", "kickstart", "-k", "gui/%d/%s" % (_uid(), schedule.SERVICE_LABEL)], capture_output=True, check=False)
            port = wait_for_service(expect=__version__)
        log("The service is running at http://127.0.0.1:%s" % port if port else "The service did not start; open the Personal Finance app to retry.")
    log("Refreshes run at 06:00, 13:00 and 20:00 once Plaid is set up.")
    if open_app and not os.environ.get("HOUSEHOLD_NO_OPEN"):
        subprocess.run(["open", app], check=False)
    return 0


def uninstall(log=print):
    for label in (schedule.SERVICE_LABEL, schedule.REFRESH_LABEL):
        if not os.environ.get("HOUSEHOLD_NO_LAUNCHD"):
            subprocess.run(["launchctl", "bootout", "gui/%d/%s" % (_uid(), label)], capture_output=True, check=False)
        p = os.path.join(schedule.agents_dir(), label + ".plist")
        if os.path.exists(p):
            os.unlink(p)
    for name in (APP_NAME,) + OLD_APP_NAMES:
        shutil.rmtree(os.path.join(apps_dir(), name + ".app"), ignore_errors=True)
    shutil.rmtree(update.app_home(), ignore_errors=True)
    log("Removed the app, the background jobs and the installed code. Your data folder was left alone: %s" % store.data_dir())
    return 0
