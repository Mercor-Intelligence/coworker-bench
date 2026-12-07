import os

_apps_data_root = os.getenv("APP_APPS_DATA_ROOT", "/.apps_data")
MAIL_DATA_ROOT = os.getenv("APP_MAIL_DATA_ROOT") or os.path.join(_apps_data_root, "mail")

MBOX_FILENAME = os.getenv("APP_MAIL_MBOX_FILENAME", "sent.mbox")

# Ceiling on one attachment's bytes before base64; bounds memory and mbox growth.
MAX_ATTACHMENT_BYTES = int(os.getenv("APP_MAIL_MAX_ATTACHMENT_BYTES", str(5 * 1024 * 1024)))

MAX_ATTACHMENT_COUNT = int(os.getenv("APP_MAIL_MAX_ATTACHMENT_COUNT", "10"))

ATTACHMENT_PAGE_CHARS = int(os.getenv("APP_MAIL_ATTACHMENT_PAGE_CHARS", "4000"))

DEFAULT_LIST_LIMIT = int(os.getenv("APP_MAIL_LIST_DEFAULT_LIMIT", "50"))

MAX_LIST_LIMIT = int(os.getenv("APP_MAIL_LIST_MAX_LIMIT", "100"))
