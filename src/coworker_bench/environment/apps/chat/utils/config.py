import os

_apps_data_root = os.getenv("APP_APPS_DATA_ROOT", "/.apps_data")
CHAT_DATA_ROOT = os.getenv("APP_CHAT_DATA_ROOT") or os.path.join(_apps_data_root, "chat")
