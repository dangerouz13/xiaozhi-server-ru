import html
import json
import os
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


# ---------------------------------------------------------------------------
# Runtime-мутируемый каталог источников: админ-страница + JSON overlay.
#
# _SOURCES/_TOPICS выше — неизменяемые встроенные значения по умолчанию.
# Пользовательские источники живут в модульном состоянии (_CUSTOM_SOURCES,
# _CUSTOM_COUNTS, _default_source_key) и переживают перезапуск через
# data/news_sources.json (атомарная запись: tmp + os.replace).
#
# Поток событий один (asyncio), все мутации — обычные присваивания dict/str
# без await внутри секций мутации; отдельных блокировок нет намеренно.
#
# Голосовое переключение («поставь источник новостей РБК») меняет ТОЛЬКО
# self.default_source_key живого синглтона (in-memory) и НЕ пишет файл:
# персистентный путь — админ-страница / POST /news/sources.
# ---------------------------------------------------------------------------

_DEFAULT_SOURCE_FALLBACK = "риа"
_BUILTIN_SOURCES: Dict[str, Tuple[str, str]] = dict(_SOURCES)
_CUSTOM_SOURCES: Dict[str, Tuple[str, str]] = {}
_CUSTOM_COUNTS: Dict[str, int] = {}
_default_source_key: Optional[str] = None
_INSTANCES: List["NewsSkill"] = []

OVERLAY_FILENAME = "news_sources.json"


def get_data_dir() -> str:
    # Каталог data/ того же проекта, откуда upstream грузит data/.config.yaml
    # (config/config_loader.py: dirname(dirname(config/config_loader.py)) +
    # "data/"); для core/skills/news.py это те же три уровня вверх.
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    candidate = os.path.join(root, "data")
    if os.path.isdir(candidate):
        return candidate
    for path in ("/opt/xiaozhi-esp32-server/data", "/root/xiaozhi-esp32-server/data"):
        if os.path.isdir(path):
            return path
    return candidate


def overlay_path() -> str:
    return os.path.join(get_data_dir(), OVERLAY_FILENAME)


def normalize_source_key(name) -> str:
    return re.sub(r"\s+", " ", str(name or "").strip().lower())


def get_sources() -> Dict[str, Tuple[str, str]]:
    merged = dict(_BUILTIN_SOURCES)
    merged.update(_CUSTOM_SOURCES)  # свои побеждают при коллизии имён
    return merged


def get_custom_counts() -> Dict[str, int]:
    return dict(_CUSTOM_COUNTS)


def get_default_source_key() -> str:
    current = _default_source_key or _DEFAULT_SOURCE_FALLBACK
    return current if current in get_sources() else _DEFAULT_SOURCE_FALLBACK


def resolve_default_source(config_default=None) -> Optional[str]:
    """Приоритет: default из JSON-overlay > news.default_source из
    .config.yaml > None (класс возьмёт «риа»)."""
    if _default_source_key and _default_source_key in get_sources():
        return _default_source_key
    key = normalize_source_key(config_default)
    return key if key in get_sources() else None


