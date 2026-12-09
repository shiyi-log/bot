from django.views.debug import SafeExceptionReporterFilter


class ExceptionReporterFilter(SafeExceptionReporterFilter):
    def cleanse_setting(self, key, value):
        if key == "CACHES" and isinstance(value, dict):
            dashboard = value.get("dashboard", {})
            if "LOCATION" in dashboard:
                value = {**value, "dashboard": {**dashboard, "LOCATION": self.cleansed_substitute}}
        return super().cleanse_setting(key, value)
