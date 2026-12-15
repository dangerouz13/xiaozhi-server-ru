import html
import re
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Dict, List, Optional, Tuple
import aiohttp


_SOURCES: Dict[str, Tuple[str, str]] = {
    "риа": ("РИА Новости", "https://ria.ru/export/rss2/archive/index.xml"),
    "тасс": ("ТАСС", "https://tass.ru/rss/v2.xml"),
    "рбк": ("РБК", "https://rssexport.rbc.ru/rbcnews/news/30/full.rss"),
    "лента": ("Лента.ру", "https://lenta.ru/rss/news"),
    "интерфакс": ("Интерфакс", "https://www.interfax.ru/rss.asp"),
}

_TOPICS: Dict[str, Tuple[str, str]] = {
    "технолог": ("технологий", "https://lenta.ru/rss/news/science"),
    "айти": ("технологий", "https://habr.com/ru/rss/news/?fl=ru"),
    "it": ("технологий", "https://habr.com/ru/rss/news/?fl=ru"),
    "наук": ("науки", "https://lenta.ru/rss/news/science"),
    "спорт": ("спорта", "https://lenta.ru/rss/news/sport"),
    "экономик": ("экономики", "https://lenta.ru/rss/news/economics"),
    "финанс": ("финансов", "https://lenta.ru/rss/news/economics"),
    "авто": ("автомобилей", "https://motor.ru/exports/rss"),
    "мир": ("в мире", "https://lenta.ru/rss/news/world"),
}

_CITY_ALIASES: Dict[str, str] = {
    "краснодара": "Краснодар",
    "краснодаре": "Краснодар",
    "краснодар": "Краснодар",
    "москвы": "Москва",
    "москве": "Москва",
    "москва": "Москва",
    "питера": "Санкт-Петербург",
    "питере": "Санкт-Петербург",
    "санкт-петербурга": "Санкт-Петербург",
    "санкт-петербурге": "Санкт-Петербург",
    "спб": "Санкт-Петербург",
    "сочи": "Сочи",
    "ростова": "Ростов-на-Дону",
    "ростове": "Ростов-на-Дону",
    "екатеринбурга": "Екатеринбург",
    "новосибирска": "Новосибирск",
    "казани": "Казань",
    "крыма": "Крым",
    "крыму": "Крым",
}

_ORDINAL_MAP: Dict[str, int] = {
    "перв": 0,
    "1": 0,
    "втор": 1,
    "2": 1,
    "трет": 2,
    "3": 2,
    "четверт": 3,
    "четвёрт": 3,
    "4": 3,
    "пят": 4,
    "5": 4,
}


