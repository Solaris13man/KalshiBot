"""NWS forecast fetch and the day's-high probability distribution model.

Settlement reality (spec §1, §6): each Kalshi daily-high market resolves off the
final NWS Daily Climate Report for a *specific station* (e.g. KNYC for New York),
in **local standard time**. So both our forecast and our settlement check must
target that exact station and the LST high window.

The distribution model is pluggable: :class:`DistributionModel` is the contract,
:class:`GaussianHighTempModel` is the default (Gaussian centered on the NWS
forecast high with sigma scaled by lead time). An empirical/ensemble error model
can be dropped in later without touching the strategy.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from statistics import NormalDist
from typing import Protocol
from zoneinfo import ZoneInfo

import requests

log = logging.getLogger("kalshi_bot.weather")

NWS_API = "https://api.weather.gov"
# Identify ourselves per NWS API etiquette.
USER_AGENT = "kalshi-weather-bot (contact: ops@kalshi-bot.local)"


@dataclass(frozen=True)
class CityConfig:
    """Per-city settlement + forecast configuration.

    NOTE: ``station_id`` is the NWS settlement station and MUST be verified
    against each market's contract-terms PDF before trading live. ``lat``/``lon``
    are used only to resolve the NWS forecast gridpoint.
    """

    name: str
    station_id: str          # NWS climate station, e.g. "KNYC"
    series_ticker: str       # Kalshi series, e.g. "KXHIGHNY"
    lat: float
    lon: float
    tz: str                  # IANA tz of the station, for LST window handling


# Defaults for the spec's TARGET_CITIES. Station IDs / series tickers are the
# best-known values and are flagged for verification against live contract terms.
CITY_CONFIGS: dict[str, CityConfig] = {
    "NYC": CityConfig("NYC", "KNYC", "KXHIGHNY", 40.7790, -73.9692, "America/New_York"),
    "Chicago": CityConfig("Chicago", "KMDW", "KXHIGHCHI", 41.7860, -87.7524, "America/Chicago"),
    "Austin": CityConfig("Austin", "KAUS", "KXHIGHAUS", 30.1830, -97.6800, "America/Chicago"),
}


def get_city_config(name: str) -> CityConfig:
    cfg = CITY_CONFIGS.get(name)
    if cfg is None:
        raise KeyError(f"No CityConfig for {name!r}; add it to CITY_CONFIGS.")
    return cfg


class HighTempDistribution:
    """A probability distribution over the day's high temperature (degrees F)."""

    def __init__(self, mean: float, sigma: float) -> None:
        if sigma <= 0:
            raise ValueError("sigma must be positive")
        self.mean = mean
        self.sigma = sigma
        self._nd = NormalDist(mean, sigma)

    def cdf(self, x: float) -> float:
        return self._nd.cdf(x)

    def prob_in_range(self, low: float | None, high: float | None) -> float:
        """P(low <= high_temp < high). Integer-degree buckets are half-open.

        ``low=None`` means an open lower bound (a "X or below" contract);
        ``high=None`` means an open upper bound ("X or above").
        """
        lo = 0.0 if low is None else self.cdf(low)
        hi = 1.0 if high is None else self.cdf(high)
        return max(0.0, hi - lo)


class DistributionModel(Protocol):
    """Pluggable model: forecast high + lead time -> distribution."""

    def build(self, forecast_high: float, lead_time_days: float) -> HighTempDistribution:
        ...


class GaussianHighTempModel:
    """Gaussian centered on the NWS forecast high; sigma widens with lead time.

    The sigma schedule is a starting point tuned to roughly match published NWS
    max-temperature forecast errors (~2-3 degF day-of, growing further out). Swap
    in an empirical error model by implementing :class:`DistributionModel`.
    """

    def __init__(self, base_sigma: float = 2.5, sigma_per_day: float = 1.5) -> None:
        self.base_sigma = base_sigma
        self.sigma_per_day = sigma_per_day

    def sigma_for_lead_time(self, lead_time_days: float) -> float:
        return self.base_sigma + self.sigma_per_day * max(0.0, lead_time_days)

    def build(self, forecast_high: float, lead_time_days: float) -> HighTempDistribution:
        return HighTempDistribution(forecast_high, self.sigma_for_lead_time(lead_time_days))


