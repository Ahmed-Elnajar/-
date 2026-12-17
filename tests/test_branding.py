import unittest
from pathlib import Path

from fastapi.responses import FileResponse

from app.main import ASSETS, app, brand_logo


class BrandingFoundationTests(unittest.TestCase):
    def test_default_roya_brand_logo_is_packaged(self):
        logo = ASSETS / "roya-brand.webp"
        self.assertTrue(logo.is_file())
        self.assertGreater(logo.stat().st_size, 1000)
        raw = logo.read_bytes()
        self.assertEqual(raw[:4], b"RIFF")
        self.assertEqual(raw[8:12], b"WEBP")
        response = brand_logo()
        self.assertIsInstance(response, FileResponse)
        self.assertEqual(Path(response.path), logo)

    def test_company_settings_routes_are_registered(self):
        paths = {(route.path, tuple(sorted(route.methods or []))) for route in app.routes if hasattr(route, "methods")}
        self.assertIn(("/settings", ("GET",)), paths)
        self.assertIn(("/settings", ("POST",)), paths)
        self.assertIn(("/brand/logo", ("GET",)), paths)


if __name__ == "__main__":
    unittest.main()