class NewsSkill:
    def __init__(
        self,
        default_source_key: str = "риа",
        items_per_page: int = 3,
        default_region: str = "Краснодар",
    ):
        self.default_source_key = default_source_key if default_source_key in _SOURCES else "риа"
        self.items_per_page = max(1, min(7, items_per_page))
        self.default_region = default_region
        self._last_items: List[Tuple[str, str]] = []
        self._last_offset: int = 0
        self._last_label: str = ""

    @staticmethod
    def _clean_html(raw: str) -> str:
        text = html.unescape(raw or "")
        text = re.sub(r"<[^>]+>", " ", text)
        text = re.sub(r"\s+", " ", text).strip()
        return text

    @staticmethod
    def _google_news_rss(query: str) -> str:
        encoded = urllib.parse.quote(query)
        return f"https://news.google.com/rss/search?q={encoded}&hl=ru&gl=RU&ceid=RU:ru"

    def _normalize_city(self, raw: str) -> str:
        c = re.sub(r"\s+", " ", raw.lower().strip(" ?!.,\"'«»"))
        c = re.sub(r"^(?:в|во|по|для|города|городе|город|г\.?)\s+", "", c).strip()
        if not c:
            return ""
        if c in _CITY_ALIASES:
            return _CITY_ALIASES[c]
        if len(c) >= 5:
            if c.endswith(("а", "я", "е", "и", "у", "ю")) and not c.endswith(("ие", "ое", "ее", "чи")):
                c = c[:-1]
        return c[:1].upper() + c[1:]

    async def _fetch_feed(self, url: str, strip_source_suffix: bool = False) -> List[Tuple[str, str]]:
        headers = {"User-Agent": "Mozilla/5.0 (compatible; XiaozhiNews/1.0)"}
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=7), headers=headers
        ) as session:
            async with session.get(url) as resp:
                if resp.status != 200:
                    return []
                xml_text = await resp.text()

        root = ET.fromstring(xml_text)
        items: List[Tuple[str, str]] = []
        for item in root.findall(".//item")[:20]:
            title_el = item.find("title")
            desc_el = item.find("description")
            if title_el is None or not title_el.text:
                continue
            title = self._clean_html(title_el.text)
            if strip_source_suffix and " - " in title:
                title = title.rsplit(" - ", 1)[0].strip()
            desc = self._clean_html(desc_el.text if desc_el is not None and desc_el.text else "")
            if title:
                items.append((title, desc))
        return items

    def _format_slice(self, label: str, items: List[Tuple[str, str]], offset: int) -> str:
        chunk = items[offset : offset + self.items_per_page]
        if not chunk:
            return "Больше свежих новостей в этой ленте нет."
        self._last_offset = offset + len(chunk)
        numbered = [f"{idx + 1}. {title}" for idx, (title, _) in enumerate(chunk, start=offset)]
        return f"{label}: " + ". ".join(numbered) + "."

    async def _read_region(self, city: str) -> Optional[str]:
        url = self._google_news_rss(f"{city} новости")
        items = await self._fetch_feed(url, strip_source_suffix=True)
        if not items:
            return None
        self._last_items = items
        self._last_label = f"Новости: {city}"
        return self._format_slice(self._last_label, items, 0)

    async def handle(self, text: str, conn=None) -> Optional[str]:
        t = re.sub(r"\s+", " ", (text or "").lower().strip(" ?!.,"))

        # 1. Подробнее про конкретную новость из последнего выпуска
        if self._last_items and any(w in t for w in ("подробн", "детал", "расскажи про", "что за")):
            for key, idx in _ORDINAL_MAP.items():
                if re.search(rf"\b{key}\w*\b", t) and ("новост" in t or len(t.split()) <= 4):
                    if 0 <= idx < len(self._last_items):
                        title, desc = self._last_items[idx]
                        if desc and desc.lower() != title.lower():
                            short_desc = desc[:320].rsplit(" ", 1)[0] if len(desc) > 320 else desc
                            return f"{title}. {short_desc}."
                        return f"Подробного описания нет, заголовок такой: {title}."

        # 2. Следующая порция новостей из уже загруженной ленты
        if self._last_items and any(
            phrase in t
            for phrase in ("ещё новости", "еще новости", "дальше новости", "следующие новости", "читай дальше")
        ):
            return self._format_slice(self._last_label or "Продолжение новостей", self._last_items, self._last_offset)

        if not any(w in t for w in ("новост", "что нового", "сводк", "дайджест")):
            return None

        # 3. Настройка количества новостей за раз: "читай по 5 новостей"
        m_cnt = re.search(r"\bпо\s+(\d)\s+новост", t)
        if m_cnt:
            n = max(1, min(7, int(m_cnt.group(1))))
            self.items_per_page = n
            return f"Хорошо, буду читать по {n} новостей за выпуск."

        # 4. Смена источника по умолчанию: "поставь источник новостей РБК"
        if any(w in t for w in ("источник", "поставь", "выбери", "переключи", "установи")):
            for key, (title_ru, _) in _SOURCES.items():
                if re.search(rf"\b{key}\w*\b", t):
                    self.default_source_key = key
                    return f"Источник новостей по умолчанию переключён на {title_ru}."

        # 5. Выбор источника для разового запроса ("новости от ТАСС", "новости РБК")
        chosen_source_key = self.default_source_key
        explicit_source = False
        for key in _SOURCES:
            if re.search(rf"\b{key}\w*\b", t):
                chosen_source_key = key
                explicit_source = True
                break

        # 6. Тематическая рубрика ("новости спорта", "новости технологий")
        for topic_prefix, (topic_label, topic_url) in _TOPICS.items():
            if topic_prefix in t:
                try:
                    items = await self._fetch_feed(topic_url)
                    if not items:
                        return f"Не удалось загрузить новости {topic_label}."
                    self._last_items = items
                    self._last_label = f"Новости {topic_label}"
                    return self._format_slice(self._last_label, items, 0)
                except Exception:
                    return f"Ошибка при загрузке новостей {topic_label}."

        # 7. Региональные новости ("новости краснодара", "новости в москве")
        cleaned = re.sub(
            r"\b(?:расскажи|скажи|покажи|какие|свежие|последние|главные|сегодня|за|день|новости|новостей|сводка|дайджест|от|из|по|в|во|города|городе)\b",
            " ",
            t,
        )
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        city = ""
        if cleaned and not explicit_source:
            city = self._normalize_city(cleaned)
        if city:
            try:
                result = await self._read_region(city)
                if not result:
                    return f"Свежих новостей по региону {city} не найдено."
                return result
            except Exception:
                return f"Не удалось загрузить новости для региона {city}."

        # 7.5. Город не задан — приоритет региональным новостям региона
        # по умолчанию. При пустой ленте или ошибке тихо уходим на главный.
        if not explicit_source and self.default_region:
            try:
                result = await self._read_region(self.default_region)
                if result:
                    return result
            except Exception:
                pass

        # 8. Основной источник новостей (РИА / ТАСС / РБК / Лента / Интерфакс)
        source_title, source_url = _SOURCES[chosen_source_key]
        try:
            items = await self._fetch_feed(source_url)
            if not items:
                return f"Лента {source_title} временно недоступна."
            self._last_items = items
            self._last_label = f"Главные новости ({source_title})"
            return self._format_slice(self._last_label, items, 0)
        except Exception:
            return f"Не удалось загрузить новости из источника {source_title}."
