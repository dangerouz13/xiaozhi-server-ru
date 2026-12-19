"""Каталог Yandex Music для меню «Музыка» на устройстве.

Безопасность:
- HTTP-эндпоинты доступны только с заголовком X-Key = Client-Id устройства,
  который регистрируется при WS-подключении (register_client_key).
- Наружу отдаются только id/названия треков и жанров. Токен Yandex Music,
  ссылки на аудио и полные Track-объекты не покидают сервер.
- Каждая выборка ограничена MAX_TRACKS (16) треками и кэшируется на
  CACHE_TTL_SEC, чтобы не дёргать API на каждое открытие меню.
"""
import json
import os
import random
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from config.logger import setup_logging
from core.skills._common import is_rate_limit_error
from core.skills.news import get_data_dir

TAG = __name__
logger = setup_logging()

SERVICE_PREFIX = "__xz_music__:"
MAX_TRACKS = 16
CACHE_TTL_SEC = 600.0
CLIENTS_FILENAME = "music_clients.json"
MAX_KEYS = 64

_SECTIONS: List[Dict[str, str]] = [
    {"id": "genres", "title": "Жанры"},
    {"id": "feed", "title": "Лента"},
    {"id": "recommended", "title": "Рекомендуемые"},
    {"id": "likes", "title": "Из лайков"},
]
_BASE_SECTIONS = {s["id"] for s in _SECTIONS}
_SECTION_RE = re.compile(r"^[a-z0-9_]+$")

# Не-музыкальные разделы каталога Yandex (аудиокниги/подкасты/сказки).
_GENRE_EXCLUDE = {
    "all",  # «Микс» — rotor_station_tracks('genre:all') пуст
    "podcasts",
    "audiobooks",
    "fairytales",
    "poemsforchildren",
    "fiction",
    "nonfictionliterature",
    "booksnotinrussian",
    "forchildren",
    "children",
}
# Подстраховка по названию (детские/сказки/подкасты/аудиокниги).
_GENRE_TITLE_EXCLUDE = ("детск", "сказк", "подкаст", "аудиокниг")

# ---------------------------------------------------------------------------
# Реестр X-Key (Client-Id устройств)
# ---------------------------------------------------------------------------
_keys_loaded = False
_keys: List[str] = []


def _keys_path() -> str:
    return os.path.join(get_data_dir(), CLIENTS_FILENAME)


def _load_keys() -> None:
    global _keys_loaded, _keys
    if _keys_loaded:
        return
    _keys_loaded = True
    try:
        path = _keys_path()
        if not os.path.exists(path):
            return
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        raw = data.get("keys") if isinstance(data, dict) else data
        if isinstance(raw, list):
            for item in raw:
                key = str(item or "").strip()
                if key and key not in _keys and len(_keys) < MAX_KEYS:
                    _keys.append(key)
    except Exception as exc:
        logger.bind(tag=TAG).warning(f"music_clients load failed: {repr(exc)}")


def _save_keys() -> None:
    try:
        path = _keys_path()
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"keys": _keys}, f, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception as exc:
        logger.bind(tag=TAG).warning(f"music_clients save failed: {repr(exc)}")


def _valid_key_shape(key: str) -> bool:
    if len(key) < 8 or len(key) > 64:
        return False
    return not any(c.isspace() or ord(c) < 32 for c in key)


def register_client_key(key: Any) -> bool:
    """Запомнить Client-Id устройства (из WS-хендшейка) для X-Key."""
    global _keys
    value = str(key or "").strip()
    if not _valid_key_shape(value):
        return False
    _load_keys()
    if value in _keys:
        return True
    _keys.append(value)
    if len(_keys) > MAX_KEYS:
        _keys = _keys[-MAX_KEYS:]
    _save_keys()
    logger.bind(tag=TAG).info(f"Registered music client key: {value[:8]}...")
    return True


def is_client_key_allowed(key: Any) -> bool:
    value = str(key or "").strip()
    if not _valid_key_shape(value):
        return False
    _load_keys()
    return value in _keys


