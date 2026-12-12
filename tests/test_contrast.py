"""The stylesheet is high contrast on purpose. Compute the real WCAG ratios from ui.css so a future edit cannot quietly weaken it."""
import os
import re
import unittest

CSS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app", "ui.css")


def _block(s, opener):
    start = s.index(opener) + len(opener)
    depth, i = 1, start
    while depth:
        depth += {"{": 1, "}": -1}.get(s[i], 0)
        i += 1
    return s[start:i - 1]


def _parse(block):
    return dict(re.findall(r"--([A-Za-z0-9]+):(#[0-9A-Fa-f]{3,6})", block))


def blocks():
    s = open(CSS).read()
    return {
        "light": _parse(_block(s, ":root{")),
        "dark_system": _parse(_block(s, '@media(prefers-color-scheme:dark){:root:not([data-theme="light"]){')),
        "dark_chosen": _parse(_block(s, ':root[data-theme="dark"]{')),
        "print": _parse(_block(s, "@media print{:root:root:root{")),
    }


def tokens():
    b = blocks()
    return {"light": b["light"], "dark": b["dark_chosen"]}


def lum(hexcolor):
    h = hexcolor.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    rgb = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    rgb = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]


def ratio(a, b):
    la, lb = sorted((lum(a), lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


# (foreground token, background token, minimum ratio, why)
RULES = [
    ("fg", "bg", 7, "body text"), ("mute", "bg", 7, "secondary text"),
    ("fg", "wash", 7, "text on highlighted rows"), ("mute", "wash", 4.5, "secondary text on highlighted rows"),
    ("acc", "bg", 4.5, "links and focus rings"), ("onacc", "acc", 4.5, "text on primary buttons"),
    ("good", "bg", 4.5, "positive status text"), ("crit", "bg", 4.5, "error text"), ("warn", "bg", 4.5, "warning text"),
    ("good", "wash", 4.5, "status on highlighted rows"), ("crit", "wash", 4.5, "error on highlighted rows"), ("warn", "wash", 4.5, "warning on highlighted rows"),
    ("bd", "bg", 3, "control borders"),
    ("onS", "s1", 4.5, "text on chart color 1"), ("onS", "s2", 4.5, "text on chart color 2"), ("onS", "s3", 4.5, "text on chart color 3"),
    ("onS4", "s4", 4.5, "text on chart color 4"),
    ("onBlue", "kBlue", 4.5, "retirement blue"), ("onAmber", "kAmber", 4.5, "retirement amber"), ("onPurple", "kPurple", 4.5, "retirement purple"),
    ("onVerm", "kVerm", 4.5, "retirement vermilion"), ("onPink", "kPink", 4.5, "retirement pink"), ("onGray", "kGray", 4.5, "retirement gray"),
    ("onTeal", "kTeal", 4.5, "account type teal"), ("onSlate", "kSlate", 4.5, "account type slate"), ("onBrown", "kBrown", 4.5, "account type brown"),
    ("onOlive", "kOlive", 4.5, "account type olive"), ("onWine", "kWine", 4.5, "account type wine"),
    ("kAmber", "bg", 1.5, "amber badge is a fill with its own dark text, not text on the page"),
]
# chart lines must stand out from the page (graphics need 3:1)
LINES = ["l0", "l1", "l2", "l3", "l4", "l5", "l6", "s1", "s2", "s3", "s4", "s5", "s6", "s7", "kTeal", "kSlate", "kBrown", "kOlive", "kWine", "kBlue", "kPurple", "kVerm"]
# income streams (retirement) must differ from each other, and from the account-type colors on the same screen
STREAMS = ["kBlue", "kPurple", "kAmber", "kPink", "kVerm"]
ACCOUNT_TYPES = ["kTeal", "kSlate", "kBrown", "kOlive", "kWine", "kGray"]


class Contrast(unittest.TestCase):
    def test_every_text_and_control_pair_meets_its_ratio_in_light_and_dark(self):
        t = tokens()
        for mode, tok in t.items():
            for fg, bg, need, why in RULES:
                r = ratio(tok[fg], tok[bg])
                self.assertGreaterEqual(r, need, "%s: %s (%s) on %s is %.2f, needs %s: %s" % (mode, fg, tok[fg], bg, r, need, why))

    def test_chart_lines_and_bars_stand_out_from_the_page(self):
        for mode, tok in tokens().items():
            for name in LINES:
                r = ratio(tok[name], tok["bg"])
                self.assertGreaterEqual(r, 3, "%s: chart color %s (%s) is %.2f against the page, needs 3" % (mode, name, tok[name], r))

    def test_no_color_means_two_things_on_the_retirement_screen(self):
        for mode, tok in tokens().items():
            both = [tok[n] for n in STREAMS + ACCOUNT_TYPES]
            self.assertEqual(len(set(both)), len(both), "%s: income-stream and account-type colors overlap" % mode)

    def test_the_seven_chart_colors_are_distinct_from_each_other(self):
        for mode, tok in tokens().items():
            cols = [tok[n] for n in ("s1", "s2", "s3", "s4", "s5", "s6", "s7")]
            self.assertEqual(len(set(cols)), 7, mode)

    def test_choosing_dark_gives_exactly_the_colors_dark_system_mode_does(self):
        b = blocks()
        self.assertEqual(b["dark_system"], b["dark_chosen"])
        self.assertEqual(set(b["light"]), set(b["dark_chosen"]), "every token needs a light and a dark value")

    def test_printing_always_uses_the_light_colors(self):
        b = blocks()
        self.assertEqual(b["print"], b["light"])

    def test_light_and_dark_both_exist_and_differ(self):
        t = tokens()
        self.assertNotEqual(t["light"]["bg"], t["dark"]["bg"])
        self.assertNotEqual(t["light"]["fg"], t["dark"]["fg"])


if __name__ == "__main__":
    unittest.main()
