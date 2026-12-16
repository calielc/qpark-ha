"""Constants for the Q-Park integration."""

from datetime import timedelta

DOMAIN = "qpark"
README_URL = "https://github.com/calielc/qpark-ha#setup"

CONF_API_KEY = "api_key"
CONF_ACCESS_TOKEN = "access_token"
CONF_REFRESH_TOKEN = "refresh_token"
CONF_EXPIRES_AT = "expires_at"

# Options: what the "Start parking" button uses.
CONF_ZONE_UID = "zone_uid"
CONF_ZONE_CODE = "zone_code"
CONF_ZONE_COUNTRY_CODE = "zone_country_code"
CONF_ZONE_PROVIDER = "zone_provider"
CONF_PARKING_TYPE = "parking_type"
CONF_LICENSE_PLATE = "license_plate"
CONF_PLATE_COUNTRY_CODE = "plate_country_code"
CONF_PAYMENT_SETUP_ID = "payment_setup_id"
CONF_DURATION = "duration"
CONF_AUTO_REFRESH = "auto_refresh"  # read Q-Park on a timer; when off, only on demand
CONF_SCAN_INTERVAL = "scan_interval"  # minutes between automatic reads

DEFAULT_COUNTRY_CODE = "NL"
DEFAULT_DURATION = 0  # minutes; 0 means no end time

DEFAULT_SCAN_INTERVAL_MINUTES = 5
SCAN_INTERVAL = timedelta(minutes=DEFAULT_SCAN_INTERVAL_MINUTES)
SCAN_JITTER_SECONDS = 60  # each read comes up to this much earlier or later than the interval
MIN_SCAN_INTERVAL = timedelta(seconds=30)