# ---------------------------------------------------------------------------
# Кэш каталога
# ---------------------------------------------------------------------------
_cache: Dict[str, Tuple[float, Any]] = {}


def _cache_get(key: str) -> Any:
    entry = _cache.get(key)
    if entry is None:
        return None
    if time.monotonic() - entry[0] >= CACHE_TTL_SEC:
        _cache.pop(key, None)
        return None
    return entry[1]


def _cache_set(key: str, value: Any) -> None:
    _cache[key] = (time.monotonic(), value)


def invalidate_cache() -> None:
    _cache.clear()


def catalog_sections() -> List[Dict[str, str]]:
    return [dict(s) for s in _SECTIONS]


def is_valid_section(section: str) -> bool:
    s = str(section or "").strip().lower()
    if s in _BASE_SECTIONS:
        return True
    if s.startswith("genre:"):
        gid = s.split(":", 1)[1]
        return bool(_SECTION_RE.match(gid))
    return False


def _track_title(track) -> str:
    try:
        artists = ", ".join(
            a.name
            for a in (getattr(track, "artists", None) or [])
            if getattr(a, "name", None)
        )
    except Exception:
        artists = ""
    title = getattr(track, "title", "") or ""
    return f"{artists} - {title}".strip(" -") or "трек"


def _item_from_track(track) -> Optional[Dict[str, str]]:
    if track is None:
        return None
    tid = str(getattr(track, "id", "") or "").strip()
    title = _track_title(track)
    if not tid or not title or title == "трек":
        return None
    return {"id": tid, "title": title}


async def _get_client():
    try:
        from core.fast_skills_bridge import music_skill

        return await music_skill._get_ym_client()
    except Exception as exc:
        logger.bind(tag=TAG).warning(f"catalog yandex client failed: {repr(exc)}")
        return None


async def _get_raw_feed(client):
    feed = _cache_get("__raw_feed__")
    if feed is not None:
        return feed
    feed = await client.feed()
    _cache_set("__raw_feed__", feed)
    return feed


def _tracks_to_items(tracks, limit: int = MAX_TRACKS) -> List[Dict[str, str]]:
    items: List[Dict[str, str]] = []
    seen = set()
    for tr in tracks or []:
        item = _item_from_track(tr)
        if not item or item["id"] in seen:
            continue
        seen.add(item["id"])
        items.append(item)
        if len(items) >= limit:
            break
    return items


async def _load_genres(client) -> List[Dict[str, str]]:
    raw = await client.genres()
    items: List[Dict[str, str]] = []
    for g in raw or []:
        gid = str(getattr(g, "id", "") or "").strip().lower()
        title = str(getattr(g, "title", "") or "").strip()
        low_title = title.lower()
        if (
            not gid
            or not title
            or gid in _GENRE_EXCLUDE
            or any(w in low_title for w in _GENRE_TITLE_EXCLUDE)
        ):
            continue
        items.append({"id": gid, "title": title})
    return items


async def _load_feed(client) -> List[Dict[str, str]]:
    feed = await _get_raw_feed(client)
    items: List[Dict[str, str]] = []
    seen = set()
    for day in getattr(feed, "days", None) or []:
        for tr in getattr(day, "tracks_to_play", None) or []:
            item = _item_from_track(tr)
            if not item or item["id"] in seen:
                continue
            seen.add(item["id"])
            items.append(item)
            if len(items) >= MAX_TRACKS:
                return items
    return items


