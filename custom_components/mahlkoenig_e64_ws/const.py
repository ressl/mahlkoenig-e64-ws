"""Constants for the Mahlkönig E64 WS integration."""

from __future__ import annotations

DOMAIN = "mahlkoenig_e64_ws"
VERSION = "1.2.2"
MANUFACTURER = "Mahlkönig"
DEFAULT_MODEL = "E64 WS"

# Frontend Lovelace custom cards
FRONTEND_URL_BASE = "/mahlkoenig_e64_ws"
FRONTEND_CARD_FILENAME = "mahlkoenig-e64-ws-cards.js"
FRONTEND_CARD_URL = f"{FRONTEND_URL_BASE}/{FRONTEND_CARD_FILENAME}?v={VERSION}"

# Mahlkönig Sync Cloud API (official OpenAPI endpoints)
CLOUD_BASE_URL = "https://sync.mahlkoenig.com"
CLOUD_AUTH_TOKEN_PATH = "/api/security-service/auth/token"
CLOUD_AUTH_REFRESH_PATH = "/api/security-service/auth/refresh"
CLOUD_AUTH_ACCOUNT_PATH = "/api/security-service/auth/account"

CLOUD_DASHBOARD_STORES_MANAGED_PATH = "/api/dashboard-service/store/query-managed"
CLOUD_DASHBOARD_STORES_PATH = "/api/dashboard-service/store/query"
CLOUD_DASHBOARD_SHOT_HISTORY_PATH = "/api/dashboard-service/shot-history/query"

CLOUD_ADMIN_MY_PROFILE_PATH = "/api/admin-service/profile/my-profile"
CLOUD_ADMIN_STORES_MANAGED_PATH = "/api/admin-service/store/query-managed"
CLOUD_ADMIN_DEVICES_PATH = "/api/admin-service/device/query"
CLOUD_ADMIN_GRIND_EVENTS_PATH = "/api/admin-service/event/grind-event/query"
CLOUD_ADMIN_BREW_EVENTS_PATH = "/api/admin-service/event/brew-event/query"
CLOUD_ADMIN_DEVICE_STATUS_PATH = "/api/admin-service/event/device-status/query"
CLOUD_ADMIN_DEVICE_SETTINGS_PATH = "/api/admin-service/event/device-settings/query"
CLOUD_ADMIN_ERROR_EVENTS_PATH = "/api/admin-service/event/error-event/query"
CLOUD_ADMIN_QUICK_STATS_PATH = "/api/admin-service/stats/store/quick-stats"
CLOUD_ADMIN_GRIND_REPORT_PATH = "/api/admin-service/report/grind-count-report"
CLOUD_ADMIN_RECIPES_QUERY_PATH = "/api/admin-service/cloud-recipe/query"
CLOUD_ADMIN_RECIPES_CREATE_PATH = "/api/admin-service/cloud-recipe/create"
CLOUD_ADMIN_RECIPES_MERGE_PATH = "/api/admin-service/cloud-recipe/merge"
CLOUD_ADMIN_RECIPE_SLOTS_FIND_PATH = "/api/admin-service/cloud-recipe-slot/find-device-slots"
CLOUD_ADMIN_RECIPE_SLOTS_PUT_PATH = "/api/admin-service/cloud-recipe-slot/put-many"
CLOUD_ADMIN_RECIPE_THRESHOLD_GET_PATH = "/api/admin-service/recipe-threshold/"
CLOUD_ADMIN_RECIPE_THRESHOLD_PUT_PATH = "/api/admin-service/recipe-threshold/put"
CLOUD_ADMIN_FIRMWARE_QUERY_PATH = "/api/admin-service/firmware/query"
CLOUD_ADMIN_NOTIF_UNREAD_PATH = "/api/admin-service/notification/unreadCount"
CLOUD_ADMIN_NOTIF_QUERY_PATH = "/api/admin-service/notification/query"
CLOUD_ADMIN_NOTIF_MARK_READ_PATH = "/api/admin-service/notification/markRead"

