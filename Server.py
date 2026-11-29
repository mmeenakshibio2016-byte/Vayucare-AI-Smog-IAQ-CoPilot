import hashlib
import json
import os
from urllib.parse import quote

import pandas as pd
import plotly.express as px
import requests
import streamlit as st
from streamlit.errors import StreamlitSecretNotFoundError

from air_quality import (
    aqi_category,
    build_forecast,
    fallback_air_quality,
    fallback_weather,
    household_priority,
    summarize_plan,
)


st.set_page_config(
    page_title="VayuCare AI",
    page_icon="🌫️",
    layout="wide",
)

CITY_PROFILES = {
    "New Delhi": (28.6139, 77.2090),
    "Kolkata": (22.5726, 88.3639),
    "Los Angeles": (34.0522, -118.2437),
}

STATIONS = {
    "New Delhi": [
        ("Anand Vihar", 28.6469, 77.3160),
        ("ITO", 28.6286, 77.2410),
        ("RK Puram", 28.5665, 77.1767),
    ],
    "Kolkata": [
        ("Ballygunge", 22.5275, 88.3651),
        ("Victoria Memorial", 22.5448, 88.3426),
        ("Salt Lake", 22.5867, 88.4173),
    ],
    "Los Angeles": [
        ("Downtown LA", 34.0407, -118.2468),
        ("Burbank", 34.1808, -118.3089),
        ("Long Beach", 33.7701, -118.1937),
    ],
}


@st.cache_data(ttl=900)
def geocode_city(city):
    response = requests.get(
        "https://geocoding-api.open-meteo.com/v1/search",
        params={"name": city, "count": 1, "language": "en", "format": "json"},
        timeout=10,
    )
    response.raise_for_status()
    results = response.json().get("results") or []
    if not results:
        return None
    return {
        "name": results[0]["name"],
        "latitude": results[0]["latitude"],
        "longitude": results[0]["longitude"],
        "country": results[0].get("country", ""),
    }


def get_city_coordinates(city):
    city = city.strip()
    try:
        location = geocode_city(city)
    except requests.RequestException:
        location = None

    if location:
        latitude = location["latitude"]
        longitude = location["longitude"]
        name = f"{location['name']}, {location['country']}".strip(", ")
        return name, latitude, longitude

    profile_city = next((name for name in CITY_PROFILES if name.casefold() == city.casefold()), None)
    if profile_city:
        latitude, longitude = CITY_PROFILES[profile_city]
        return profile_city, latitude, longitude

    raise ValueError(f"Could not find coordinates for {city!r}. Check the city name and try again.")


@st.cache_data(ttl=900)
def fetch_weather(latitude, longitude):
    response = requests.get(
        "https://api.open-meteo.com/v1/forecast",
        params={
            "latitude": latitude,
            "longitude": longitude,
            "hourly": "temperature_2m,relative_humidity_2m,wind_speed_10m",
            "current": "temperature_2m,relative_humidity_2m,wind_speed_10m",
            "timezone": "auto",
            "forecast_days": 3,
        },
        timeout=12,
    )
    response.raise_for_status()
    return response.json()


@st.cache_data(ttl=900)
def fetch_air_quality(latitude, longitude):
    response = requests.get(
        "https://air-quality-api.open-meteo.com/v1/air-quality",
        params={
            "latitude": latitude,
            "longitude": longitude,
            "hourly": "pm2_5,pm10,us_aqi",
            "timezone": "auto",
            "forecast_days": 3,
        },
        timeout=12,
    )
    response.raise_for_status()
    return response.json()


def load_location(city):
    name, latitude, longitude = get_city_coordinates(city)
    weather_is_estimated = False
    air_is_estimated = False

    try:
        weather = fetch_weather(latitude, longitude)
    except requests.RequestException:
        weather = fallback_weather()
        weather_is_estimated = True

    try:
        air = fetch_air_quality(latitude, longitude)
    except requests.RequestException:
        air = fallback_air_quality()
        air_is_estimated = True

    return name, latitude, longitude, weather, air, weather_is_estimated, air_is_estimated


