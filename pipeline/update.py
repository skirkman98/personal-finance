"""Self-update from tagged releases.

The installed copy lives at <app home>/versions/<tag>/ with <app home>/current pointing at one of them. A release is a git tag
(vX.Y.Z); releases/latest.txt on the main branch names the newest tag. The app never runs whatever happens to be on main, so one
bad push cannot break a household. A failed or partial update leaves the running version untouched.

    python3 -m pipeline update            install the newest release and restart the service
    python3 -m pipeline update --check    only say whether one is available
"""
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

from . import __version__

TAG_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
MAX_ARCHIVE = 60 * 1024 * 1024
KEEP = 3


def repo():
    return os.environ.get("HOUSEHOLD_REPO", "skirkman98/personal-finance")


def raw_base():
    return os.environ.get("HOUSEHOLD_RAW_BASE") or "https://raw.githubusercontent.com/%s/main" % repo()


def archive_base():
    return os.environ.get("HOUSEHOLD_ARCHIVE_BASE") or "https://github.com/%s/archive/refs/tags" % repo()


def app_home():
    return os.environ.get("HOUSEHOLD_APP_HOME") or os.path.expanduser("~/Library/Application Support/Household-App")


def parse(tag):
    m = TAG_RE.match(tag or "")
    return tuple(int(x) for x in m.groups()) if m else None


def _get(url, timeout=20, limit=MAX_ARCHIVE):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise RuntimeError("download is larger than expected")
    return data


def latest_tag():
    tag = _get(raw_base() + "/releases/latest.txt", limit=200).decode().strip()
    if not parse(tag):
        raise RuntimeError("releases/latest.txt does not hold a version tag: %r" % tag[:40])
    return tag


def installed_tag():
    """Tag of the version `current` points at, or None."""
    cur = os.path.join(app_home(), "current")
    if not os.path.islink(cur):
        return None
    name = os.path.basename(os.path.realpath(cur))
    return name if parse(name) else None


def _safe_extract(tar_path, dest):
    """Extract regular files and folders only, never outside dest."""
    root = os.path.realpath(dest)
    with tarfile.open(tar_path, "r:gz") as tar:
        for m in tar.getmembers():
            target = os.path.realpath(os.path.join(dest, m.name))
            if not (target == root or target.startswith(root + os.sep)) or m.name.startswith("/"):
                raise RuntimeError("unsafe path in archive: %s" % m.name)
            if not (m.isfile() or m.isdir()):
                continue  # symlinks, devices: never needed, never extracted
            tar.extract(m, dest)
    tops = [d for d in os.listdir(dest) if not d.startswith(".")]
    if len(tops) != 1:
        raise RuntimeError("archive should hold one top folder")
    return os.path.join(dest, tops[0])


def fetch(tag, log=print):
    """Download and unpack a release into versions/<tag>. Returns its path. Validated before it is moved into place."""
    if not parse(tag):
        raise ValueError("not a release tag: %r" % tag)
    versions = os.path.join(app_home(), "versions")
    final = os.path.join(versions, tag)
    if os.path.isdir(final):
        return final
    os.makedirs(versions, exist_ok=True)
    work = tempfile.mkdtemp(dir=versions, prefix=".incoming-")
    try:
        tgz = os.path.join(work, "release.tar.gz")
        log("Downloading %s ..." % tag)
        with open(tgz, "wb") as f:
            f.write(_get("%s/%s.tar.gz" % (archive_base(), tag)))
        top = _safe_extract(tgz, os.path.join(work, "x"))
        for need in ("pipeline/__main__.py", "app/finance.html", "app/retirement.html", "app/ui.css", "app/shell.js", "VERSION"):
            if not os.path.exists(os.path.join(top, need)):
                raise RuntimeError("release is missing %s" % need)
        os.replace(top, final)
        return final
    finally:
        shutil.rmtree(work, ignore_errors=True)


def switch(tag):
    """Point `current` at versions/<tag> atomically."""
    home = app_home()
    new = os.path.join(home, ".current-new")
    if os.path.lexists(new):
        os.unlink(new)
    os.symlink(os.path.join("versions", tag), new)
    os.replace(new, os.path.join(home, "current"))


def restart_service():
    if os.environ.get("HOUSEHOLD_NO_LAUNCHD"):
        return
    subprocess.run(["launchctl", "kickstart", "-k", "gui/%d/com.household.service" % os.getuid()], capture_output=True, check=False)


def prune():
    versions = os.path.join(app_home(), "versions")
    cur = installed_tag()
    tags = sorted((t for t in os.listdir(versions) if parse(t)), key=parse, reverse=True) if os.path.isdir(versions) else []
    for t in tags[KEEP:]:
        if t != cur:
            shutil.rmtree(os.path.join(versions, t), ignore_errors=True)


def update(check_only=False, log=print):
    """Returns "up to date", "available vX", or "updated vX"."""
    have = installed_tag()
    tag = latest_tag()
    if have and parse(tag) <= parse(have):
        return "up to date (%s)" % have
    if check_only:
        return "available %s (installed %s)" % (tag, have or "none")
    fetch(tag, log)
    switch(tag)
    restart_service()
    prune()
    return "updated %s" % tag


def scheduled():
    """Update from the scheduled job. Only an installed copy updates itself; a source checkout is left alone."""
    running = os.path.realpath(__file__)
    if running.startswith(os.path.realpath(os.path.join(app_home(), "versions")) + os.sep):
        main(["pipeline", "update", "--quiet"])


def main(argv):
    try:
        print(update(check_only="--check" in argv, log=(lambda *_: None) if "--quiet" in argv else print))
        return 0
    except Exception as e:
        print("update failed (the installed version is unchanged): %s" % e)
        return 1
