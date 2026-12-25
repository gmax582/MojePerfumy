"""Klient darmowego API Open-Meteo (bez klucza API, cache 30 min) dla kontekstu pogodowego SOTD."""

from __future__ import annotations

import time
from dataclasses import dataclass

import requests


@dataclass(frozen=True)
class CurrentWeather:
    """Aktualna pogoda dla miasta użytkownika."""

    location_name: str
    temp_c: float
    humidity_pct: float | None = None
    precipitation_mm: float = 0.0
    wind_kmh: float = 0.0
    condition: str = ""
    country_code: str = ""
    admin1: str = ""

    def suggested_season(self) -> str:
        """Mapuje rzeczywistą temperaturę (z korektą na wiatr/opady) na porę roku dla SOTD."""
        effective_temp = self.temp_c - (2.0 if self.wind_kmh >= 25.0 else 0.0)
        if effective_temp <= 7.0:
            return "winter"
        if effective_temp >= 22.0:
            return "summer"
        if effective_temp >= 15.0:
            return "spring"
        return "autumn"

    def advisory_text(self) -> str:
        """Krótka wskazówka zapachowa wynikająca z opadów, wilgotności i wiatru."""
        tips: list[str] = []
        if self.precipitation_mm >= 0.2 or self.condition in ("deszcz", "burza"):
            tips.append("deszcz: unikaj ostrych cytrusów, lepiej zagrają ciepłe/drzewne")
        if self.humidity_pct is not None and self.humidity_pct >= 75.0 and self.temp_c >= 18.0:
            tips.append("wysoka wilgotność: ogranicz słodziaki i liczbę psiknięć")
        if self.wind_kmh >= 25.0:
            tips.append("silny wiatr: wybierz mocniejszą bazę lub +1 psiknięcie")
        return " · ".join(tips)

    def summary_text(self) -> str:
        place = self.location_name
        extra_loc = ", ".join(x for x in (self.admin1, self.country_code) if x)
        if extra_loc:
            place = f"{place} ({extra_loc})"
        hum = f", wilg. {self.humidity_pct:.0f}%" if self.humidity_pct is not None else ""
        rain = f", opady {self.precipitation_mm:.1f} mm" if self.precipitation_mm > 0 else ""
        wind = f", wiatr {self.wind_kmh:.0f} km/h" if self.wind_kmh >= 20.0 else ""
        return f"{place}: {self.temp_c:.1f}°C{hum}{rain}{wind}" + (f" ({self.condition})" if self.condition else "")


_CACHE: dict[str, tuple[float, CurrentWeather]] = {}
_CACHE_TTL_SEC = 1800.0
_LAST_WEATHER_ERROR: dict[str, str] = {}


def last_weather_error(city: str) -> str:
    """Zwraca krótki opis ostatniego błędu pobierania pogody dla danego miasta (lub pusty tekst)."""
    return _LAST_WEATHER_ERROR.get((city or "").strip().casefold(), "")


def _describe_wmo_code(code: int | None) -> str:
    if code is None:
        return ""
    if code == 0:
        return "bezchmurnie"
    if code in (1, 2, 3):
        return "pochmurno"
    if code in (45, 48):
        return "mgła"
    if code in (51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82):
        return "deszcz"
    if code in (71, 73, 75, 77, 85, 86):
        return "śnieg"
    if code in (95, 96, 99):
        return "burza"
    return ""


def fetch_weather_for_city(city: str, *, timeout: float = 6.0, force: bool = False) -> CurrentWeather | None:
    """Pobiera bieżącą pogodę dla nazwy miasta z Open-Meteo (geocoding + current forecast)."""
    clean_city = (city or "").strip()
    if not clean_city:
        return None
    ck = clean_city.casefold()
    now = time.monotonic()
    if not force and ck in _CACHE and (now - _CACHE[ck][0]) < _CACHE_TTL_SEC:
        return _CACHE[ck][1]

    try:
        geo = requests.get(
            "https://geocoding-api.open-meteo.com/v1/search",
            params={"name": clean_city, "count": 5, "language": "pl", "format": "json"},
            timeout=timeout,
        )
        geo.raise_for_status()
        results = geo.json().get("results") or []
        if not results:
            _LAST_WEATHER_ERROR[ck] = f"Nie znaleziono miasta „{clean_city}”."
            return None
        # Preferuj Polskę przy niejednoznacznej nazwie, w przeciwnym razie pierwszy wynik
        loc = next((r for r in results if str(r.get("country_code") or "").upper() == "PL"), results[0])
        lat = float(loc["latitude"])
        lon = float(loc["longitude"])
        loc_name = str(loc.get("name") or clean_city)
        country_code = str(loc.get("country_code") or "").upper()
        admin1 = str(loc.get("admin1") or "")

        fc = requests.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": lat,
                "longitude": lon,
                "current": "temperature_2m,relative_humidity_2m,precipitation,wind_speed_10m,weather_code",
            },
            timeout=timeout,
        )
        fc.raise_for_status()
        cur = fc.json().get("current") or {}
        if cur.get("temperature_2m") is None:
            _LAST_WEATHER_ERROR[ck] = "Odpowiedź API nie zawiera temperatury."
            return None
        weather = CurrentWeather(
            location_name=loc_name,
            temp_c=float(cur["temperature_2m"]),
            humidity_pct=float(cur["relative_humidity_2m"]) if cur.get("relative_humidity_2m") is not None else None,
            precipitation_mm=float(cur.get("precipitation") or 0.0),
            wind_kmh=float(cur.get("wind_speed_10m") or 0.0),
            condition=_describe_wmo_code(int(cur["weather_code"]) if cur.get("weather_code") is not None else None),
            country_code=country_code,
            admin1=admin1,
        )
        _LAST_WEATHER_ERROR.pop(ck, None)
        _CACHE[ck] = (now, weather)
        return weather
    except requests.Timeout:
        _LAST_WEATHER_ERROR[ck] = "Przekroczono czas oczekiwania na Open-Meteo."
        return None
    except requests.HTTPError as exc:
        code = exc.response.status_code if exc.response is not None else None
        _LAST_WEATHER_ERROR[ck] = "Limit zapytań Open-Meteo (HTTP 429)." if code == 429 else f"Błąd HTTP {code or ''} Open-Meteo."
        return None
    except (requests.RequestException, ValueError, KeyError, TypeError):
        _LAST_WEATHER_ERROR[ck] = "Nie udało się połączyć z Open-Meteo."
        return None
