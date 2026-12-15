import re
import asyncio
from typing import Optional, Tuple, Dict, Any
import aiohttp
from config.logger import setup_logging

TAG = __name__
logger = setup_logging()

_WMO_CODES_RU = {
    0: "ясно",
    1: "преимущественно ясно",
    2: "переменная облачность",
    3: "пасмурно",
    45: "туман",
    48: "изморозь",
    51: "слабая морось",
    53: "морось",
    55: "сильная морось",
    61: "небольшой дождь",
    63: "дождь",
    65: "сильный дождь",
    66: "ледяной дождь",
    67: "сильный ледяной дождь",
    71: "небольшой снег",
    73: "снег",
    75: "сильный снег",
    77: "снежная крупа",
    80: "кратковременный дождь",
    81: "ливень",
    82: "сильный ливень",
    85: "снегопад",
    86: "сильный снегопад",
    95: "гроза",
    96: "гроза с градом",
    99: "сильная гроза с градом",
}

_CITY_ALIASES = {
    "москве": "Москва",
    "москву": "Москва",
    "москвы": "Москва",
    "питере": "Санкт-Петербург",
    "питер": "Санкт-Петербург",
    "санкт петербурге": "Санкт-Петербург",
    "санкт-петербурге": "Санкт-Петербург",
    "спб": "Санкт-Петербург",
    "краснодаре": "Краснодар",
    "краснодара": "Краснодар",
    "сочи": "Сочи",
    "анапе": "Анапа",
    "геленджике": "Геленджик",
    "новороссийске": "Новороссийск",
    "ростове": "Ростов-на-Дону",
    "ростове на дону": "Ростов-на-Дону",
    "ростове-на-дону": "Ростов-на-Дону",
    "екатеринбурге": "Екатеринбург",
    "новосибирске": "Новосибирск",
    "казани": "Казань",
    "нижнем новгороде": "Нижний Новгород",
    "самаре": "Самара",
    "воронеже": "Воронеж",
    "волгограде": "Волгоград",
    "уфе": "Уфа",
    "красноярске": "Красноярск",
    "перми": "Пермь",
    "челябинске": "Челябинск",
    "омске": "Омск",
    "тюмени": "Тюмень",
    "калининграде": "Калининград",
    "владивостоке": "Владивосток",
    "хабаровске": "Хабаровск",
    "иркутске": "Иркутск",
    "крыму": "Симферополь",
    "симферополе": "Симферополь",
    "севастополе": "Севастополь",
}


