from __future__ import annotations

from configparser import ConfigParser
from pathlib import Path
from typing import Literal, Tuple

import requests

CampusType = Literal["Haidian", "Shahe"]
WhenType = Literal["now", "after_a_hour", "tommorrow", "tomorrow"]

_LOCATION_MAP = {
    "Haidian": "101010200",
    "Shahe": "101010700",
}

_TIME_TO_ENDPOINT = {
    "now": "weather/now",
    "after_a_hour": "weather/24h",
    "tommorrow": "weather/3d",
    "tomorrow": "weather/3d",
}


def _load_api_config() -> tuple[str, str]:
    config_path = Path(__file__).with_name("api.config")
    parser = ConfigParser()
    parser.read(config_path, encoding="utf-8")

    if "qweather" not in parser:
        raise RuntimeError(f"Missing [qweather] section in {config_path}")

    api_key = parser.get("qweather", "api_key", fallback="").strip()
    api_host = parser.get("qweather", "api_host", fallback="").strip()

    if not api_key or not api_host:
        raise RuntimeError(f"api_key/api_host is missing in {config_path}")

    normalized_host = api_host.replace("https://", "").replace("http://", "").rstrip("/")
    return api_key, normalized_host


def _request(endpoint: str, location_id: str) -> dict:
    api_key, api_host = _load_api_config()
    url = f"https://{api_host}/v7/{endpoint}"
    headers = {
        "Accept": "application/json",
        "X-QW-Api-Key": api_key,
    }
    response = requests.get(
        url,
        headers=headers,
        params={"location": location_id, "lang": "zh"},
        timeout=10,
    )
    response.raise_for_status()
    data = response.json()
    if data.get("code") != "200":
        raise RuntimeError(f"QWeather error: {data}")
    return data


def get_weather(campus: CampusType, when: WhenType) -> Tuple[str, str, str]:
    """
    Input:
        campus: Haidian / Shahe
        when: now / after_a_hour / tommorrow
    Output:
        (weather, temperature, humidity)
    """
    if campus not in _LOCATION_MAP:
        raise ValueError("campus must be one of: Haidian, Shahe")
    if when not in _TIME_TO_ENDPOINT:
        raise ValueError("when must be one of: now, after_a_hour, tommorrow")

    location_id = _LOCATION_MAP[campus]
    endpoint = _TIME_TO_ENDPOINT[when]
    data = _request(endpoint, location_id)

    if when == "now":
        now = data.get("now", {})
        return (
            now.get("text", "未知"),
            f"{now.get('temp', '未知')}℃",
            f"{now.get('humidity', '未知')}%",
        )

    if when == "after_a_hour":
        hourly_list = data.get("hourly", [])
        if not hourly_list:
            raise RuntimeError("No hourly forecast data")
        hour = hourly_list[0]
        return (
            hour.get("text", "未知"),
            f"{hour.get('temp', '未知')}摄氏度",
            f"{hour.get('humidity', '未知')}%",
        )

    daily_list = data.get("daily", [])
    if len(daily_list) < 2:
        raise RuntimeError("No tomorrow forecast data")
    tomorrow = daily_list[1]
    return (
        f"{tomorrow.get('textDay', '未知')}转{tomorrow.get('textNight', '未知')}",
        f"{tomorrow.get('tempMin', '未知')}~{tomorrow.get('tempMax', '未知')}摄氏度",
        f"{tomorrow.get('humidity', '未知')}%",
    )


__all__ = ["get_weather"]
