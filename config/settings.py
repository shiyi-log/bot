import os
from hashlib import sha256
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

from botcore.runtime_logging.django import LOGGING
from config.database import database_settings
from config.database_identity import database_identity

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env", override=False)

DEBUG = os.getenv("DEBUG", "1") == "1"
BOT_LOCAL_SUPPORT_SETTINGS = os.getenv("BOT_LOCAL_SUPPORT_SETTINGS") == "1"
SECRET_KEY = os.getenv("SECRET_KEY", "dev-only-secret-key")
CONFIG_ENCRYPTION_KEY = os.getenv("CONFIG_ENCRYPTION_KEY", "")
if not DEBUG and SECRET_KEY == "dev-only-secret-key":
    raise ImproperlyConfigured("SECRET_KEY must be configured when DEBUG is disabled")

ALLOWED_HOSTS = [value.strip() for value in os.getenv("ALLOWED_HOSTS", "127.0.0.1,localhost").split(",") if value.strip()]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "django_filters",
    "botcore",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "botcore.api.operation_log_middleware.OperationLogMiddleware",
]

ROOT_URLCONF = "config.urls"
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [],
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages",
    ]},
}]
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

DATABASES = {"default": database_settings(
    BASE_DIR, os.getenv("SQLITE_NAME", "db.sqlite3"), os.getenv("DATABASE_URL", ""),
)}

redis_url = os.getenv("REDIS_URL", "").strip()
TRON_REDIS_URL = os.getenv("TRON_REDIS_URL", "").strip() or redis_url
TRON_REDIS_PREFIX = (
    os.getenv("TRON_REDIS_PREFIX", "").strip()
    or f"telegram-tron-bot:{sha256(database_identity(DATABASES['default'])).hexdigest()[:16]}"
)
CACHES = {
    "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"},
    "dashboard": {"BACKEND": "django.core.cache.backends.dummy.DummyCache"},
    "tron_addresses": {"BACKEND": "django.core.cache.backends.dummy.DummyCache"},
}
if redis_url:
    redis_cache = {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": [redis_url],
        "KEY_PREFIX": os.getenv("REDIS_CACHE_KEY_PREFIX", "").strip() or "telegram-tron-bot:local",
    }
    redis_timeouts = {"socket_connect_timeout": 0.25, "socket_timeout": 0.25}
    CACHES["dashboard"] = {
        **redis_cache,
        "TIMEOUT": 10,
        "OPTIONS": {
            **redis_timeouts,
            "serializer": "botcore.services.dashboard.DashboardCacheSerializer",
        },
    }
    CACHES["tron_addresses"] = {
        **redis_cache,
        "VERSION": 1,
        "TIMEOUT": 60,
        "OPTIONS": {
            **redis_timeouts,
            "serializer": "botcore.tron.address_cache.MonitoredAddressSerializer",
        },
    }

DEFAULT_EXCEPTION_REPORTER_FILTER = "botcore.runtime_logging.django.ExceptionReporterFilter"

AUTH_PASSWORD_VALIDATORS = []
LANGUAGE_CODE = "zh-hans"
TIME_ZONE = "Asia/Shanghai"
USE_I18N = True
USE_TZ = True
STATIC_URL = "static/"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

REST_FRAMEWORK = {
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.AllowAny"],
    "DEFAULT_FILTER_BACKENDS": [
        "django_filters.rest_framework.DjangoFilterBackend",
        "rest_framework.filters.SearchFilter",
        "rest_framework.filters.OrderingFilter",
    ],
    "DEFAULT_PAGINATION_CLASS": "botcore.api.pagination.StandardPagination",
    "PAGE_SIZE": 20,
}