# Device-service endpoints (accessible on both Home/Consumer & Commercial accounts)
CLOUD_DEVICE_LATEST_GRIND_PATH = "/api/device-service/grind-event/latest"
CLOUD_DEVICE_BREW_FIND_PATH = "/api/device-service/brew-event/find"
CLOUD_DEVICE_INFO_PATH = "/api/device-service/device/"
CLOUD_DEVICE_FIRMWARE_CHECK_PATH = "/api/device-service/firmware/checkUpdate"

CLOUD_TOKEN_TTL_S = 480  # tokens live ~600s; re-authenticate cleanly before expiry
CLOUD_LOOKBACK_DAYS = 14
RECENT_GRINDS_LIMIT = 30

# Local Grind-by-Sync (Xenia M2M HTTP protocol on LAN)
GBS_PATH_MACHINE = "/api/v2/machine"
GBS_PATH_MAKO = "/api/v2/mako"
GBS_PATH_BREWRATIO = "/api/v2/brewratio"
GBS_PATH_SCRIPTS_EXECUTE = "/api/v2/scripts/execute"

GBS_POLL_INTERVAL_S = 2.0
GBS_CONNECTED_TIMEOUT_S = 10.0
GBS_MIN_EXTRACTION_TIME_MS = 10_000
GBS_MAX_EXTRACTION_TIME_MS = 80_000
GBS_MAX_BODY_BYTES = 4096
GBS_EXTRACTION_STATUS_IDLE = 0
GBS_EXTRACTION_STATUS_BREWING = 1
GBS_EXTRACTION_STATUS_USER_ABORT = 2
GBS_EXTRACTION_STATUS_FINISHED = 1
GBS_HEATED_TOLERANCE_C = 2.0
GBS_TANK_LEVEL_FULL = 1
GBS_TANK_LEVEL_EMPTY = 0
GBS_MARO_FAST_POLL_INITIAL_DELAY_S = 20.0
GBS_MARO_FAST_POLL_INTERVAL_S = 10.0
GBS_MARO_FAST_POLL_MAX_ATTEMPTS = 8

# Local On-Grinder HTTPS / REST / WSS Live Telemetry & Local SQLite DB
LOCAL_WSS_DEFAULT_PORT = 9997
LOCAL_LOGIN_PATH = "/rest_api/login"
LOCAL_DOWNLOAD_DATABASE_PATH = "/rest_api/download_database"
LOCAL_DOWNLOAD_LOGS_PATH = "/rest_api/download_machine_logs"
LOCAL_WIFI_INFO_PATH = "/rest_api/get_wifi_info"
LOCAL_SCAN_WIFI_PATH = "/rest_api/scan_wifi"
LOCAL_MACHINE_INFO_PATH = "/rest_api/get_machine_info"
LOCAL_FW_UPDATE_STATE_PATH = "/rest_api/get_fw_update_state"
LOCAL_REBOOT_PATH = "/rest_api/reboot"
LOCAL_PING_PATH = "/rest_api/ping"
LOCAL_VERSION_INFO_PATH = "/includeVersionInfo.php"
LOCAL_UPLOAD_SPLASH_PATH = "/upload_splash_screen.php"
LOCAL_DEFAULT_ROLE = "Owner"
LOCAL_READ_ONLY_COMMANDS = (
    "RequestDriverState",
    "RequestDriverConfig",
    "RequestNachineInfo",
)
LOCAL_DEV_READ_COMMANDS = (
    "RequestConfigManagerSettings",
    "RequestLogMessages",
    "RequestAdcConfig",
)
LOCAL_STOCK_GRINDER_ACTIONS = ("EspReset",)
LOCAL_DEV_GRINDER_ACTIONS = (
    "SetAgsaTargetDdValue",
    "StopAgsa",
    "StartGrindGbw",
    "StartGrindGbt",
    "StartGrindManual",
    "Stop",
    "StartTara",
    "StartCalibration",
    "SetBacklightBrightness",
    "ToggleBacklightPower",
    "NozzleLightRunStandby",
    "NozzleLightStop",
    "SetFanTemperatureCtrlEnabled",
    "SetFan1Duty",
    "SetFan2Duty",
    "SetLanguage",
    "AddBrewEvent",
    "RcRotary",
    "RcRotaryClick",
    "RcRotaryLong",
    "RcRotaryDouble",
    "RcTopLeftClick",
    "RcTopLeftLong",
    "RcTopLeftPress",
    "RcTopLeftRelease",
    "RcBottomLeftClick",
)
LOCAL_DB_MAX_BYTES = 20 * 1024 * 1024
LOCAL_LOGS_MAX_BYTES = 20 * 1024 * 1024
LOCAL_SPLASH_MAX_BYTES = 2 * 1024 * 1024
LOCAL_DB_MIN_REFRESH_INTERVAL_S = 30.0
LOCAL_DB_PERIODIC_INTERVAL_S = 300.0
LOCAL_WIFI_SCAN_INTERVAL_S = 900.0
LOCAL_WSS_ACTIVE_POLL_S = 0.5
LOCAL_DISC_LIFETIME_S = 900_000.0  # 250 h = 100% wear (verified from libNgxUi.so)
DEV_BURR_MIN_UM = 50.0  # Hard safety floor (500 deci-µm) to prevent burr contact
DEV_BURR_MAX_UM = 1200.0  # Hard safety ceiling (12000 deci-µm)

