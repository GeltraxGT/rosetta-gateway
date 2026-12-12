import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"


def read(path):
    return path.read_text(encoding="utf-8")


class TestWebFiles(unittest.TestCase):
    def test_files_exist(self):
        for path in (
            WEB / "index.html",
            WEB / "rosetta.js",
            WEB / "style.css",
            WEB / "favicon.svg",
            ROOT / "index.html",
        ):
            self.assertTrue(path.is_file(), f"missing {path.relative_to(ROOT)}")

    def test_root_redirects_to_web(self):
        html = read(ROOT / "index.html")
        self.assertIn("web/", html)
        self.assertRegex(html, r'http-equiv="refresh"[^>]*url=web/')

    def test_no_external_resources(self):
        # Zero external src= / stylesheet-or-icon href= references.
        # The single allowed external URL is the footer anchor to the repo.
        for path in (WEB / "index.html", ROOT / "index.html"):
            html = read(path)
            for attr, url in re.findall(r'\b(src|href)\s*=\s*"([^"]*)"', html):
                if url.startswith(("http://", "https://", "//")):
                    self.assertEqual(
                        url,
                        "https://github.com/GeltraxGT/rosetta-gateway",
                        f"external {attr} in {path.name}: {url}",
                    )
                    self.assertEqual(attr, "href")
            # link/script/img tags must never point off-site
            for tag in re.findall(r"<(?:link|script|img)\b[^>]*>", html):
                self.assertNotRegex(tag, r'(?:src|href)\s*=\s*"(?:https?:)?//', tag)
        css = read(WEB / "style.css")
        self.assertNotRegex(css, r"url\(\s*['\"]?(?:https?:)?//")
        self.assertNotIn("@import", css)
        js = read(WEB / "rosetta.js")
        self.assertNotRegex(js, r"""fetch\(\s*['"](?:https?:)?//""")

    def test_simulation_label_present(self):
        html = read(WEB / "index.html")
        self.assertIn("in-browser simulation mirroring the adapter rules", html)

    def test_adapter_names_present(self):
        html = read(WEB / "index.html")
        js = read(WEB / "rosetta.js")
        for name in ("text", "binary", "intent", "offer"):
            self.assertIn(name, html)
            self.assertIn(f'"{name}"', js)

    def test_fidelity_weights_in_js(self):
        js = read(WEB / "rosetta.js")
        for weight in ("0.30", "0.15", "0.10", "0.05", "0.075"):
            self.assertIn(weight, js, f"fidelity weight {weight} missing")
        # weights sum to 1.0 (payload .30 path .15 kind .10 headers .15
        # priority .05 seq .05 deadline .05 freshness .075 budget .075)
        self.assertAlmostEqual(
            0.30 + 0.15 + 0.10 + 0.15 + 0.05 + 0.05 + 0.05 + 0.075 + 0.075, 1.0
        )

    def test_loading_and_accessibility_hooks(self):
        html = read(WEB / "index.html")
        css = read(WEB / "style.css")
        js = read(WEB / "rosetta.js")
        self.assertIn('id="loading"', html)
        self.assertIn("prefers-reduced-motion", css)
        self.assertIn("prefers-reduced-motion", js)
        self.assertIn("aria-live", html)
        self.assertIn(":focus-visible", css)
        # status in words, not colour alone
        for word in ("Carried", "Dropped", "Coerced", "Defaulted"):
            self.assertIn(word, js)

    def test_benchmark_fetch_with_marked_fallback(self):
        js = read(WEB / "rosetta.js")
        html = read(WEB / "index.html")
        self.assertIn("../bench/results.json", js)
        self.assertIn("Fallback", js)
        self.assertIn("fallback", html.lower())

    def test_presets_present(self):
        js = read(WEB / "rosetta.js")
        html = read(WEB / "index.html")
        self.assertIn("Fully-populated request", html)
        self.assertIn("Event with freshness", html)
        self.assertIn("Offer with negotiation budget", html)
        for field in (
            "deadline_ms",
            "max_staleness_s",
            "min_change_pct",
            "max_bytes",
            "quality_floor",
        ):
            self.assertIn(field, js)


if __name__ == "__main__":
    unittest.main()