def generate_llm_plan(location_name, household, activities, forecast, summary):
    api_key = os.getenv("GOOGLE_API_KEY")
    if not api_key:
        try:
            api_key = st.secrets["GOOGLE_API_KEY"]
        except (KeyError, StreamlitSecretNotFoundError):
            api_key = None
    if not api_key:
        st.info(
            "GenAI is not configured. Add GOOGLE_API_KEY to enable it; "
            "showing the personalized preventive routine."
        )
        return None

    forecast_rows = forecast.head(24).copy()
    forecast_rows["time"] = forecast_rows["time"].astype(str)
    prompt = (
        f"Create a concise 72-hour indoor and outdoor air-quality action plan for "
        f"{location_name}. Household profile: {household}. Daily concerns: "
        f"{json.dumps(activities)}. Forecast summary: {json.dumps(summary)}. "
        f"Next 24 hourly weather and air-quality readings: "
        f"{forecast_rows.to_json(orient='records')}. "
        "Prioritize the selected concerns, recommend actions at the forecast times, and explain "
        "for each action its likely exposure or emissions benefit without inventing numerical "
        "health impacts. Include practical indoor filtration, ventilation, and low-emission swaps."
    )
    cache_key = hashlib.sha256(
        json.dumps(
            [
                hashlib.sha256(api_key.encode("utf-8")).hexdigest(),
                location_name,
                household,
                activities,
                summary,
                prompt,
            ],
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()
    cached_plan = st.session_state.get("_vayucare_plan_cache")
    if cached_plan and cached_plan["key"] == cache_key:
        return cached_plan["plan"]

    try:
        from google import genai
        from google.genai import errors, types

        client = genai.Client(api_key=api_key)
        response = client.models.generate_content(
            model="gemini-2.0-flash",
            contents=prompt,
            config=types.GenerateContentConfig(temperature=0.4),
        )
    except ImportError:
        st.error(
            "The GenAI dependency is unavailable. Install the packages in requirements.txt to enable it."
        )
        return None
    except errors.APIError as exc:
        st.warning(f"GenAI request failed ({type(exc).__name__}); showing the preventive routine.")
        return None

    if not response.text:
        st.warning("GenAI returned an empty plan; showing the preventive routine.")
        return None

    st.session_state["_vayucare_plan_cache"] = {"key": cache_key, "plan": response.text}
    return response.text


def render_map(latitude, longitude, location_name, forecast):
    current_aqi = round(float(forecast.iloc[0]["aqi"]))
    current_category, _ = aqi_category(current_aqi)
    markers = [{
        "Location": location_name,
        "Latitude": latitude,
        "Longitude": longitude,
        "US AQI": current_aqi,
        "Status": current_category,
        "Marker type": "Forecast location",
    }]
    city_name = location_name.split(",")[0]
    for name, lat, lon in STATIONS.get(city_name, []):
        markers.append({
            "Location": name,
            "Latitude": lat,
            "Longitude": lon,
            "US AQI": None,
            "Status": "Reference only",
            "Marker type": "Landmark, not a monitor",
        })

    marker_data = pd.DataFrame(markers)
    figure = px.scatter_map(
        marker_data,
        lat="Latitude",
        lon="Longitude",
        color="Status",
        hover_name="Location",
        hover_data={
            "Latitude": False,
            "Longitude": False,
            "US AQI": True,
            "Status": True,
            "Marker type": True,
        },
        color_discrete_map={
            "Good": "#15803d",
            "Moderate": "#a16207",
            "Unhealthy for sensitive groups": "#c2410c",
            "Unhealthy": "#b91c1c",
            "Very unhealthy": "#7e22ce",
            "Hazardous": "#7f1d1d",
            "Reference only": "#475569",
        },
        zoom=9,
        center={"lat": latitude, "lon": longitude},
        map_style="open-street-map",
        title=f"Air quality and map references near {location_name}",
    )
    figure.update_traces(marker={"size": 15})
    figure.update_layout(height=430, margin={"l": 0, "r": 0, "t": 48, "b": 0})
    st.plotly_chart(
        figure,
        width="stretch",
        key="air-quality-map",
        config={"displayModeBar": False},
        alt=(
            f"Interactive map centered on {location_name}. The forecast marker shows AQI "
            "and reference landmarks are identified as not monitor readings."
        ),
    )
    st.subheader("Map data in text")
    text_table = marker_data[["Location", "US AQI", "Status", "Marker type"]].copy()
    text_table["US AQI"] = text_table["US AQI"].map(
        lambda value: "Not measured" if pd.isna(value) else str(int(value))
    )
    st.dataframe(
        text_table,
        hide_index=True,
        width="stretch",
    )


st.title("VayuCare AI - Smog & IAQ Co-Pilot")
st.caption(
    "A family-focused air-quality co-pilot: forecast local pollution, then tailor daily routines, "
    "indoor air actions, and lower-emission choices to your household."
)

with st.sidebar:
    st.header("Plan your protection")
    city = st.text_input("City", value="New Delhi")
    household = st.selectbox(
        "Household profile",
        ["Family with children", "Elderly residents", "Asthma or respiratory illness", "General household"],
    )
    activities = st.multiselect(
        "Daily concerns",
        ["School commute", "Outdoor exercise", "Open-window ventilation", "Indoor cooking"],
        default=["School commute", "Outdoor exercise"],
    )
    detect_location = st.button("Use detected location")
    st.caption(
        "Privacy: city and forecast details go to Open-Meteo. If Gemini is enabled, your city, "
        "household profile, selected concerns, and forecast are sent to Google to create a plan. "
        "Using detected location sends your IP address to ipapi.co."
    )

if detect_location:
    try:
        response = requests.get("https://ipapi.co/json/", timeout=8)
        response.raise_for_status()
        city = response.json().get("city") or city
        st.toast(f"Location detected: {city}")
    except requests.RequestException:
        st.warning("Browser location was unavailable. Showing the selected city instead.")

try:
    (
        location_name,
        latitude,
        longitude,
        weather,
        air,
        weather_is_estimated,
        air_is_estimated,
    ) = load_location(city)
    forecast = build_forecast(weather, air)
except (requests.RequestException, ValueError, TypeError) as exc:
    st.error(f"Weather data could not be loaded: {exc}")
    st.stop()

if weather_is_estimated or air_is_estimated:
    estimated_sources = []
    if weather_is_estimated:
        estimated_sources.append("weather")
    if air_is_estimated:
        estimated_sources.append("air-quality")
    st.warning(
        f"Live {' and '.join(estimated_sources)} data is unavailable. "
        "Estimated offline values are shown; do not treat them as current local conditions."
    )

summary = summarize_plan(forecast)
current = forecast.iloc[0]
category, _ = aqi_category(float(current["aqi"]))

col1, col2, col3, col4 = st.columns(4)
col1.metric("US AQI", f"{round(float(current['aqi']))}", category)
col2.metric("PM2.5", f"{float(current['pm25']):.1f} ug/m3")
col3.metric("Temperature", f"{float(current['temperature']):.1f} C")
col4.metric("Wind", f"{float(current['wind']):.1f} km/h")

tab_map, tab_forecast, tab_plan, tab_iaq = st.tabs(
    ["Live city map", "72-hour forecast", "Daily plan", "IAQ toolkit"]
)

with tab_map:
    st.caption(
        "Select map markers for details. The table below is a text alternative; reference landmarks "
        "are not monitor readings. Use the forecast tab for hourly AQI values."
    )
    map_col, link_col = st.columns([4, 1])
    with map_col:
        render_map(latitude, longitude, location_name, forecast)
    with link_col:
        st.subheader(location_name)
        st.markdown(
            f"[Open in Google Maps](https://www.google.com/maps/search/?api=1&query={quote(location_name)})"
        )
        for name, lat, lon in STATIONS.get(location_name.split(",")[0], []):
            query = quote(f"{name}, {location_name}")
            st.markdown(f"[View {name}](https://www.google.com/maps/search/?api=1&query={query})")

with tab_forecast:
    st.caption(
        "The chart compares hourly US AQI and PM2.5. The table below provides the same forecast "
        "as text for users who cannot interpret the chart."
    )
    forecast_table = forecast.rename(columns={
        "temperature": "Temperature (C)",
        "humidity": "Humidity (%)",
        "wind": "Wind (km/h)",
        "pm25": "PM2.5 (ug/m3)",
        "pm10": "PM10 (ug/m3)",
        "aqi": "US AQI",
    })
    forecast_chart = px.line(
        forecast_table,
        x="time",
        y=["US AQI", "PM2.5 (ug/m3)"],
        labels={"time": "Local forecast time", "value": "Reading", "variable": "Measure"},
        color_discrete_sequence=["#b91c1c", "#9a3412"],
    )
    forecast_chart.update_layout(height=320, legend_title_text="Measure")
    st.plotly_chart(
        forecast_chart,
        width="stretch",
        key="hourly-aqi-forecast",
        config={"displayModeBar": False},
        alt=(
            "Line chart of hourly US AQI and PM2.5 values across the next 72 hours; "
            "the table below contains the same data."
        ),
    )
    st.dataframe(
        forecast_table,
        hide_index=True,
        width="stretch",
        column_config={"time": st.column_config.DatetimeColumn("Time", format="MMM DD, hh:mm a")},
    )

with tab_plan:
    c1, c2, c3 = st.columns(3)
    c1.warning(f"Expected peak: {summary['peak_time']} (AQI {summary['peak_aqi']})")
    c2.success(f"Best window: {summary['safe_time']} (AQI {summary['safe_aqi']})")
    c3.info(f"Lowest dispersion: {summary['low_wind_time']}")

    st.info(f"**Household focus — {household}:** {household_priority(household)}")
    ai_plan = generate_llm_plan(location_name, household, activities, forecast, summary)
    if ai_plan:
        st.subheader("Personalized AI plan")
        st.markdown(ai_plan)
    else:
        st.subheader("Personalized preventive daily routine")
        st.markdown(
            f"**{summary['safe_time']} — Ventilation:** This is the lowest-AQI forecast window. "
            "If outdoor conditions remain favorable, brief ventilation can refresh indoor air "
            "before closing windows during higher-pollution periods."
        )
        st.markdown(
            f"**{summary['peak_time']} — Protection:** This is the forecast pollution peak. "
            "Keep windows closed and run a correctly sized, well-maintained particle filter "
            "to reduce outdoor particle entry and indoor particle levels."
        )
        if "School commute" in activities:
            st.markdown("**School commute:** When schedules allow, travel outside the peak window, "
                        "choose a route away from congested roads, and carpool or use transit to reduce "
                        "time near tailpipe emissions and per-trip vehicle emissions.")
        if "Outdoor exercise" in activities:
            st.markdown("**Exercise:** Move strenuous outdoor activity to the lowest-AQI forecast window "
                        "or exercise indoors during the peak to reduce inhaled pollution while active.")
        if "Open-window ventilation" in activities:
            st.markdown("**Ventilation:** Use the lower-AQI window for a short air exchange; keeping "
                        "windows shut at the forecast peak limits the period when outdoor particles can enter.")
        if "Indoor cooking" in activities:
            st.markdown("**Cooking:** Prefer induction/electric cooking when available and use an externally "
                        "vented hood; this avoids combustion particles from gas cooking and removes cooking emissions.")
        if household != "General household":
            st.info(f"Because your household profile is **{household.lower()}**, prioritize reducing "
                    "time outdoors during the peak and follow any clinician-provided health plan.")
        st.markdown("**Low-emission and low-cost swaps:** Carpool or take transit for suitable trips, "
                    "wet-mop instead of dry-sweep, and avoid incense, smoking, and candles. These choices "
                    "reduce traffic emissions or prevent additional particles from being generated indoors.")

with tab_iaq:
    st.subheader("Low-cost IAQ actions")
    i1, i2 = st.columns(2)
    i1.markdown(
        """
### Corsi-Rosenthal box
Use four boxed fan filters in an enclosed cube, orient the fan outward, and keep it away from curtains.

**Impact:** particle filtration captures airborne particles while sealing drafts reduces the amount
of outdoor pollution entering the room. Actual results vary with room size, filter fit, and airflow.
"""
    )
    i2.markdown(
        """
### Ventilation checklist
- Check the outdoor forecast before opening windows.
- Use wet mopping and a damp cloth for dust.
- Replace HVAC or purifier filters on schedule.
- Avoid incense, smoking, candles, and frying without extraction.
- Keep a door-seal kit and window weather stripping ready.
"""
    )