class WeatherSkill:
    def __init__(self, default_city: str = "Краснодар"):
        self.default_city = default_city
        self._geo_cache: Dict[str, Tuple[str, float, float]] = {}

    def _normalize_city(self, raw_city: str) -> str:
        c = re.sub(r"\s+", " ", raw_city.lower().strip(" ?!.,\"'«»"))
        c = re.sub(r"^(?:в|во|по|для|городе|город|г\.?)\s+", "", c).strip()
        if not c:
            return self.default_city

        if c in _CITY_ALIASES:
            return _CITY_ALIASES[c]

        # Базовая нормализация предложного/родительного падежа русских топонимов
        if len(c) >= 5:
            if c.endswith(("ске", "цке", "рге", "де", "ле", "не", "ре", "те", "ве", "ге", "ке", "ме", "пе", "се", "фе", "хе", "че", "ше", "ще")):
                # Например: краснодаре -> краснодар, омске -> омск, сочи не трогаем
                if not c.endswith(("ие", "ое", "ее")):
                    c = c[:-1]
            elif c.endswith(("ии",)):
                c = c[:-1] + "я"
            elif c.endswith(("ове", "еве", "ине", "ыне")):
                c = c[:-1]

        return c[:1].upper() + c[1:] if c else self.default_city

    def _parse_weather_intent(self, text: str) -> Optional[Tuple[str, int, str]]:
        t = re.sub(r"\s+", " ", (text or "").lower().strip(" ?!.,"))
        if not re.search(r"\b(?:погод\w*|температур\w*|прогноз\w*|дождь|снег|градус\w*)\b", t):
            return None

        day_offset = 0
        day_label = "сейчас"
        if "послезавтра" in t:
            day_offset = 2
            day_label = "послезавтра"
        elif "завтра" in t:
            day_offset = 1
            day_label = "завтра"
        elif "сегодня" in t:
            day_offset = 0
            day_label = "сегодня"

        # Убираем служебные слова и маркеры времени, чтобы выделить город
        cleaned = re.sub(
            r"\b(?:какая|какой|какое|скажи|подскажи|расскажи|покажи|будет|ли|на|сегодня|завтра|послезавтра|сейчас|утром|днём|днем|вечером|ночью|погода|погоду|погоде|прогноз|температура|температуру)\b",
            " ",
            t,
        )
        cleaned = re.sub(r"\s+", " ", cleaned).strip(" ?!.,")
        cleaned = re.sub(r"^(?:в|во|по|для|городе|город|г\.?)\s+", "", cleaned).strip()

        city = self._normalize_city(cleaned) if cleaned else self.default_city
        return city, day_offset, day_label

    async def _geocode(
        self, session: aiohttp.ClientSession, city: str
    ) -> Optional[Tuple[str, float, float]]:
        key = city.lower().strip()
        if key in self._geo_cache:
            return self._geo_cache[key]

        url = "https://geocoding-api.open-meteo.com/v1/search"
        params = {"name": city, "count": 3, "language": "ru", "format": "json"}
        for attempt in range(2):
            try:
                async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=8)) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        results = data.get("results") or []
                        if results:
                            top = results[0]
                            resolved_name = top.get("name") or city
                            lat = float(top["latitude"])
                            lon = float(top["longitude"])
                            self._geo_cache[key] = (resolved_name, lat, lon)
                            return resolved_name, lat, lon
                        return None
            except Exception as exc:
                logger.bind(tag=TAG).warning(
                    f"Weather geocode attempt {attempt + 1} failed for '{city}': {repr(exc)}"
                )
                await asyncio.sleep(0.4)
        return None

    async def _fetch_forecast(
        self, session: aiohttp.ClientSession, lat: float, lon: float
    ) -> Optional[Dict[str, Any]]:
        url = "https://api.open-meteo.com/v1/forecast"
        params = {
            "latitude": lat,
            "longitude": lon,
            "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,wind_speed_10m_max",
            "timezone": "auto",
            "forecast_days": 3,
        }
        for attempt in range(2):
            try:
                async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=8)) as resp:
                    if resp.status == 200:
                        return await resp.json()
            except Exception as exc:
                logger.bind(tag=TAG).warning(
                    f"Weather forecast attempt {attempt + 1} failed: {repr(exc)}"
                )
                await asyncio.sleep(0.4)
        return None

    def _format_reply(
        self, city_name: str, data: Dict[str, Any], day_offset: int, day_label: str
    ) -> str:
        if day_offset == 0 and day_label == "сейчас" and "current" in data:
            cur = data["current"]
            temp = round(float(cur.get("temperature_2m", 0)))
            feels = round(float(cur.get("apparent_temperature", temp)))
            code = int(cur.get("weather_code", 0))
            wind = round(float(cur.get("wind_speed_10m", 0)) / 3.6, 1)
            desc = _WMO_CODES_RU.get(code, "без существенных осадков")
            sign = "+" if temp > 0 else ""
            feels_sign = "+" if feels > 0 else ""
            return (
                f"В городе {city_name} сейчас {desc}, температура {sign}{temp}°, "
                f"ощущается как {feels_sign}{feels}°, ветер {wind} метров в секунду."
            )

        daily = data.get("daily") or {}
        codes = daily.get("weather_code") or []
        t_max_list = daily.get("temperature_2m_max") or []
        t_min_list = daily.get("temperature_2m_min") or []
        pop_list = daily.get("precipitation_probability_max") or []
        wind_list = daily.get("wind_speed_10m_max") or []

        idx = min(day_offset, max(0, len(t_max_list) - 1))
        if not t_max_list:
            return f"Не удалось получить прогноз для города {city_name}."

        t_max = round(float(t_max_list[idx]))
        t_min = round(float(t_min_list[idx])) if idx < len(t_min_list) else t_max
        code = int(codes[idx]) if idx < len(codes) else 0
        pop = int(pop_list[idx]) if idx < len(pop_list) and pop_list[idx] is not None else 0
        wind = round(float(wind_list[idx]) / 3.6, 1) if idx < len(wind_list) else 0.0
        desc = _WMO_CODES_RU.get(code, "переменная облачность")

        s_min = "+" if t_min > 0 else ""
        s_max = "+" if t_max > 0 else ""
        prefix = "Сегодня" if day_offset == 0 else ("Завтра" if day_offset == 1 else "Послезавтра")
        pop_part = f", вероятность осадков {pop} процентов" if pop >= 20 else ""
        return (
            f"{prefix} в городе {city_name}: {desc}, ночью {s_min}{t_min}°, "
            f"днём {s_max}{t_max}°, ветер до {wind} метров в секунду{pop_part}."
        )

    async def handle(self, text: str, conn=None) -> Optional[str]:
        parsed = self._parse_weather_intent(text)
        if not parsed:
            return None

        city, day_offset, day_label = parsed
        async with aiohttp.ClientSession() as session:
            geo = await self._geocode(session, city)
            if not geo and city != self.default_city:
                # Повторная попытка без последней буквы, если падеж не распознался
                trimmed = city[:-1] if len(city) > 4 else city
                if trimmed != city:
                    geo = await self._geocode(session, trimmed)
            if not geo:
                return f"Не нашёл город {city}."

            resolved_name, lat, lon = geo
            forecast = await self._fetch_forecast(session, lat, lon)
            if not forecast:
                return f"Не удалось получить прогноз погоды для города {resolved_name}."

            return self._format_reply(resolved_name, forecast, day_offset, day_label)
