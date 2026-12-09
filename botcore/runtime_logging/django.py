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
    "loggers": {"botcore": {"handlers": ["runtime"], "level": "INFO", "propagate": False}},
}


class ExceptionReporterFilter(SafeExceptionReporterFilter):
    def cleanse_setting(self, key, value):
        if key == "CACHES" and isinstance(value, dict):
            dashboard = value.get("dashboard", {})
            if "LOCATION" in dashboard:
                value = {**value, "dashboard": {**dashboard, "LOCATION": self.cleansed_substitute}}
        return super().cleanse_setting(key, value)
