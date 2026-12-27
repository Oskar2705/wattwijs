"""Instellingen, allemaal via omgevingsvariabelen (zie .env.example)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo


def _bool(name: str, default: bool = False) -> bool:
    val = os.getenv(name)
    if val is None or val == "":
        return default
    return val.strip().lower() in {"1", "true", "yes", "ja", "on"}


def _float(name: str, default: float) -> float:
    val = os.getenv(name)
    return float(val) if val not in (None, "") else default


def _int(name: str, default: int) -> int:
    val = os.getenv(name)
    return int(val) if val not in (None, "") else default


def _str(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def battery_control_mode(spec: str) -> str:
    """BATTERY_CONTROL: "uit" (alleen lezen), "proef" (plan tonen, niets sturen) of "aan"."""
    v = (spec or "").strip().lower()
    if v in {"1", "true", "yes", "ja", "on", "aan"}:
        return "aan"
    return "proef" if v in {"proef", "test", "dry"} else "uit"


def _optfloat(name: str) -> float | None:
    val = (os.getenv(name) or "").strip().replace(",", ".")
    try:
        return float(val) if val else None
    except ValueError:
        return None


DEFAULT_TIMER_MINUTES = [30, 60, 90, 120, 180]


def parse_minutes(spec: str) -> list[int]:
    """"15,30,60" -> [15, 30, 60]: oplopend, zonder dubbele, tussen 1 minuut en 24 uur, hooguit 8."""
    out: set[int] = set()
    for part in (spec or "").replace(";", ",").split(","):
        part = part.strip()
        if part.isdigit() and 1 <= int(part) <= 24 * 60:
            out.add(int(part))
    return sorted(out)[:8] or list(DEFAULT_TIMER_MINUTES)


@dataclass
class Config:
    # Algemeen
    demo: bool = field(default_factory=lambda: _bool("DEMO"))
    tz_name: str = field(default_factory=lambda: _str("TZ", "Europe/Amsterdam"))
    data_dir: str = field(default_factory=lambda: _str("DATA_DIR", "/data"))
    app_url: str = field(default_factory=lambda: _str("APP_URL"))
    app_name: str = field(default_factory=lambda: _str("APP_NAME", "Wattwijs") or "Wattwijs")  # naam van de app
    app_short_name: str = field(default_factory=lambda: _str("APP_SHORT_NAME"))  # onder het icoon; leeg = APP_NAME
    site_name: str = field(default_factory=lambda: _str("SITE_NAME", ""))  # naam van het huis, naast de appnaam
    basic_auth_user: str = field(default_factory=lambda: _str("BASIC_AUTH_USER"))
    basic_auth_pass: str = field(default_factory=lambda: _str("BASIC_AUTH_PASS"))

    # Thuisbatterij (Voltdeer / AECC) - levert ook de P1-meterwaarde
    battery_host: str = field(default_factory=lambda: _str("BATTERY_HOST"))
    battery_port: int = field(default_factory=lambda: _int("BATTERY_PORT", 8080))
    battery_poll_s: float = field(default_factory=lambda: _float("BATTERY_POLL_SECONDS", 5))
    # Slim laden (app/batterycontrol.py): 0 = alleen lezen, proef = plan tonen maar niets sturen, 1 = aansturen
    battery_control: str = field(default_factory=lambda: battery_control_mode(_str("BATTERY_CONTROL")))
    battery_capacity_kwh: float = field(default_factory=lambda: _float("BATTERY_CAPACITY_KWH", 5.12))
    # Meer dan 800 W alleen als de batterij op een eigen groep zit
    battery_charge_w: float = field(default_factory=lambda: min(2500.0, max(100.0, _float("BATTERY_CHARGE_W", 800))))
    battery_discharge_w: float = field(default_factory=lambda: min(2500.0, max(100.0, _float("BATTERY_DISCHARGE_W", 800))))
    battery_min_soc: int = field(default_factory=lambda: min(50, max(5, _int("BATTERY_MIN_SOC", 10))))
    battery_max_soc: int = field(default_factory=lambda: min(100, max(60, _int("BATTERY_MAX_SOC", 100))))
    # Wat er van elke geladen kWh weer uitkomt, heen en terug
    battery_efficiency: float = field(default_factory=lambda: min(1.0, max(0.5, _float("BATTERY_EFFICIENCY", 0.80))))
    grid_invert: bool = field(default_factory=lambda: _bool("GRID_INVERT"))

    # Slimme meter rechtstreeks (los van de batterij)
    p1_host: str = field(default_factory=lambda: _str("P1_HOST"))
    p1_type: str = field(default_factory=lambda: _str("P1_TYPE", "smeter"))  # smeter | homewizard
    p1_poll_s: float = field(default_factory=lambda: _float("P1_POLL_SECONDS", 5))

    # SolarEdge
    se_modbus_host: str = field(default_factory=lambda: _str("SOLAREDGE_MODBUS_HOST"))
    se_modbus_port: int = field(default_factory=lambda: _int("SOLAREDGE_MODBUS_PORT", 1502))
    se_modbus_poll_s: float = field(default_factory=lambda: _float("SOLAREDGE_MODBUS_POLL_SECONDS", 5))
    se_username: str = field(default_factory=lambda: _str("SOLAREDGE_USERNAME"))
    se_password: str = field(default_factory=lambda: _str("SOLAREDGE_PASSWORD"))
    se_site_id: str = field(default_factory=lambda: _str("SOLAREDGE_SITE_ID"))
    se_cloud_poll_s: float = field(default_factory=lambda: _float("SOLAREDGE_CLOUD_POLL_SECONDS", 120))

    # DeWarmte
    dw_username: str = field(default_factory=lambda: _str("DEWARMTE_USERNAME"))
    dw_password: str = field(default_factory=lambda: _str("DEWARMTE_PASSWORD"))
    # Verwarming via tado° X (koppelen gaat in de app, tabblad Klimaat)
    tado_enabled: bool = field(default_factory=lambda: _bool("TADO_ENABLED", False))
    # Zonder Auto-Assist mag je 100 aanvragen per dag doen: elke 20 minuten uitlezen past daarin.
    tado_poll_minutes: float = field(default_factory=lambda: max(2.0, _float("TADO_POLL_MINUTES", 20)))
    # Hoe lang een handmatige temperatuur geldt: next_block (tot het volgende blok in het schema) of manual
    tado_manual_until: str = field(default_factory=lambda: _str("TADO_MANUAL_UNTIL", "next_block"))
    # Knop "Opwarmen" (en de snelkoppeling "ik kom naar huis"): temperatuur en hoe lang
    # Eigen namen per tado-kamer, bv. "1=Woonkamer" (het nummer staat in het tabblad Klimaat als de naam ontbreekt)
    tado_room_names: str = field(default_factory=lambda: _str("TADO_ROOM_NAMES"))
    tado_comfort_temp: float = field(default_factory=lambda: _float("TADO_COMFORT_TEMP", 21))
    tado_comfort_hours: float = field(default_factory=lambda: _float("TADO_COMFORT_HOURS", 3))
    # Knop "Afwezig": zo laag terwijl je weg bent, en zoveel uur voor je thuiskomst weer naar het schema
    # (een warmtepomp warmt langzaam en het zuinigst met lage aanvoer, dus ruim op tijd beginnen)
    tado_away_temp: float = field(default_factory=lambda: _float("TADO_AWAY_TEMP", 16))
    tado_away_lead_hours: float = field(default_factory=lambda: _float("TADO_AWAY_LEAD_HOURS", 2.5))
    # Airco's (Mitsubishi Heavy WF-RAC): "Name=host[:port];Name=host[:port]"
    airco_units: str = field(default_factory=lambda: _str("AIRCO_UNITS"))
    # 0 = alleen uitlezen, het tabblad Airco toont dan geen knoppen
    airco_control: bool = field(default_factory=lambda: _bool("AIRCO_CONTROL", True))
    airco_poll_s: float = field(default_factory=lambda: max(30.0, _float("AIRCO_POLL_SECONDS", 60)))
    # Geschat vermogen van een draaiende compressor tot de unit zelf een meting heeft gegeven
    airco_default_w: float = field(default_factory=lambda: _float("AIRCO_DEFAULT_W", 500))
    # Keuzes onder de timerknop, in minuten
    airco_timer_minutes: list[int] = field(default_factory=lambda: parse_minutes(_str("AIRCO_TIMER_MINUTES")))
    dw_poll_s: float = field(default_factory=lambda: _float("DEWARMTE_POLL_SECONDS", 60))

    # Paneelcontrole
    panel_threshold_pct: float = field(default_factory=lambda: _float("PANEL_THRESHOLD_PERCENT", 20))
    panel_consecutive_days: int = field(default_factory=lambda: _int("PANEL_CONSECUTIVE_DAYS", 2))
    panel_min_reference_wh: float = field(default_factory=lambda: _float("PANEL_MIN_REFERENCE_WH", 100))
    # Fysieke ligging: rijen gescheiden door ';', panelen van links naar rechts gescheiden door ','
    panel_layout: str = field(default_factory=lambda: _str("PANEL_LAYOUT"))
    panel_check_time: str = field(default_factory=lambda: _str("PANEL_CHECK_TIME", "21:30"))
    # How often today's per-panel yield is fetched during daylight (the portal itself updates about every 15 min)
    panel_refresh_minutes: int = field(default_factory=lambda: max(5, _int("PANEL_REFRESH_MINUTES", 15)))
    panel_recovery_mail: bool = field(default_factory=lambda: _bool("PANEL_RECOVERY_MAIL", True))
    # Overdag pas een oordeel per paneel tonen als de buren minstens zoveel hebben opgewekt;
    # met weinig opbrengst (ochtend, schaduw van lage zon) schommelt het percentage te veel.
    panel_daytime_min_wh: float = field(default_factory=lambda: _float("PANEL_DAYTIME_MIN_WH", 300))
    panel_backfill_days: int = field(default_factory=lambda: _int("PANEL_BACKFILL_DAYS", 14))

    # Stroomprijzen (Frank Energie, openbare API zonder login)
    prices_enabled: bool = field(default_factory=lambda: _bool("PRICES_ENABLED", True))
    gas_base_m3_per_day: float = field(default_factory=lambda: _float("GAS_BASE_M3_PER_DAY", 0))
    contract_start: str = field(default_factory=lambda: _str("CONTRACT_START", "2027-01-01"))
    export_multiplier: float = field(default_factory=lambda: _float("EXPORT_MULTIPLIER", 1.0))
    export_fee_eur: float = field(default_factory=lambda: _float("EXPORT_FEE_EUR", 0.0))
    price_negative_mail: bool = field(default_factory=lambda: _bool("PRICE_NEGATIVE_MAIL", True))
    price_backfill_days: int = field(default_factory=lambda: _int("PRICE_BACKFILL_DAYS", 62))

    # Pushmeldingen (webapp op het beginscherm)
    push_enabled: bool = field(default_factory=lambda: _bool("PUSH_ENABLED", True))
    push_contact: str = field(default_factory=lambda: _str("PUSH_CONTACT"))
    # Meldingen naar de iOS-app (zie app/apns.py en ios/README.md)
    apns_key_file: str = field(default_factory=lambda: _str("APNS_KEY_FILE"))
    apns_key_id: str = field(default_factory=lambda: _str("APNS_KEY_ID"))
    apns_team_id: str = field(default_factory=lambda: _str("APNS_TEAM_ID"))
    apns_topic: str = field(default_factory=lambda: _str("APNS_TOPIC"))
    push_morning_time: str = field(default_factory=lambda: _str("PUSH_MORNING_TIME", "07:30"))
    push_evening_time: str = field(default_factory=lambda: _str("PUSH_EVENING_TIME", "21:00"))
    push_weekly_time: str = field(default_factory=lambda: _str("PUSH_WEEKLY_TIME", "19:00"))  # zondag
    push_block_hours: float = field(default_factory=lambda: _float("PUSH_BLOCK_HOURS", 2))
    push_block_window: str = field(default_factory=lambda: _str("PUSH_BLOCK_WINDOW", "07:00-23:00"))
    # Zonverwachting voor de ochtendtip (Open-Meteo). Leeg = uit.
    latitude: float | None = field(default_factory=lambda: _optfloat("LATITUDE"))
    longitude: float | None = field(default_factory=lambda: _optfloat("LONGITUDE"))
    solar_tip_min_w: float = field(default_factory=lambda: _float("SOLAR_TIP_MIN_W", 600))
    # Pushbericht bij teruglevering. Leeg = vanaf CONTRACT_START (einde salderen).
    push_export_from: str = field(default_factory=lambda: _str("PUSH_EXPORT_FROM"))
    push_export_w: float = field(default_factory=lambda: _float("PUSH_EXPORT_W", 500))
    push_export_minutes: float = field(default_factory=lambda: _float("PUSH_EXPORT_MINUTES", 10))
    push_export_cooldown_h: float = field(default_factory=lambda: _float("PUSH_EXPORT_COOLDOWN_HOURS", 3))
    # Herinnering om de verwarming weer terug te zetten na de tip om hem hoger te zetten
    push_heat_back_time: str = field(default_factory=lambda: _str("PUSH_HEAT_BACK_TIME", "17:00"))

    # Nachtelijke back-up van de metingen in DATA_DIR/backup: zoveel dagen bewaren, 0 = uit
    backup_keep_days: int = field(default_factory=lambda: _int("BACKUP_KEEP_DAYS", 7))

    # Mail
    smtp_host: str = field(default_factory=lambda: _str("SMTP_HOST"))
    smtp_port: int = field(default_factory=lambda: _int("SMTP_PORT", 587))
    smtp_user: str = field(default_factory=lambda: _str("SMTP_USER"))
    smtp_password: str = field(default_factory=lambda: _str("SMTP_PASSWORD"))
    smtp_security: str = field(default_factory=lambda: _str("SMTP_SECURITY", "starttls"))  # starttls | ssl | none
    mail_from: str = field(default_factory=lambda: _str("MAIL_FROM"))
    alert_to: str = field(default_factory=lambda: _str("ALERT_TO"))
    admin_to: str = field(default_factory=lambda: _str("ADMIN_TO"))
    offline_alert_minutes: int = field(default_factory=lambda: _int("OFFLINE_ALERT_MINUTES", 120))

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.tz_name)

    @property
    def mail_enabled(self) -> bool:
        return bool(self.smtp_host and self.mail_from)

    @staticmethod
    def split(addresses: str) -> list[str]:
        return [a.strip() for a in addresses.split(",") if a.strip()]


config = Config()
