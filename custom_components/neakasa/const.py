import logging
from datetime import timedelta

DOMAIN = "neakasa"
AES_KEY_DEFAULT = b"3J74PRUE5TKPJP32"
AES_IV_DEFAULT = b"QB8GC2X6WK39FF93"

CATEGORY_CAT_LITTER = "CatLitter"

CONF_SCAN_INTERVAL = "scan_interval"
DEFAULT_SCAN_INTERVAL = 60  # seconds
MIN_SCAN_INTERVAL = 30
MAX_SCAN_INTERVAL = 3600

# How many days of visits and cleanings to load.
CONF_HISTORY_DAYS = "history_days"
DEFAULT_HISTORY_DAYS = 7
MIN_HISTORY_DAYS = 1
MAX_HISTORY_DAYS = 30

# Keep a live connection to the cloud so changes show up within seconds.
CONF_LIVE_UPDATES = "live_updates"
DEFAULT_LIVE_UPDATES = False

# How often to look for litter boxes added to the account.
DISCOVERY_INTERVAL = timedelta(minutes=30)

# Dispatcher signal, formatted with the entry id, sent with the coordinator
# of a litter box added while the integration runs.
SIGNAL_NEW_LITTER_BOX = "neakasa_new_litter_box_{}"

_LOGGER = logging.getLogger(__package__)
