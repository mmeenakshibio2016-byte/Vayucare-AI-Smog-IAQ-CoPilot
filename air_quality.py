from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

import pandas as pd


def aqi_category(aqi: float) -> tuple[str, str]:
    if aqi <= 50:
        return "Good", "#22c55e"
    if aqi <= 100:
        return "Moderate", "#eab308"
    if aqi <= 150:
        return "Unhealthy for sensitive groups", "#f97316"
    if aqi <= 200:
        return "Unhealthy", "#ef4444"
    if aqi <= 300:
        return "Very unhealthy", "#a855f7"
    return "Hazardous", "#7f1d1d"


def _is_series(values: Any) -> bool:
    return isinstance(values, Sequence) and not isinstance(values, (str, bytes))


def build_forecast(
    weather: Mapping[str, Any],
    air: Mapping[str, Any],
) -> pd.DataFrame:
    weather_hourly = weather.get("hourly", {})
    air_hourly = air.get("hourly", {})
    if not isinstance(weather_hourly, Mapping) or not isinstance(air_hourly, Mapping):
        raise ValueError("Forecast data is unavailable")

    weather_times = weather_hourly.get("time", [])
    air_times = air_hourly.get("time", [])
    if (
        not _is_series(weather_times)
        or not _is_series(air_times)
        or not weather_times
        or not air_times
    ):
        raise ValueError("Forecast data is unavailable")

    weather_values = [
        weather_hourly.get("temperature_2m"),
        weather_hourly.get("relative_humidity_2m"),
        weather_hourly.get("wind_speed_10m"),
    ]
    air_values = [
        air_hourly.get("pm2_5"),
        air_hourly.get("pm10"),
        air_hourly.get("us_aqi"),
    ]
    if any(not _is_series(values) or len(values) != len(weather_times) for values in weather_values):
        raise ValueError("Weather forecast data is incomplete")
    if any(not _is_series(values) or len(values) != len(air_times) for values in air_values):
        raise ValueError("Air-quality forecast data is incomplete")

    weather_timestamps = pd.to_datetime(weather_times)
    air_timestamps = pd.to_datetime(air_times)
    if not weather_timestamps.is_unique or not air_timestamps.is_unique:
        raise ValueError("Forecast data contains duplicate timestamps")

    frame = pd.DataFrame({
        "time": weather_timestamps,
        "temperature": weather_values[0],
        "humidity": weather_values[1],
        "wind": weather_values[2],
    })
    air_frame = pd.DataFrame({
        "time": air_timestamps,
        "pm25": air_values[0],
        "pm10": air_values[1],
        "aqi": air_values[2],
    })
    forecast = frame.merge(air_frame, on="time", how="inner", validate="one_to_one")
    numeric_columns = ["temperature", "humidity", "wind", "pm25", "pm10", "aqi"]
    forecast[numeric_columns] = forecast[numeric_columns].apply(pd.to_numeric, errors="coerce")
    forecast = forecast.dropna(subset=numeric_columns)
    if forecast.empty:
        raise ValueError("No complete weather and air-quality forecast hours are available")
    return forecast


def summarize_plan(forecast: pd.DataFrame) -> dict[str, str | int]:
    if forecast.empty:
        raise ValueError("Cannot summarize an empty forecast")

    peak = forecast.loc[forecast["aqi"].idxmax()]
    safe = forecast.loc[forecast["aqi"].idxmin()]
    low_wind = forecast.loc[forecast["wind"].idxmin()]

    peak_time = pd.Timestamp(peak["time"]).strftime("%a %I:%M %p")
    safe_time = pd.Timestamp(safe["time"]).strftime("%a %I:%M %p")
    low_wind_time = pd.Timestamp(low_wind["time"]).strftime("%a %I:%M %p")
    return {
        "peak_time": peak_time,
        "peak_aqi": round(float(peak["aqi"])),
        "safe_time": safe_time,
        "safe_aqi": round(float(safe["aqi"])),
        "low_wind_time": low_wind_time,
    }


def household_priority(household: str) -> str:
    priorities = {
        "Family with children": (
            "When feasible, align school commutes and outdoor play with lower-AQI windows, "
            "and follow school or local public-health guidance."
        ),
        "Elderly residents": (
            "Plan strenuous outdoor activities for lower-AQI windows when possible, "
            "and follow any clinician-provided guidance."
        ),
        "Asthma or respiratory illness": (
            "Reduce outdoor exertion during higher-pollution periods and follow the "
            "clinician-provided respiratory action plan."
        ),
        "General household": (
            "Use the forecast to time outdoor activities and ventilation for lower-pollution windows."
        ),
    }
    return priorities.get(household, priorities["General household"])


def fallback_weather() -> dict[str, Any]:
    now = datetime.now()
    hourly: dict[str, list[Any]] = {
        "time": [],
        "temperature_2m": [],
        "relative_humidity_2m": [],
        "wind_speed_10m": [],
    }
    for index in range(72):
        hour = pd.Timestamp(now).floor("h") + pd.Timedelta(hours=index)
        hourly["time"].append(hour.isoformat())
        hourly["temperature_2m"].append(round(22 + 5 * math.sin(index / 5), 1))
        hourly["relative_humidity_2m"].append(round(64 + 12 * math.sin(index / 8), 1))
        hourly["wind_speed_10m"].append(round(8 + 4 * math.cos(index / 6), 1))
    return {
        "current": {
            "temperature_2m": hourly["temperature_2m"][0],
            "relative_humidity_2m": hourly["relative_humidity_2m"][0],
            "wind_speed_10m": hourly["wind_speed_10m"][0],
        },
        "hourly": hourly,
    }


def fallback_air_quality() -> dict[str, dict[str, list[Any]]]:
    now = pd.Timestamp.now().floor("h")
    hourly: dict[str, list[Any]] = {
        "time": [],
        "pm2_5": [],
        "pm10": [],
        "us_aqi": [],
    }
    for index in range(72):
        hour = now + pd.Timedelta(hours=index)
        hourly["time"].append(hour.isoformat())
        pm25 = round(55 + 35 * math.sin(index / 9) + (10 if 4 <= hour.hour <= 10 else 0), 1)
        hourly["pm2_5"].append(max(5, pm25))
        hourly["pm10"].append(round(max(12, pm25 * 1.45), 1))
        hourly["us_aqi"].append(round(max(25, pm25 * 1.8), 0))
    return {"hourly": hourly}
