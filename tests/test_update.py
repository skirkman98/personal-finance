import io
import os
import tarfile
import tempfile
import unittest

from pipeline import update

NEEDED = ["pipeline/__main__.py", "app/finance.html", "app/retirement.html", "app/ui.css", "app/shell.js", "VERSION"]


def make_release(base, tag, files=None, extra=None):
    """A fake GitHub release: <base>/raw/releases/latest.txt and <base>/archives/<tag>.tar.gz."""
    os.makedirs(os.path.join(base, "archives"), exist_ok=True)
    top = "personal-finance-%s" % tag.lstrip("v")
    with tarfile.open(os.path.join(base, "archives", tag + ".tar.gz"), "w:gz") as tar:
        for name in (NEEDED if files is None else files):
            data = (tag if name == "VERSION" else "x").encode()
            ti = tarfile.TarInfo("%s/%s" % (top, name))
            ti.size = len(data)
            tar.addfile(ti, io.BytesIO(data))
        for name, data in (extra or {}).items():
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tar.addfile(ti, io.BytesIO(data))
    os.makedirs(os.path.join(base, "raw", "releases"), exist_ok=True)
    with open(os.path.join(base, "raw", "releases", "latest.txt"), "w") as f:
        f.write(tag + "\n")


class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.base = tempfile.mkdtemp()
        self.home = tempfile.mkdtemp()
        os.environ.update(HOUSEHOLD_RAW_BASE="file://%s/raw" % self.base, HOUSEHOLD_ARCHIVE_BASE="file://%s/archives" % self.base,
                          HOUSEHOLD_APP_HOME=self.home, HOUSEHOLD_NO_LAUNCHD="1")

    def test_first_install_then_up_to_date(self):
        make_release(self.base, "v0.2.0")
        self.assertEqual(update.update(log=lambda *_: None), "updated v0.2.0")
        self.assertEqual(update.installed_tag(), "v0.2.0")
        self.assertTrue(os.path.exists(os.path.join(self.home, "current", "app", "finance.html")))
        self.assertTrue(update.update().startswith("up to date"))

    def test_scheduled_run_leaves_a_source_checkout_alone(self):
        make_release(self.base, "v0.2.0")
        update.scheduled()
        self.assertIsNone(update.installed_tag())

    def test_check_only_changes_nothing(self):
        make_release(self.base, "v0.2.0")
        self.assertTrue(update.update(check_only=True).startswith("available v0.2.0"))
        self.assertIsNone(update.installed_tag())

    def test_newer_release_replaces_current_and_keeps_the_old_version_for_rollback(self):
        make_release(self.base, "v0.2.0"); update.update(log=lambda *_: None)
        make_release(self.base, "v0.3.0"); self.assertEqual(update.update(log=lambda *_: None), "updated v0.3.0")
        self.assertEqual(update.installed_tag(), "v0.3.0")
        self.assertTrue(os.path.isdir(os.path.join(self.home, "versions", "v0.2.0")))

    def test_a_release_missing_files_is_refused_and_the_installed_version_is_untouched(self):
        make_release(self.base, "v0.2.0"); update.update(log=lambda *_: None)
        make_release(self.base, "v0.3.0", files=["VERSION"])
        with self.assertRaises(RuntimeError):
            update.update(log=lambda *_: None)
        self.assertEqual(update.installed_tag(), "v0.2.0")
        self.assertFalse(os.path.isdir(os.path.join(self.home, "versions", "v0.3.0")))
        self.assertFalse([d for d in os.listdir(os.path.join(self.home, "versions")) if d.startswith(".incoming")])  # no leftovers

    def test_path_traversal_in_an_archive_is_refused(self):
        make_release(self.base, "v0.2.0", extra={"../../evil.txt": b"nope"})
        with self.assertRaises(RuntimeError):
            update.update(log=lambda *_: None)
        self.assertFalse(os.path.exists(os.path.join(self.home, "..", "evil.txt")))
        self.assertIsNone(update.installed_tag())

    def test_a_missing_download_leaves_things_as_they_were(self):
        make_release(self.base, "v0.2.0"); update.update(log=lambda *_: None)
        with open(os.path.join(self.base, "raw", "releases", "latest.txt"), "w") as f:
            f.write("v0.9.0\n")                                    # announced but the archive does not exist
        self.assertEqual(update.main(["update"]), 1)
        self.assertEqual(update.installed_tag(), "v0.2.0")

    def test_latest_txt_must_be_a_version_tag(self):
        os.makedirs(os.path.join(self.base, "raw", "releases"), exist_ok=True)
        for bad in ("main", "v1", "v1.2.3; rm -rf /", ""):
            with open(os.path.join(self.base, "raw", "releases", "latest.txt"), "w") as f:
                f.write(bad)
            with self.assertRaises(RuntimeError):
                update.latest_tag()

    def test_old_versions_are_pruned_but_never_the_current_one(self):
        for v in ("v0.1.0", "v0.2.0", "v0.3.0", "v0.4.0", "v0.5.0"):
            make_release(self.base, v); update.update(log=lambda *_: None)
        kept = sorted(d for d in os.listdir(os.path.join(self.home, "versions")) if update.parse(d))
        self.assertEqual(kept, ["v0.3.0", "v0.4.0", "v0.5.0"])
        self.assertEqual(update.installed_tag(), "v0.5.0")

    def test_version_ordering_is_numeric(self):
        self.assertTrue(update.parse("v0.10.0") > update.parse("v0.9.0"))
        self.assertIsNone(update.parse("0.1.0"))


if __name__ == "__main__":
    unittest.main()
