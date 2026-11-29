import unittest

import pandas as pd

from air_quality import (
    aqi_category,
    build_forecast,
    fallback_air_quality,
    fallback_weather,
    household_priority,
    summarize_plan,
)


class AirQualityTests(unittest.TestCase):
    def setUp(self):
        self.times = pd.date_range("2026-01-01", periods=3, freq="h").strftime(
            "%Y-%m-%dT%H:%M"
        ).tolist()
        self.weather = {
            "hourly": {
                "time": self.times,
                "temperature_2m": [10, 11, 12],
                "relative_humidity_2m": [60, 61, 62],
                "wind_speed_10m": [3, 5, 1],
            }
        }
        self.air = {
            "hourly": {
                "time": self.times,
                "pm2_5": [15, 25, 5],
                "pm10": [20, 35, 10],
                "us_aqi": [70, 150, 30],
            }
        }

    def test_aqi_boundaries_have_expected_labels(self):
        self.assertEqual(aqi_category(50)[0], "Good")
        self.assertEqual(aqi_category(51)[0], "Moderate")
        self.assertEqual(aqi_category(101)[0], "Unhealthy for sensitive groups")
        self.assertEqual(aqi_category(151)[0], "Unhealthy")
        self.assertEqual(aqi_category(201)[0], "Very unhealthy")
        self.assertEqual(aqi_category(301)[0], "Hazardous")

    def test_forecast_joins_by_time_and_drops_invalid_measurements(self):
        self.air["hourly"]["pm2_5"][1] = "invalid"

        forecast = build_forecast(self.weather, self.air)

        self.assertEqual(forecast["time"].tolist(), [pd.Timestamp(self.times[0]), pd.Timestamp(self.times[2])])
        self.assertEqual(forecast["aqi"].tolist(), [70, 30])

    def test_forecast_rejects_mismatched_series_lengths(self):
        self.air["hourly"]["us_aqi"].pop()

        with self.assertRaisesRegex(ValueError, "Air-quality forecast data is incomplete"):
            build_forecast(self.weather, self.air)

    def test_forecast_rejects_duplicate_timestamps(self):
        self.weather["hourly"]["time"][1] = self.times[0]

        with self.assertRaisesRegex(ValueError, "duplicate timestamps"):
            build_forecast(self.weather, self.air)

    def test_plan_summary_selects_peak_best_and_lowest_wind_hours(self):
        summary = summarize_plan(build_forecast(self.weather, self.air))

        self.assertEqual(summary["peak_aqi"], 150)
        self.assertEqual(summary["safe_aqi"], 30)
        self.assertEqual(summary["peak_time"], "Thu 01:00 AM")
        self.assertEqual(summary["safe_time"], "Thu 02:00 AM")
        self.assertEqual(summary["low_wind_time"], "Thu 02:00 AM")

    def test_fallbacks_have_matching_72_hour_series(self):
        weather = fallback_weather()["hourly"]
        air = fallback_air_quality()["hourly"]

        self.assertTrue(all(len(values) == 72 for values in weather.values()))
        self.assertTrue(all(len(values) == 72 for values in air.values()))

    def test_unknown_household_uses_general_guidance(self):
        self.assertEqual(
            household_priority("Other"),
            household_priority("General household"),
        )


if __name__ == "__main__":
    unittest.main()
