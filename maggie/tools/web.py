"""Live information: weather, news and web answers. All free, no API keys."""
import xml.etree.ElementTree as ET
from urllib.parse import quote_plus

import httpx

from ..registry import S, tool

_UA = {"User-Agent": "Mozilla/5.0 (Maggie assistant)"}

_WMO = {
    0: "clear sky", 1: "mostly clear", 2: "partly cloudy", 3: "overcast", 45: "foggy", 48: "foggy",
    51: "light drizzle", 53: "drizzle", 55: "heavy drizzle", 61: "light rain", 63: "rain", 65: "heavy rain",
    71: "light snow", 73: "snow", 75: "heavy snow", 80: "light showers", 81: "showers", 82: "heavy showers",
    95: "thunderstorm", 96: "thunderstorm with hail", 99: "thunderstorm with hail",
}


def _get(url, **params):
    r = httpx.get(url, params=params or None, headers=_UA, timeout=15, follow_redirects=True)
    r.raise_for_status()
    return r


@tool("Get current weather and a 3 day forecast for a city.", {"city": S("City name, e.g. Mumbai")}, ["city"])
def get_weather(city: str):
    geo = _get("https://geocoding-api.open-meteo.com/v1/search", name=city, count=1).json().get("results")
    if not geo:
        return f"I couldn't find a place called {city}."
    g = geo[0]
    w = _get(
        "https://api.open-meteo.com/v1/forecast",
        latitude=g["latitude"], longitude=g["longitude"], timezone="auto", forecast_days=3,
        current="temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m",
        daily="temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code",
    ).json()
    cur, day = w["current"], w["daily"]
    return {
        "place": f"{g['name']}, {g.get('country', '')}",
        "now": {
            "temperature_c": cur["temperature_2m"], "feels_like_c": cur["apparent_temperature"],
            "humidity_percent": cur["relative_humidity_2m"], "wind_kmh": cur["wind_speed_10m"],
            "conditions": _WMO.get(cur["weather_code"], "unknown"),
        },
        "forecast": [
            {"date": day["time"][i], "high_c": day["temperature_2m_max"][i], "low_c": day["temperature_2m_min"][i],
             "rain_chance_percent": day["precipitation_probability_max"][i],
             "conditions": _WMO.get(day["weather_code"][i], "unknown")}
            for i in range(len(day["time"]))
        ],
    }


@tool("Get the latest news headlines, optionally about a topic.",
      {"topic": S("Optional topic, e.g. cricket. Empty for top headlines."),
       "language": {"type": "string", "enum": ["en", "hi"], "description": "Headline language"}})
def get_news(topic: str = "", language: str = "en"):
    hl, ceid = ("hi", "IN:hi") if language == "hi" else ("en-IN", "IN:en")
    base = "https://news.google.com/rss"
    url = f"{base}/search?q={quote_plus(topic)}&hl={hl}&gl=IN&ceid={ceid}" if topic else f"{base}?hl={hl}&gl=IN&ceid={ceid}"
    root = ET.fromstring(_get(url).content)
    items = []
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        source = (it.findtext("source") or "").strip()
        if title:
            items.append({"headline": title, "source": source})
        if len(items) >= 5:
            break
    return items or "No news found."


@tool("Search the web and get short result snippets, for facts, prices, scores or anything current.",
      {"query": S("What to look up")}, ["query"])
def web_answer(query: str):
    from ddgs import DDGS

    results = DDGS().text(query, max_results=5)
    out = [{"title": r.get("title", ""), "snippet": r.get("body", ""), "url": r.get("href", "")} for r in results]
    return out or "No results."
