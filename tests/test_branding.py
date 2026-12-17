import hashlib
import hashlib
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
        git_blob = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
        self.assertEqual(git_blob, "780bef3b06230d3e8c0e4ae6b2b6d27a32b47f39")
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