def read_news_config() -> dict:
    """Блок news: из data/.config.yaml (путь — как у загрузчика конфига)."""
    paths = [os.path.join(get_data_dir(), ".config.yaml")]
    for path in (
        "/opt/xiaozhi-esp32-server/data/.config.yaml",
        "/root/xiaozhi-esp32-server/data/.config.yaml",
    ):
        if path not in paths:
            paths.append(path)
    for cfg_path in paths:
        if not os.path.exists(cfg_path):
            continue
        try:
            import yaml

            with open(cfg_path, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
            block = data.get("news")
            if isinstance(block, dict):
                return block
        except Exception:
            continue
    return {}


def validate_source_input(name, url, count=None):
    key = normalize_source_key(name)
    if not key or len(key) > 30:
        raise ValueError("название источника должно быть 1-30 символов")
    parsed = urllib.parse.urlparse(str(url or "").strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("url должен быть http(s)")
    if count is None or count == "":
        clean_count = None
    else:
        try:
            clean_count = int(count)
        except (TypeError, ValueError):
            raise ValueError("count — целое число 1..20")
        if not 1 <= clean_count <= 20:
            raise ValueError("count — целое число 1..20")
    return key, str(url).strip(), clean_count


def add_source(name, url, count=None) -> str:
    key, clean_url, clean_count = validate_source_input(name, url, count)
    _CUSTOM_SOURCES[key] = (str(name).strip(), clean_url)
    if clean_count is None:
        _CUSTOM_COUNTS.pop(key, None)
    else:
        _CUSTOM_COUNTS[key] = clean_count
    return key


def is_builtin_source(name) -> bool:
    return normalize_source_key(name) in _BUILTIN_SOURCES


def remove_source(name) -> bool:
    global _default_source_key
    key = normalize_source_key(name)
    existed = _CUSTOM_SOURCES.pop(key, None) is not None
    _CUSTOM_COUNTS.pop(key, None)
    if _default_source_key == key:
        _default_source_key = None
    if existed:
        for inst in _INSTANCES:
            if inst.default_source_key == key:
                inst.default_source_key = get_default_source_key()
    return existed


def set_default_source(name) -> bool:
    global _default_source_key
    key = normalize_source_key(name)
    if key not in get_sources():
        return False
    _default_source_key = key
    for inst in _INSTANCES:
        inst.default_source_key = key
    return True


def get_effective_default() -> str:
    for inst in reversed(_INSTANCES):
        if inst.default_source_key in get_sources():
            return inst.default_source_key
    return get_default_source_key()


def get_live_items_per_page() -> Optional[int]:
    for inst in reversed(_INSTANCES):
        if inst.items_per_page != 3:
            return inst.items_per_page
    return None


def list_sources() -> List[dict]:
    merged = get_sources()
    keys = list(_BUILTIN_SOURCES) + [k for k in _CUSTOM_SOURCES if k not in _BUILTIN_SOURCES]
    result = []
    for key in keys:
        title, url = merged[key]
        entry = {"key": key, "name": title, "url": url, "builtin": key in _BUILTIN_SOURCES}
        if key in _CUSTOM_COUNTS:
            entry["count"] = _CUSTOM_COUNTS[key]
        result.append(entry)
    return result


def _apply_overlay(raw) -> None:
    global _default_source_key
    _CUSTOM_SOURCES.clear()
    _CUSTOM_COUNTS.clear()
    _default_source_key = None
    if not isinstance(raw, dict):
        return
    entries = raw.get("custom")
    if isinstance(entries, list):
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            try:
                add_source(entry.get("name"), entry.get("url"), entry.get("count"))
            except ValueError:
                continue  # forward-tolerant: битые записи пропускаем
    default_key = normalize_source_key(raw.get("default"))
    if default_key in get_sources():
        _default_source_key = default_key


def load_overlay(path: Optional[str] = None) -> bool:
    """Загружает data/news_sources.json (или сбрасывает state, если файла нет).
    Неизвестные ключи схемы игнорируются; битый JSON — state не трогает."""
    target = path or overlay_path()
    if not os.path.exists(target):
        _apply_overlay({})
        return False
    try:
        with open(target, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception:
        return False
    _apply_overlay(raw)
    return True


def save_overlay(path: Optional[str] = None) -> str:
    target = path or overlay_path()
    payload = {
        "default": _default_source_key or get_default_source_key(),
        "custom": [
            dict(
                {"name": title, "url": url},
                **({"count": _CUSTOM_COUNTS[key]} if key in _CUSTOM_COUNTS else {}),
            )
            for key, (title, url) in _CUSTOM_SOURCES.items()
        ],
    }
    directory = os.path.dirname(target) or "."
    os.makedirs(directory, exist_ok=True)
    tmp = target + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp, target)
    return target


try:
    load_overlay()
except Exception:
    pass


class NewsSkill:
    def __init__(self, default_source_key: Optional[str] = None, items_per_page: int = 3):
        key = normalize_source_key(default_source_key)
        if key not in get_sources():
            key = get_default_source_key()
        self.default_source_key = key
        self.items_per_page = max(1, min(7, items_per_page))
        self._last_items: List[Tuple[str, str]] = []
        self._last_offset: int = 0
        self._last_label: str = ""
        _INSTANCES.append(self)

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

    def _format_slice(
        self, label: str, items: List[Tuple[str, str]], offset: int, page_size: Optional[int] = None
    ) -> str:
        chunk = items[offset : offset + (page_size or self.items_per_page)]
        if not chunk:
            return "Больше свежих новостей в этой ленте нет."
        self._last_offset = offset + len(chunk)
        numbered = [f"{idx + 1}. {title}" for idx, (title, _) in enumerate(chunk, start=offset)]
        return f"{label}: " + ". ".join(numbered) + "."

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

        # Живой каталог: встроенные + пользовательские (админка/overlay),
        # свои имена побеждают при коллизии, регистронезависимый ключ.
        sources = get_sources()

        # 4. Смена источника по умолчанию: "поставь источник новостей РБК".
        # Только in-memory (этот синглтон); файл НЕ пишем — персистентный
        # путь для источника по умолчанию: admin-страница / POST /news/sources.
        if any(w in t for w in ("источник", "поставь", "выбери", "переключи", "установи")):
            for key, (title_ru, _) in sources.items():
                if re.search(rf"\b{re.escape(key)}\w*\b", t):
                    self.default_source_key = key
                    return f"Источник новостей по умолчанию переключён на {title_ru}."

        # 5. Выбор источника для разового запроса ("новости от ТАСС", "новости РБК")
        # Источник по умолчанию может быть переопределён для устройства в админке.
        device_default = getattr(conn, "news_source_override", None) if conn is not None else None
        default_source_key = (
            device_default if device_default in sources else self.default_source_key
        )
        chosen_source_key = default_source_key
        explicit_source = False
        for key in sources:
            if re.search(rf"\b{re.escape(key)}\w*\b", t):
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
        if cleaned and not explicit_source:
            city = self._normalize_city(cleaned)
            if city:
                try:
                    url = self._google_news_rss(f"{city} новости")
                    items = await self._fetch_feed(url, strip_source_suffix=True)
                    if not items:
                        return f"Свежих новостей по региону {city} не найдено."
                    self._last_items = items
                    self._last_label = f"Новости: {city}"
                    return self._format_slice(self._last_label, items, 0)
                except Exception:
                    return f"Не удалось загрузить новости для региона {city}."

        # 8. Основной источник новостей (встроенные + свои из overlay/админки)
        if chosen_source_key not in sources:
            chosen_source_key = (
                default_source_key
                if default_source_key in sources
                else get_default_source_key()
            )
        source_title, source_url = sources[chosen_source_key]
        page_size = _CUSTOM_COUNTS.get(chosen_source_key)
        try:
            items = await self._fetch_feed(source_url)
            if not items:
                return f"Лента {source_title} временно недоступна."
            self._last_items = items
            self._last_label = f"Главные новости ({source_title})"
            return self._format_slice(self._last_label, items, 0, page_size=page_size)
        except Exception:
            return f"Не удалось загрузить новости из источника {source_title}."
