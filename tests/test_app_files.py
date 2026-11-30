"""The web app is installable (Safari's Add to Dock, Chrome's Install as app): manifest, icons and page tags must all line up."""
import json
import os
import struct
import unittest

APP = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app")
PAGES = ("finance.html", "retirement.html")   # finance.html serves Home, Net Worth and Spending


def png_size(path):
    with open(path, "rb") as f:
        head = f.read(24)
    assert head[:8] == b"\x89PNG\r\n\x1a\n", path
    return struct.unpack(">II", head[16:24])


class Installable(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(APP, "manifest.webmanifest")) as f:
            self.m = json.load(f)

    def test_manifest_names_the_app_and_stays_inside_it(self):
        self.assertEqual((self.m["name"], self.m["display"], self.m["start_url"], self.m["scope"]), ("Personal Finance", "standalone", "/", "/"))

    def test_every_manifest_icon_exists_at_its_declared_size(self):
        self.assertGreaterEqual(len(self.m["icons"]), 3)
        for ic in self.m["icons"]:
            w, h = (int(x) for x in ic["sizes"].split("x"))
            self.assertEqual(png_size(os.path.join(APP, ic["src"].lstrip("/"))), (w, h), ic["src"])

    def test_every_page_links_the_manifest_and_a_touch_icon(self):
        for page in PAGES:
            with open(os.path.join(APP, page)) as f:
                html = f.read()
            self.assertIn('rel="manifest" href="/manifest.webmanifest"', html, page)
            self.assertIn('rel="apple-touch-icon" href="/icon-180.png"', html, page)
            self.assertIn('content="Personal Finance"', html, page)

    def test_home_offers_the_dock_steps_and_the_open_in_safari_button(self):
        with open(os.path.join(APP, "finance.html")) as f:
            html = f.read()
        for needle in ("Put Personal Finance in your Dock", "Add to Dock", 'id="b-safari"', "/api/open-in-safari", "Explore with demo data"):
            self.assertIn(needle, html)


if __name__ == "__main__":
    unittest.main()
