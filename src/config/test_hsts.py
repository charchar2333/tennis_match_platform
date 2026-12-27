"""部署配置的 HSTS 验收。仅使用测试域名，不访问外网。"""
import os
import runpy
import secrets
from unittest.mock import patch

from django.core.exceptions import ImproperlyConfigured
from django.test import Client, SimpleTestCase


class HstsPolicyTests(SimpleTestCase):
    def deployment(self, **options):
        env = {
            "DJANGO_ALLOWED_HOSTS": "tennis.example.test",
            "DJANGO_SECRET_KEY": secrets.token_urlsafe(64),
            **options,
        }
        with patch.dict(os.environ, env, clear=True):
            config = runpy.run_module("config.deploy_settings")
        return {
            key: value for key, value in config.items()
            if key.startswith("SECURE_") or key == "ALLOWED_HOSTS"
        }

    def assert_policy(self, expected, **options):
        with self.settings(**self.deployment(**options)):
            client = Client(HTTP_HOST="tennis.example.test")
            path = "/accounts/login/"
            for request in ({"secure": True}, {"HTTP_X_FORWARDED_PROTO": "https"}):
                response = client.get(path, **request)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers["Strict-Transport-Security"], expected)
            redirect = client.get(path)
            self.assertEqual(redirect.status_code, 301)
            self.assertEqual(redirect.url, "https://tennis.example.test" + path)
            self.assertNotIn("Strict-Transport-Security", redirect.headers)

    def test_default_protects_only_the_host(self):
        self.assert_policy("max-age=31536000")

    def test_subdomains_can_be_rolled_out_gradually(self):
        self.assert_policy(
            "max-age=300; includeSubDomains",
            DJANGO_HSTS_POLICY="subdomains",
            DJANGO_HSTS_SECONDS="300",
        )

    def test_preload_includes_subdomains(self):
        self.assert_policy(
            "max-age=31536000; includeSubDomains; preload",
            DJANGO_HSTS_POLICY="preload",
        )

    def test_preload_requires_at_least_one_year(self):
        with self.assertRaises(ImproperlyConfigured):
            self.deployment(DJANGO_HSTS_POLICY="preload", DJANGO_HSTS_SECONDS="31535999")

    def test_reject_invalid_configuration(self):
        with self.assertRaises(ImproperlyConfigured):
            self.deployment(DJANGO_HSTS_POLICY="unknown")
        for value in ("", "0", "-1", "300s"):
            with self.subTest(seconds=value), self.assertRaises(ImproperlyConfigured):
                self.deployment(DJANGO_HSTS_SECONDS=value)
