import os
import unittest
from unittest.mock import patch

from class_kiosk import config


class KioskConnectionConfigTests(unittest.TestCase):
    def test_private_ingress_remains_the_default(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(config.access_mode(), 'private_ingress')
            self.assertEqual(config.origin(), '')

    def test_registered_devices_require_a_fixed_https_origin(self):
        with patch.dict(os.environ, {'HOIKUICT_CLASS_KIOSK_ACCESS_MODE':'registered_device'}):
            for value in ('', 'http://example.com', 'https://user:pass@example.com',
                          'https://example.com/path', 'https://example.com?query', 'https://example.com#fragment',
                          'https://example.com:invalid', 'https://[invalid', 'https://example.com\\evil', 'https://exa mple.com'):
                with self.subTest(origin=value), patch.dict(os.environ, {'HOIKUICT_PUBLIC_ORIGIN':value}):
                    with self.assertRaises(ValueError):
                        config.origin()
            with patch.dict(os.environ, {'HOIKUICT_PUBLIC_ORIGIN':'https://nursery.example/', 'HOIKUICT_CLASS_KIOSK_ORIGIN':'https://legacy.example'}):
                self.assertEqual(config.origin(), 'https://nursery.example')
