"""Django runtime logger configuration and error report redaction."""

from django.views.debug import SafeExceptionReporterFilter

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "runtime": {
            "format": "%(asctime)s %(levelname)s %(name)s %(message)s",
            "datefmt": "%Y-%m-%dT%H:%M:%S%z",
        },
    },
    "handlers": {"runtime": {"class": "logging.StreamHandler", "formatter": "runtime"}},
    "loggers": {
        "botcore": {"handlers": ["runtime"], "level": "INFO", "propagate": False},
        # SDK 的调试请求头含访问标识及签名。
        "botocore": {"level": "WARNING"},
    },
}


class ExceptionReporterFilter(SafeExceptionReporterFilter):
    def cleanse_setting(self, key, value):
        if key in {"DATABASE_URL", "TRON_REDIS_URL", "RUNTIME_CONNECTIONS"} and value:
            return self.cleansed_substitute
        if key == "CACHES" and isinstance(value, dict):
            value = {
                alias: {**config, "LOCATION": self.cleansed_substitute} if "LOCATION" in config else config
                for alias, config in value.items()
            }
        return super().cleanse_setting(key, value)