# Config entry keys
CONF_ENABLE_CLOUD = "enable_cloud"
CONF_CLOUD_USERNAME = "cloud_username"
CONF_CLOUD_PASSWORD = "cloud_password"
CONF_STORE_ID = "store_id"
CONF_STORE_NAME = "store_name"
CONF_COMPANY_ID = "company_id"
CONF_DEVICE_ID = "device_id"
CONF_DEVICE_SERIAL = "device_serial"
CONF_DEVICE_NAME = "device_name"

CONF_ENABLE_GBS = "enable_gbs"
CONF_GBS_BIND_HOST = "gbs_bind_host"
CONF_GBS_PORT = "gbs_port"
CONF_GBS_FINISHING_HOLD = "gbs_finishing_hold"
CONF_GBS_SHOT_WINDOW = "gbs_shot_window"
CONF_GBS_MACHINE_SERIAL = "gbs_machine_serial"
CONF_GBS_ACCEPT_BROWSER_HEADERS = "gbs_accept_browser_headers"
CONF_MARO_AUTO_SYNC = "maro_auto_sync"

CONF_ENABLE_LOCAL_WSS = "enable_local_wss"
CONF_LOCAL_HOST = "local_host"
CONF_LOCAL_WSS_PORT = "local_wss_port"
CONF_LOCAL_ROLE = "local_role"
CONF_LOCAL_PASSWORD = "local_password"
CONF_LOCAL_VERIFY_SSL = "local_verify_ssl"
CONF_LOCAL_CERTIFICATE = "local_certificate"

LOCAL_CERTIFICATE_WARNING_DAYS = 30
LOCAL_WSS_TOLERATED_FAILURES = 2

# Polling & threshold options
CONF_SCAN_INTERVAL = "scan_interval"
CONF_STATS_SCAN_INTERVAL = "stats_scan_interval"
CONF_BURR_HEALTH_THRESHOLD = "burr_health_threshold"
CONF_LOCAL_WSS_LIVE_POLL = "local_wss_live_poll"
CONF_ENABLE_LOCAL_DEV_CONTROL = "enable_local_dev_control"

DEFAULT_SCAN_INTERVAL = 60
DEFAULT_STATS_SCAN_INTERVAL = 300
DEFAULT_LOCAL_WSS_LIVE_POLL = 5
SLOW_TIER_INTERVAL = 1800

DEFAULT_GBS_BIND_HOST = "0.0.0.0"
DEFAULT_GBS_PORT = 80
DEFAULT_GBS_FINISHING_HOLD = 6.0
DEFAULT_GBS_SHOT_WINDOW = 180
DEFAULT_GBS_MACHINE_SERIAL = "0000000000"
DEFAULT_BURR_HEALTH_THRESHOLD = 15

# Home Assistant events
EVENT_NEW_GRIND = f"{DOMAIN}_new_grind"
EVENT_GBS_GRIND = f"{DOMAIN}_gbs_grind"
EVENT_GBS_BREW_START = f"{DOMAIN}_gbs_brew_start"
EVENT_GBS_SHOT_REPORTED = f"{DOMAIN}_gbs_shot_reported"
EVENT_MARO_NEW_SHOT = "maro_model_1_new_shot"
EVENT_MARO_STATUS_CHANGED = "maro_model_1_status_changed"
