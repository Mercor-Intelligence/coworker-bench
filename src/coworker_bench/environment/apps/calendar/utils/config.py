import os

_apps_data_root = os.getenv("APP_APPS_DATA_ROOT", "/.apps_data")
CALENDAR_DATA_ROOT = os.getenv("APP_CALENDAR_DATA_ROOT") or os.path.join(_apps_data_root, "calendar")


MAX_SUMMARY_LENGTH = 500
MAX_DESCRIPTION_LENGTH = 8000
MAX_LOCATION_LENGTH = 500


DEFAULT_LIST_LIMIT = int(os.getenv("APP_CALENDAR_LIST_DEFAULT_LIMIT", "50"))

MAX_LIST_LIMIT = int(os.getenv("APP_CALENDAR_LIST_MAX_LIMIT", "100"))
