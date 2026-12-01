from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from typing import Optional

APP_TITLE = "MARK/01 — Social Growth System"
DB_PATH = Path(os.getenv("FOLLOWERS_DB_PATH", "data/followers_team.db"))
UPLOAD_DIR = Path(os.getenv("FOLLOWERS_UPLOAD_DIR", "data/uploads"))
BACKUP_DIR = Path(os.getenv("FOLLOWERS_BACKUP_DIR", "backups"))
BACKUP_RETENTION = int(os.getenv("FOLLOWERS_BACKUP_RETENTION", "8"))
BACKUP_INTERVAL_DAYS = int(os.getenv("FOLLOWERS_BACKUP_INTERVAL_DAYS", "7"))
SESSION_IDLE_TIMEOUT_MINUTES = max(1, int(os.getenv("SESSION_IDLE_TIMEOUT_MINUTES", "60")))
SESSION_MAX_AGE_HOURS = max(1, int(os.getenv("SESSION_MAX_AGE_HOURS", "12")))
LOGIN_MAX_ATTEMPTS = max(1, int(os.getenv("LOGIN_MAX_ATTEMPTS", "5")))
LOGIN_ATTEMPT_WINDOW_MINUTES = max(1, int(os.getenv("LOGIN_ATTEMPT_WINDOW_MINUTES", "15")))
LOGIN_LOCKOUT_MINUTES = max(1, int(os.getenv("LOGIN_LOCKOUT_MINUTES", "15")))

ROLE_ADMIN = "admin"
ROLE_MANAGER = "manager"
ROLE_VIEWER = "viewer"
ROLES = [ROLE_ADMIN, ROLE_MANAGER, ROLE_VIEWER]
ROLE_LABELS = {
    ROLE_ADMIN: "Admin",
    ROLE_MANAGER: "Manager",
    ROLE_VIEWER: "Viewer",
}
PERMISSIONS = {
    # Only admins call Meta / Instagram APIs (heavy, slow requests) and see
    # technical details such as sync results, tokens and cabinet settings.
    ROLE_ADMIN: {
        "view_dashboard", "view_reports", "export_reports", "upload_meta",
        "edit_reports", "view_history", "manage_users", "manage_backups",
        "view_fb_ads", "manage_fb_ads", "sync_instagram", "run_api_sync", "view_technical",
    },
    ROLE_MANAGER: {
        "view_dashboard", "view_reports", "export_reports", "upload_meta",
        "edit_reports", "view_history", "view_fb_ads",
    },
    ROLE_VIEWER: {"view_dashboard", "view_reports", "export_reports", "view_history", "view_fb_ads"},
}

META_ID_COL = "ID публикации"
META_FOLLOWERS_COL = "Подписки"
META_LINK_COL = "Постоянная ссылка"
META_REACH_COL = "Охват"
META_ACCOUNT_USERNAME_COL = "Имя пользователя аккаунта"
META_ACCOUNT_NAME_COL = "Название аккаунта"
META_PUBLISHED_AT_COL = "Время публикации"
META_COLUMN_ALIASES = {
    META_ID_COL: ["Post ID"],
    META_FOLLOWERS_COL: ["Follows"],
    META_LINK_COL: ["Permalink"],
    META_REACH_COL: ["Reach"],
    META_ACCOUNT_USERNAME_COL: ["Account username"],
    META_ACCOUNT_NAME_COL: ["Account name"],
    META_PUBLISHED_AT_COL: ["Publish time"],
}

# Historical import aliases that must resolve to the real Instagram usernames.
ACCOUNT_ALIASES = {
    "novakid_italia": "novakiditalia",
    "novakid_spain": "novakidespana",
    # The RU account was renamed on Instagram; novakid_english is current.
    "novakidschool": "novakid_english",
}

REQUIRED_META = [META_ID_COL, META_FOLLOWERS_COL, META_LINK_COL, META_ACCOUNT_USERNAME_COL, META_PUBLISHED_AT_COL]
MONTH_NAMES = {
    "01": "January",
    "02": "February",
    "03": "March",
    "04": "April",
    "05": "May",
    "06": "June",
    "07": "July",
    "08": "August",
    "09": "September",
    "10": "October",
    "11": "November",
    "12": "December",
}


def now_utc() -> str:
    return datetime.utcnow().isoformat(timespec="seconds") + "Z"


def parse_utc(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", ""))
    except ValueError:
        return None
