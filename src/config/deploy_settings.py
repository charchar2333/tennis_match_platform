"""Deploy with a local WSGI listener behind an HTTPS reverse proxy."""
import os

from django.core.exceptions import ImproperlyConfigured

from config.settings import *  # noqa: F403

DEBUG = False
SECRET_KEY = os.environ["DJANGO_SECRET_KEY"]
ALLOWED_HOSTS = [host.strip() for host in os.environ["DJANGO_ALLOWED_HOSTS"].split(",") if host.strip()]

SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = True
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True

# 默认仅保护当前主机。扩大范围前必须确认所有下级域名都支持 HTTPS。
_hsts_policy = os.environ.get("DJANGO_HSTS_POLICY", "host").strip().lower()
if _hsts_policy not in {"host", "subdomains", "preload"}:
    raise ImproperlyConfigured("DJANGO_HSTS_POLICY must be host, subdomains or preload.")

try:
    SECURE_HSTS_SECONDS = int(os.environ.get("DJANGO_HSTS_SECONDS", "31536000"))
except ValueError as exc:
    raise ImproperlyConfigured("DJANGO_HSTS_SECONDS must be a positive integer.") from exc
if SECURE_HSTS_SECONDS <= 0:
    raise ImproperlyConfigured("DJANGO_HSTS_SECONDS must be a positive integer.")

SECURE_HSTS_INCLUDE_SUBDOMAINS = _hsts_policy in {"subdomains", "preload"}
SECURE_HSTS_PRELOAD = _hsts_policy == "preload"
if SECURE_HSTS_PRELOAD and SECURE_HSTS_SECONDS < 31536000:
    raise ImproperlyConfigured("HSTS preload requires DJANGO_HSTS_SECONDS >= 31536000.")

STATIC_ROOT = BASE_DIR / "staticfiles"  # noqa: F405
