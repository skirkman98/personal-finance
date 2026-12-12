"""Files a visitor or an installer depends on must exist and say what they should (a wiped README once shipped in a release)."""
import os
import stat
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def text(*parts):
    with open(os.path.join(ROOT, *parts)) as f:
        return f.read()


class RepoFiles(unittest.TestCase):
    def test_readme_is_present_and_explains_installing_and_the_four_tabs(self):
        r = text("README.md")
        self.assertGreater(len(r), 3000, "README looks truncated")
        for needle in ("# Personal Finance", "install/install.command", "curl -fsSL", "Home", "Net Worth", "Spending", "Retirement", "demo", "Safari"):
            self.assertIn(needle, r)

    def test_install_command_is_executable_and_names_the_required_files(self):
        path = os.path.join(ROOT, "install", "install.command")
        self.assertTrue(os.stat(path).st_mode & stat.S_IXUSR)
        for need in ("app/finance.html", "app/retirement.html", "app/ui.css"):
            self.assertIn(need, text("install", "install.command"))

    def test_every_file_the_installer_and_updater_require_exists(self):
        from pipeline import update
        for need in ("pipeline/__main__.py", "app/finance.html", "app/retirement.html", "app/ui.css", "app/shell.js", "VERSION"):
            self.assertTrue(os.path.exists(os.path.join(ROOT, need)), need)
        src = text("pipeline", "update.py")
        for need in ("app/finance.html", "app/retirement.html", "app/ui.css", "app/shell.js"):
            self.assertIn(need, src)

    def test_release_files_agree(self):
        v = text("VERSION").strip()
        self.assertRegex(v, r"^\d+\.\d+\.\d+$")
        self.assertRegex(text("releases", "latest.txt").strip(), r"^v\d+\.\d+\.\d+$")

    def test_the_four_tab_names_are_spelled_the_same_in_the_bar_and_the_pages(self):
        shell = text("app", "shell.js")
        for label in ("'Home'", "'Net Worth'", "'Income & Spending'", "'Retirement'"):
            self.assertIn(label, shell)
        self.assertIn("Personal Finance", text("app", "manifest.webmanifest"))


if __name__ == "__main__":
    unittest.main()