async def _load_recommended(client) -> List[Dict[str, str]]:
    feed = await _get_raw_feed(client)
    ids: List[str] = []
    for gp in getattr(feed, "generated_playlists", None) or []:
        pl = getattr(gp, "data", None)
        for short in getattr(pl, "tracks", None) or []:
            tid = str(getattr(short, "id", "") or "").strip()
            if not tid:
                tid = str(getattr(getattr(short, "track", None), "id", "") or "").strip()
            if tid and tid not in ids:
                ids.append(tid)
                if len(ids) >= MAX_TRACKS:
                    break
        if len(ids) >= MAX_TRACKS:
            break
    if ids:
        try:
            full = await client.tracks(ids)
            by_id = {str(getattr(t, "id", "")): t for t in (full or [])}
            items = []
            for tid in ids:
                item = _item_from_track(by_id.get(tid))
                if item:
                    items.append(item)
            if items:
                return items[:MAX_TRACKS]
        except Exception as exc:
            logger.bind(tag=TAG).warning(f"recommended tracks fetch failed: {repr(exc)}")
    return await _load_feed(client)


async def _load_likes(client) -> List[Dict[str, str]]:
    likes = await client.users_likes_tracks()
    shorts = list(getattr(likes, "tracks", None) or [])
    ids: List[str] = []
    seen = set()
    for short in shorts:
        tid = str(getattr(short, "id", "") or "").strip()
        if not tid:
            tid = str(getattr(getattr(short, "track", None), "id", "") or "").strip()
        if tid and tid not in seen:
            seen.add(tid)
            ids.append(tid)
    if not ids:
        return []
    random.shuffle(ids)
    chosen = ids[:MAX_TRACKS]
    full = await client.tracks(chosen)
    by_id = {str(getattr(t, "id", "")): t for t in (full or [])}
    items: List[Dict[str, str]] = []
    for tid in chosen:
        item = _item_from_track(by_id.get(tid))
        if item:
            items.append(item)
    return items


async def _load_genre(client, genre_id: str) -> List[Dict[str, str]]:
    genres = await get_section_items("genres")
    allowed = {g["id"] for g in genres}
    if genre_id not in allowed:
        return []
    items: List[Dict[str, str]] = []
    seen = set()
    for _ in range(3):
        if len(items) >= 12:
            break
        res = await client.rotor_station_tracks(f"genre:{genre_id}")
        for entry in getattr(res, "sequence", None) or []:
            tr = getattr(entry, "track", None) or entry
            item = _item_from_track(tr)
            if not item or item["id"] in seen:
                continue
            seen.add(item["id"])
            items.append(item)
            if len(items) >= MAX_TRACKS:
                break
    return items


async def get_section_items(section: str) -> List[Dict[str, str]]:
    section = str(section or "").strip().lower()
    if not is_valid_section(section):
        return []
    cache_key = f"sec:{section}"
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached
    client = await _get_client()
    if client is None:
        return []
    try:
        if section == "genres":
            items = await _load_genres(client)
        elif section == "feed":
            items = await _load_feed(client)
        elif section == "recommended":
            items = await _load_recommended(client)
        elif section == "likes":
            items = await _load_likes(client)
        elif section.startswith("genre:"):
            items = await _load_genre(client, section.split(":", 1)[1])
        else:
            return []
    except Exception as exc:
        if is_rate_limit_error(exc):
            try:
                from core.fast_skills_bridge import music_skill

                music_skill._rate_guard.mark()
            except Exception:
                pass
        logger.bind(tag=TAG).warning(f"catalog section '{section}' failed: {repr(exc)}")
        return []
    _cache_set(cache_key, items)
    return items


async def get_section_page(section: str, offset: int = 0, limit: int = MAX_TRACKS) -> Dict[str, Any]:
    section = str(section or "").strip().lower()
    items = await get_section_items(section)
    if section == "genres":
        return {
            "section": section,
            "kind": "genre",
            "total": len(items),
            "offset": 0,
            "items": items[:64],
        }
    try:
        off = max(0, int(offset))
    except Exception:
        off = 0
    try:
        lim = max(1, min(MAX_TRACKS, int(limit)))
    except Exception:
        lim = MAX_TRACKS
    page = items[off:off + lim]
    return {
        "section": section,
        "kind": "track",
        "total": len(items),
        "offset": off,
        "items": page,
    }


def play_command(section: str, track_id: str) -> str:
    return f"{SERVICE_PREFIX}play:{section}|{track_id}"