def lst_high_window(target_day: date, station_tz: str) -> tuple[datetime, datetime]:
    """Return the [start, end) high-temperature window in **local standard time**.

    The NWS Daily Climate Report records the high over a fixed local-standard-time
    day. During DST that LST day, viewed in wall-clock local time, runs 1:00 AM
    -> 12:59 AM the next day. We compute it by working in the station's standard
    (non-DST) offset regardless of the calendar date.
    """
    tz = ZoneInfo(station_tz)
    # Standard-time offset = January offset (no DST in Jan for US zones).
    std_offset = datetime(target_day.year, 1, 1, tzinfo=tz).utcoffset() or timedelta(0)
    start = datetime(target_day.year, target_day.month, target_day.day, 0, 0) + (
        # express the LST midnight as a fixed UTC instant
        timedelta(0)
    )
    start_utc = (start - std_offset).replace(tzinfo=ZoneInfo("UTC"))
    end_utc = start_utc + timedelta(days=1)
    return start_utc, end_utc


class NWSClient:
    """Minimal NWS API client (free, no key)."""

    def __init__(self, session: requests.Session | None = None, timeout: float = 15.0) -> None:
        self._session = session or requests.Session()
        self._timeout = timeout
        self._gridpoint_cache: dict[tuple[float, float], str] = {}

    def _get(self, url: str) -> dict:
        resp = self._session.get(
            url,
            headers={"User-Agent": USER_AGENT, "Accept": "application/geo+json"},
            timeout=self._timeout,
        )
        resp.raise_for_status()
        return resp.json()

    def _forecast_url(self, lat: float, lon: float, hourly: bool) -> str:
        key = (round(lat, 4), round(lon, 4))
        if key not in self._gridpoint_cache:
            meta = self._get(f"{NWS_API}/points/{lat},{lon}")
            props = meta["properties"]
            self._gridpoint_cache[key] = props["forecastHourly"] if hourly else props["forecast"]
        return self._gridpoint_cache[key]

    def forecast_high(self, city: CityConfig, target_day: date | None = None) -> float:
        """Return the forecast daytime high (degF) for ``target_day``.

        Uses the daily gridpoint forecast and picks the daytime period matching
        the target day. Falls back to the hourly forecast max if needed.
        """
        url = self._forecast_url(city.lat, city.lon, hourly=False)
        data = self._get(url)
        periods = data["properties"]["periods"]
        want = target_day or _today_in(city.tz)

        best: float | None = None
        for p in periods:
            if not p.get("isDaytime", False):
                continue
            start = datetime.fromisoformat(p["startTime"]).date()
            if start == want:
                best = _to_fahrenheit(p["temperature"], p.get("temperatureUnit", "F"))
                break
        if best is None:
            best = self._hourly_high(city, want)
        log.info("forecast high", extra={"city": city.name, "day": str(want), "high": best})
        return best

    def _hourly_high(self, city: CityConfig, target_day: date) -> float:
        url = self._forecast_url(city.lat, city.lon, hourly=True)
        data = self._get(url)
        temps = [
            _to_fahrenheit(p["temperature"], p.get("temperatureUnit", "F"))
            for p in data["properties"]["periods"]
            if datetime.fromisoformat(p["startTime"]).date() == target_day
        ]
        if not temps:
            raise RuntimeError(f"No NWS forecast data for {city.name} on {target_day}")
        return max(temps)

    def observed_high(self, city: CityConfig, target_day: date) -> float | None:
        """Approximate the official daily high from station observations.

        The authoritative settlement value is the NWS Daily Climate Report (CLI),
        which is not exposed as clean JSON. We approximate it from the station's
        observations over the LST high window. Treat as provisional until the CLI
        report posts.
        """
        start_utc, end_utc = lst_high_window(target_day, city.tz)
        url = (
            f"{NWS_API}/stations/{city.station_id}/observations"
            f"?start={_iso_z(start_utc)}&end={_iso_z(end_utc)}"
        )
        try:
            data = self._get(url)
        except requests.RequestException as exc:
            log.warning("observations fetch failed", extra={"reason": str(exc)})
            return None
        highs: list[float] = []
        for feat in data.get("features", []):
            val = feat["properties"].get("temperature", {}).get("value")
            unit = feat["properties"].get("temperature", {}).get("unitCode", "")
            if val is None:
                continue
            highs.append(_to_fahrenheit(val, "C" if "degC" in unit else "F"))
        return round(max(highs)) if highs else None


def _to_fahrenheit(value: float, unit: str) -> float:
    if unit.upper().startswith("C"):
        return value * 9.0 / 5.0 + 32.0
    return float(value)


def _today_in(tz: str) -> date:
    return datetime.now(ZoneInfo(tz)).date()


def _iso_z(dt: datetime) -> str:
    return dt.astimezone(ZoneInfo("UTC")).strftime("%Y-%m-%dT%H:%M:%SZ")
