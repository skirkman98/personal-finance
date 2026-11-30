"""Clean-room test: run the real install.command against a local fake release, with a throwaway HOME, no launchd, no browser."""
import os
import plistlib
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def repo_tarball(dest, tag):
    """The working tree as a release archive (tracked and untracked-but-not-ignored files), like GitHub's tag tarball."""
    files = subprocess.run(["git", "ls-files", "-co", "--exclude-standard"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split("\n")
    top = "personal-finance-%s" % tag.lstrip("v")
    with tarfile.open(dest, "w:gz") as tar:
        for f in files:
            if f and os.path.isfile(os.path.join(ROOT, f)):
                tar.add(os.path.join(ROOT, f), arcname="%s/%s" % (top, f))


@unittest.skipUnless(sys.platform == "darwin", "the installer is for macOS")
class InstallCommand(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp()
        tag = "v%s" % open(os.path.join(ROOT, "VERSION")).read().strip()
        self.tag = tag
        os.makedirs(os.path.join(self.t, "raw", "releases"))
        os.makedirs(os.path.join(self.t, "archives"))
        open(os.path.join(self.t, "raw", "releases", "latest.txt"), "w").write(tag + "\n")
        repo_tarball(os.path.join(self.t, "archives", tag + ".tar.gz"), tag)
        self.env = dict(os.environ, HOME=self.t, HOUSEHOLD_RAW_BASE="file://%s/raw" % self.t,
                        HOUSEHOLD_ARCHIVE_BASE="file://%s/archives" % self.t, HOUSEHOLD_APP_HOME=os.path.join(self.t, "app-home"),
                        HOUSEHOLD_APPS_DIR=os.path.join(self.t, "Applications"), HOUSEHOLD_LAUNCHAGENTS=os.path.join(self.t, "agents"),
                        HOUSEHOLD_DATA=os.path.join(self.t, "data"), HOUSEHOLD_NO_LAUNCHD="1", HOUSEHOLD_NO_OPEN="1")

    def run_installer(self):
        return subprocess.run(["bash", os.path.join(ROOT, "install", "install.command")], env=self.env, capture_output=True, text=True, timeout=180)

    def test_install_lays_everything_out_and_the_installed_copy_serves_the_app(self):
        r = self.run_installer()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        home = self.env["HOUSEHOLD_APP_HOME"]
        self.assertEqual(os.path.basename(os.path.realpath(os.path.join(home, "current"))), self.tag)
        app = os.path.join(self.env["HOUSEHOLD_APPS_DIR"], "Personal Finance.app")
        self.assertTrue(os.path.exists(os.path.join(app, "Contents", "MacOS", "applet")), "the Dock app was not built")
        self.assertTrue(os.path.exists(os.path.join(app, "Contents", "Resources", "applet.icns")))
        self.assertEqual(oct(os.stat(self.env["HOUSEHOLD_DATA"]).st_mode & 0o777), "0o700")
        for label, keepalive in (("com.household.service", True), ("com.household.refresh", False)):
            with open(os.path.join(self.env["HOUSEHOLD_LAUNCHAGENTS"], label + ".plist"), "rb") as f:
                p = plistlib.load(f)
            self.assertEqual(p["WorkingDirectory"], os.path.join(home, "current"), "the agent must follow the current symlink")
            self.assertEqual(bool(p.get("KeepAlive")), keepalive)
        # run the INSTALLED copy and load the three screens
        s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
        proc = subprocess.Popen(["/usr/bin/python3", "-m", "pipeline", "serve", "--port", str(port)], cwd=os.path.join(home, "current"),
                                env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for path in ("/", "/finance", "/retirement"):
                body = None
                for _ in range(40):
                    try:
                        body = urllib.request.urlopen("http://127.0.0.1:%d%s" % (port, path), timeout=2).read()
                        break
                    except Exception:
                        time.sleep(0.25)
                self.assertIsNotNone(body, path)
                self.assertIn(b"<", body)
        finally:
            proc.terminate(); proc.wait(timeout=10)

    def test_the_earlier_Household_app_is_replaced_by_the_renamed_one(self):
        old = os.path.join(self.env["HOUSEHOLD_APPS_DIR"], "Household.app")
        os.makedirs(os.path.join(old, "Contents"))
        r = self.run_installer()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(os.path.exists(old), "the old-named app should be removed")
        self.assertTrue(os.path.exists(os.path.join(self.env["HOUSEHOLD_APPS_DIR"], "Personal Finance.app", "Contents", "MacOS", "applet")))

    def test_running_it_again_is_harmless_and_keeps_data(self):
        self.assertEqual(self.run_installer().returncode, 0)
        marker = os.path.join(self.env["HOUSEHOLD_DATA"], "ledger", "transactions.json")
        os.makedirs(os.path.dirname(marker)); open(marker, "w").write("[]")
        r = self.run_installer()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(open(marker).read(), "[]")

    def test_a_broken_release_stops_the_installer_before_changing_anything(self):
        open(os.path.join(self.t, "raw", "releases", "latest.txt"), "w").write("v9.9.9\n")   # announced, but no archive
        r = self.run_installer()
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse(os.path.exists(os.path.join(self.env["HOUSEHOLD_APPS_DIR"], "Personal Finance.app")))
        self.assertFalse(os.path.exists(os.path.join(self.env["HOUSEHOLD_APP_HOME"], "current")))

    def test_uninstall_removes_the_app_but_never_the_data(self):
        self.assertEqual(self.run_installer().returncode, 0)
        marker = os.path.join(self.env["HOUSEHOLD_DATA"], "keep.txt"); open(marker, "w").write("x")
        r = subprocess.run(["/usr/bin/python3", "-m", "pipeline", "uninstall"], cwd=os.path.join(self.env["HOUSEHOLD_APP_HOME"], "current"),
                           env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.env["HOUSEHOLD_APPS_DIR"], "Personal Finance.app")))
        self.assertFalse(os.path.exists(self.env["HOUSEHOLD_APP_HOME"]))
        self.assertTrue(os.path.exists(marker))


if __name__ == "__main__":
    unittest.main()
