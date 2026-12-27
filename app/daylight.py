"""Is het donker? Uit de stand van de zon, zonder internet.

Een SolarEdge-omvormer slaapt als er geen zon is en geeft dan soms geen antwoord. Dat is geen storing:
de opwek is dan gewoon 0. Zonder LATITUDE/LONGITUDE rekenen we met het midden van Nederland."""

from __future__ import annotations

import math
from datetime import datetime, timezone

from .config import config

DARK_BELOW_DEG = 3.0  # met de zon zo laag wekken panelen vrijwel niets op
DEFAULT = (52.1, 5.3)


def sun_elevation(ts: float, lat: float, lon: float) -> float:
    """Hoogte van de zon boven de horizon in graden (benadering, ruim binnen een graad)."""
    t = datetime.fromtimestamp(ts, timezone.utc)
    hours = t.hour + t.minute / 60 + t.second / 3600
    g = 2 * math.pi / 365 * (t.timetuple().tm_yday - 1 + (hours - 12) / 24)
    decl = (0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g) - 0.006758 * math.cos(2 * g)
            + 0.000907 * math.sin(2 * g) - 0.002697 * math.cos(3 * g) + 0.00148 * math.sin(3 * g))
    eq_min = 229.18 * (0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g)
                       - 0.014615 * math.cos(2 * g) - 0.040849 * math.sin(2 * g))
    angle = math.radians((hours * 60 + eq_min + 4 * lon) / 4 - 180)
    la = math.radians(lat)
    return math.degrees(math.asin(math.sin(la) * math.sin(decl) + math.cos(la) * math.cos(decl) * math.cos(angle)))


def is_dark(ts: float) -> bool:
    if config.latitude is not None and config.longitude is not None:
        lat, lon = config.latitude, config.longitude
    elif config.tz_name in ("Europe/Amsterdam", "Europe/Brussels"):
        lat, lon = DEFAULT
    else:
        return False  # plek onbekend: dan liever niets aannemen
    return sun_elevation(ts, lat, lon) < DARK_BELOW_DEG
