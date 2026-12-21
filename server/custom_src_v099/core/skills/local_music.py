"""Локальное воспроизведение «Волны» и «Музыки» на устройстве (как радио).

Устройство (ESP32) запускает треки своим локальным плеером RadioPlayer по
прямому URL mp3 (как интернет-радио). Сервер здесь — только «дирижёр»:
- ведёт rotor-сессию Яндекс «Моей волны» и очередь раздела меню «Музыка»;
- выдаёт по HTTP JSON следующего трека {title, url, ...};
- принимает обратную связь: дослушан/пропуск/лайк/дизлайк/стоп;
- останавливает серверные WebSocket-стримы, чтобы не было двух источников.

HTTP-эндпоинты (порт 8003, X-Key = Client-Id устройства, см. http_server.py):
    POST /music/wave/start
    POST /music/wave/like
    POST /music/wave/dislike
    POST /music/play     {"section": "...", "track_id": "..."}
    POST /music/next     {"reason": "eof"|"skip", "played_sec": 12.3}
    POST /music/stop
"""
import asyncio
import json
import random
import re
import secrets
import time
from typing import Dict, List, Optional, Tuple
from urllib.parse import quote

from config.logger import setup_logging
from core.skills import music_catalog
from core.skills._common import is_rate_limit_error

TAG = __name__
logger = setup_logging()

# Тот же seed, что и у голосовой «Моей волны».
WAVE_SEED = "user:onyourwave"

# Методы rotor-фидбека (как в wave.py).
_FB_RADIO_STARTED = "rotor_session_feedback_radio_started"
_FB_TRACK_STARTED = "rotor_session_feedback_track_started"
_FB_TRACK_FINISHED = "rotor_session_feedback_track_finished"
_FB_SKIP = "rotor_session_feedback_skip"


class LocalMusicService:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._mode: Optional[str] = None  # "wave" | "music" | None
        self._current: Optional[Dict] = None

        # --- волна (rotor) ---
        self._session_id: Optional[str] = None
        self._batch_id: Optional[str] = None
        self._seq: List = []
        self._played_wave_ids: List[str] = []

        # --- музыка (очередь раздела меню) ---
        self._music_queue: List[Dict[str, str]] = []
        self._music_pos: int = -1
        self._music_played_ids: set = set()
        self._music_played_titles: set = set()

        # --- прокси-потоки: токен -> (прямая ссылка, срок) ---
        self._streams: Dict[str, Tuple[str, float]] = {}

        # --- прокси обложек (iTunes/Deezer ищет сервер, устройство качает
        # только plain HTTP к нам — никакого TLS во время воспроизведения) ---
        self._cover_cache: Dict[str, Tuple[float, Dict]] = {}

    # ------------------------------------------------------------- stream proxy
    def _stream_path(self, upstream_url: str) -> str:
        """Прячем прямую ссылку Яндекса за токеном своего /music/stream/."""
        now = time.monotonic()
        if len(self._streams) > 64:
            self._streams = {
                k: v for k, v in self._streams.items() if now - v[1] < 3600.0
            }
        token = secrets.token_urlsafe(18)
        self._streams[token] = (upstream_url, now)
        return f"/music/stream/{token}"

    def resolve_stream(self, token: str) -> Optional[str]:
        entry = self._streams.get(str(token or ""))
        if entry is None:
            return None
        url, created = entry
        if time.monotonic() - created > 3600.0:
            self._streams.pop(token, None)
            return None
        return url

    # ------------------------------------------------------------- cover proxy
    async def _http_get(self, session, url: str, limit: int = 4 * 1024 * 1024):
        try:
            async with session.get(
                url, allow_redirects=True, headers={"Accept-Encoding": "identity"}
            ) as resp:
                if resp.status != 200:
                    return None
                parts = []
                total = 0
                async for chunk in resp.content.iter_chunked(16384):
                    total += len(chunk)
                    if total > limit:
                        return None
                    parts.append(chunk)
                return b"".join(parts)
        except Exception as exc:
            logger.bind(tag=TAG).debug(f"cover http failed {url}: {repr(exc)}")
            return None

    @staticmethod
    def _norm_lookup(text: str) -> str:
        return re.sub(r"\s+", " ", str(text or "").lower().strip())

    async def _find_cover_online(self, title: str) -> Optional[Dict]:
        """iTunes Search (основной) -> Deezer (запасной): url обложки + альбом."""
        import aiohttp

        try:
            timeout = aiohttp.ClientTimeout(total=20, connect=10)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                want = self._norm_lookup(title)
                art = ""
                album = ""
                # --- iTunes ---
                url = (
                    "https://itunes.apple.com/search?term="
                    + quote(title, safe="")
                    + "&entity=song&limit=10&country=RU"
                )
                body = await self._http_get(session, url, 512 * 1024)
                if body:
                    try:
                        root = json.loads(body.decode("utf-8", "ignore"))
                    except Exception:
                        root = {}
                    first_url = ""
                    first_album = ""
                    for it in (root.get("results") or []):
                        if not isinstance(it, dict):
                            continue
                        aw = str(it.get("artworkUrl100") or "")
                        if not aw:
                            continue
                        cn = str(it.get("collectionName") or "")
                        if not first_url:
                            first_url, first_album = aw, cn
                        key = self._norm_lookup(
                            f"{it.get('artistName', '')} - {it.get('trackName', '')}"
                        )
                        if key == want:
                            art, album = aw, cn
                            break
                    if not art:
                        art, album = first_url, first_album
                # --- Deezer fallback ---
                if not art:
                    url = (
                        "https://api.deezer.com/search?q="
                        + quote(title, safe="")
                        + "&limit=10"
                    )
                    body = await self._http_get(session, url, 512 * 1024)
                    if body:
                        try:
                            root = json.loads(body.decode("utf-8", "ignore"))
                        except Exception:
                            root = {}
                        first_url = ""
                        first_album = ""
                        for it in (root.get("data") or []):
                            if not isinstance(it, dict):
                                continue
                            al = it.get("album") or {}
                            if not isinstance(al, dict):
                                continue
                            cover = str(
                                al.get("cover_big") or al.get("cover_medium") or ""
                            )
                            if not cover:
                                continue
                            al_title = str(al.get("title") or "")
                            if not first_url:
                                first_url, first_album = cover, al_title
                            ar = it.get("artist") or {}
                            ar_name = ar.get("name", "") if isinstance(ar, dict) else ""
                            key = self._norm_lookup(
                                f"{ar_name} - {it.get('title', '')}"
                            )
                            if key == want:
                                art, album = cover, al_title
                                break
                        if not art:
                            art, album = first_url, first_album
                if not art:
                    return None
                # iTunes artworkUrl100 -> 200x200bb (на экране 96 px)
                art = art.replace("100x100bb", "200x200bb")
                jpeg = await self._http_get(session, art, 1024 * 1024)
                if not jpeg:
                    return None
                return {"album": album, "jpeg": jpeg}
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.bind(tag=TAG).warning(f"cover search failed '{title}': {repr(exc)}")
            return None

    async def cover_for_title(self, title: str) -> Optional[Tuple[str, bytes]]:
        title = str(title or "").strip()
        if not title:
            return None
        norm = self._norm_lookup(title)
        now = time.monotonic()
        cached = self._cover_cache.get(norm)
        if cached and now - cached[0] < 3600.0:
            return str(cached[1].get("album") or ""), cached[1].get("jpeg") or b""
        if len(self._cover_cache) > 48:
            self._cover_cache = {
                k: v
                for k, v in self._cover_cache.items()
                if now - v[0] < 3600.0
            }
        found = await self._find_cover_online(title)
        if not found:
            return None
        self._cover_cache[norm] = (now, found)
        return str(found.get("album") or ""), found.get("jpeg") or b""

    # ------------------------------------------------------------------ utils
    def is_active(self, mode: Optional[str] = None) -> bool:
        if mode is None:
            return self._mode in ("wave", "music")
        return self._mode == mode

    def status(self) -> Dict:
        cur = self._current or {}
        return {
            "ok": True,
            "active": self._mode is not None,
            "mode": self._mode,
            "title": cur.get("title", ""),
            "track_id": cur.get("track_id", ""),
        }

    async def _get_client(self):
        # Общий авторизованный клиент Яндекс Музыки из существующих скиллов.
        try:
            from core.fast_skills_bridge import music_skill

            client = await music_skill._get_ym_client()
            if client is not None:
                return client
        except Exception as exc:
            logger.bind(tag=TAG).warning(f"local_music ym client failed: {repr(exc)}")
        try:
            from core.fast_skills_bridge import wave_skill

            return await wave_skill._get_client()
        except Exception as exc:
            logger.bind(tag=TAG).warning(f"local_music wave client failed: {repr(exc)}")
            return None

    @staticmethod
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

    @staticmethod
    def _track_album(track) -> str:
        try:
            albums = getattr(track, "albums", None) or []
            for album in albums:
                title = getattr(album, "title", None)
                if title:
                    return str(title)
        except Exception:
            pass
        return ""

    async def _track_url(self, track) -> Optional[str]:
        try:
            infos = await track.get_download_info_async()
            if not infos:
                return None
            mp3_infos = [d for d in infos if getattr(d, "codec", "") == "mp3"]
            # Для локального RadioPlayer на ESP32 берём минимальный mp3-битрейт
            # (обычно 128 kbps): 320 kbps на слабом Wi-Fi/при нехватке RAM даёт
            # заикание, а на динамике устройства разницы не слышно.
            best = sorted(
                mp3_infos or infos,
                key=lambda x: getattr(x, "bitrate_in_kbps", 0) or 0,
            )[0]
            url = await best.get_direct_link_async()
            if url and url.startswith("http"):
                return url
        except Exception as exc:
            self._mark_rate_limited(exc)
            logger.bind(tag=TAG).warning(f"local_music track url error: {repr(exc)}")
        return None

    @staticmethod
    def _mark_rate_limited(exc) -> None:
        if is_rate_limit_error(exc):
            try:
                from core.fast_skills_bridge import music_skill

                music_skill._rate_guard.mark()
            except Exception:
                pass

    async def _feedback(self, client, coro_name: str, *args, **kwargs) -> None:
        try:
            await getattr(client, coro_name)(*args, **kwargs)
        except Exception as exc:
            self._mark_rate_limited(exc)
            logger.bind(tag=TAG).warning(
                f"local_music feedback {coro_name} failed: {repr(exc)}"
            )

    @staticmethod
    def _norm_title(title: str) -> str:
        return re.sub(r"\s+", " ", str(title or "").lower().strip())

    @staticmethod
    def _played_seconds(cur: Optional[Dict], reported=None) -> float:
        if not cur:
            return 0.0
        try:
            if reported is not None:
                played = float(reported)
            else:
                played = time.monotonic() - float(cur.get("started_mono") or time.monotonic())
        except Exception:
            played = 0.0
        dur = cur.get("duration_sec")
        if dur:
            played = min(played, float(dur))
        return max(0.0, played)

    async def _stop_ws_skills(self) -> None:
        """Погасить серверные WebSocket-стримы (один источник звука)."""
        try:
            from core.fast_skills_bridge import (
                music_skill,
                radio_skill,
                story_skill,
                wave_skill,
            )
        except Exception:
            return
        if getattr(music_skill, "playing", False):
            try:
                await music_skill.stop_stream(save_pause=False)
            except Exception as exc:
                logger.bind(tag=TAG).warning(f"stop music_skill failed: {repr(exc)}")
        if getattr(wave_skill, "playing", False):
            try:
                await wave_skill.stop_stream()
            except Exception as exc:
                logger.bind(tag=TAG).warning(f"stop wave_skill failed: {repr(exc)}")
        if getattr(story_skill, "playing", False):
            try:
                await story_skill.stop_stream()
            except Exception as exc:
                logger.bind(tag=TAG).warning(f"stop story_skill failed: {repr(exc)}")
        if getattr(radio_skill, "playing", False):
            try:
                await radio_skill.stop_stream()
            except Exception as exc:
                logger.bind(tag=TAG).warning(f"stop radio_skill failed: {repr(exc)}")

    async def _reset_locked(self) -> None:
        self._mode = None
        self._current = None
        self._session_id = None
        self._batch_id = None
        self._seq = []
        self._played_wave_ids = []
        self._music_queue = []
        self._music_pos = -1
        self._music_played_ids = set()
        self._music_played_titles = set()

    async def reset_for_ws(self) -> None:
        """Вызывается при старте голосового WS-скилла: локальный режим уступает."""
        async with self._lock:
            if self._mode is not None:
                logger.bind(tag=TAG).info(
                    f"local_music reset (WS skill takes over, was {self._mode})"
                )
            await self._reset_locked()

    def _payload(self, mode: str, title: str, url: str, track_id: str,
                 duration: Optional[float] = None, album: str = "") -> Dict:
        return {
            "ok": True,
            "mode": mode,
            "title": title,
            "album": album or "",
            "url": self._stream_path(url),
            "track_id": track_id,
            "duration": round(float(duration), 2) if duration else None,
        }

    # ------------------------------------------------------------------ wave
    async def _wave_refill(self, client, max_retries: int = 3) -> bool:
        if not self._session_id:
            return False
        for attempt in range(max_retries):
            try:
                res = await client.rotor_session_tracks(
                    self._session_id, queue=self._played_wave_ids[-10:]
                )
                if res and res.sequence:
                    self._seq.extend(res.sequence)
                    if getattr(res, "batch_id", None):
                        self._batch_id = res.batch_id
                    return True
                return False
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._mark_rate_limited(exc)
                msg = repr(exc)
                transient = (
                    "429" in msg
                    or "too-many-requests" in msg
                    or "NetworkError" in msg
                    or "Timeout" in msg
                )
                if transient and attempt < max_retries - 1:
                    await asyncio.sleep(min(2 ** attempt, 4))
                    continue
                logger.bind(tag=TAG).warning(f"local_music wave batch failed: {msg}")
                return False
        return False

    async def _wave_next_track(self, client) -> Optional[Tuple[object, str, str]]:
        attempts = 0
        while attempts < 5:
            attempts += 1
            while self._seq:
                item = self._seq.pop(0)
                track = getattr(item, "track", None) or item
                if track is None or getattr(track, "id", None) is None:
                    continue
                title = self._track_title(track)
                url = await self._track_url(track)
                if not url:
                    logger.bind(tag=TAG).warning(
                        f"local_music wave: no url for '{title}', skipping"
                    )
                    continue
                return track, title, url
            if not await self._wave_refill(client):
                return None
        return None

    async def _wave_emit_track(self, client, resolved) -> Dict:
        track, title, url = resolved
        track_id_str = str(getattr(track, "track_id", "") or getattr(track, "id", "") or "")
        duration_sec = (
            (track.duration_ms / 1000.0) if getattr(track, "duration_ms", None) else None
        )
        album = self._track_album(track)
        numeric_id = getattr(track, "id", None)
        self._played_wave_ids.append(track_id_str or str(numeric_id))
        self._current = {
            "kind": "wave",
            "track_id": track_id_str,
            "numeric_id": numeric_id,
            "title": title,
            "album": album,
            "url": url,
            "duration_sec": duration_sec,
            "started_mono": time.monotonic(),
            "batch_id": self._batch_id,
        }
        await self._feedback(
            client, _FB_TRACK_STARTED, self._session_id, numeric_id, self._batch_id
        )
        logger.bind(tag=TAG).info(f"local wave track: '{title}'")
        return self._payload(
            "wave", title, url, track_id_str, duration_sec, album
        )

    async def start_wave(self) -> Dict:
        async with self._lock:
            await self._stop_ws_skills()
            await self._reset_locked()
            client = await self._get_client()
            if client is None:
                return {"ok": False, "error": "yandex unavailable"}
            try:
                session = await client.rotor_session_new(WAVE_SEED)
            except Exception as exc:
                self._mark_rate_limited(exc)
                logger.bind(tag=TAG).warning(
                    f"local_music rotor_session_new failed: {repr(exc)}"
                )
                return {"ok": False, "error": "wave session failed"}
            if session is None or getattr(session, "radio_session_id", None) is None:
                return {"ok": False, "error": "wave session empty"}
            self._mode = "wave"
            self._session_id = session.radio_session_id
            self._batch_id = getattr(session, "batch_id", None)
            self._seq = list(session.sequence or [])
            self._played_wave_ids = []
            await self._feedback(
                client, _FB_RADIO_STARTED, self._session_id, self._batch_id
            )
            logger.bind(tag=TAG).info(f"local wave started: {self._session_id}")
            resolved = await self._wave_next_track(client)
            if not resolved:
                await self._reset_locked()
                return {"ok": False, "error": "no tracks"}
            return await self._wave_emit_track(client, resolved)

    async def _wave_advance(self, client, reason: str, played_sec=None) -> Dict:
        cur = self._current
        if cur is None:
            return {"ok": False, "stop": True}
        played = self._played_seconds(cur, played_sec)
        fb = _FB_TRACK_FINISHED if reason == "eof" else _FB_SKIP
        await self._feedback(
            client, fb, self._session_id, cur.get("numeric_id"), played, cur.get("batch_id")
        )
        self._current = None
        resolved = await self._wave_next_track(client)
        if not resolved:
            await self._reset_locked()
            return {"ok": False, "stop": True}
        return await self._wave_emit_track(client, resolved)

    async def like(self) -> Dict:
        async with self._lock:
            cur = self._current
            if not cur:
                return {"ok": False, "error": "nothing playing"}
            client = await self._get_client()
            if client is None:
                return {"ok": False, "error": "yandex unavailable"}
            tid = cur.get("track_id") or str(cur.get("numeric_id") or "")
            if not tid:
                return {"ok": False, "error": "no track id"}
            try:
                await client.users_likes_tracks_add(tid)
                logger.bind(tag=TAG).info(f"local wave liked: '{cur.get('title')}'")
                return {"ok": True}
            except Exception as exc:
                self._mark_rate_limited(exc)
                logger.bind(tag=TAG).warning(f"local wave like failed: {repr(exc)}")
                return {"ok": False, "error": "like failed"}

    async def dislike(self, played_sec=None) -> Dict:
        async with self._lock:
            if not self._current:
                return {"ok": False, "stop": True}
            client = await self._get_client()
            if client is None:
                await self._reset_locked()
                return {"ok": False, "stop": True}
            cur = self._current
            tid = cur.get("track_id") or str(cur.get("numeric_id") or "")
            if tid:
                try:
                    await client.users_dislikes_tracks_add(tid)
                    logger.bind(tag=TAG).info(
                        f"local {self._mode} disliked: '{cur.get('title')}'"
                    )
                except Exception as exc:
                    self._mark_rate_limited(exc)
                    logger.bind(tag=TAG).warning(
                        f"local dislikes add failed: {repr(exc)}"
                    )
            if self._mode == "wave":
                return await self._wave_advance(client, "skip", played_sec)
            return await self._music_advance_locked(client, cur, "skip", played_sec)

    async def _music_advance_locked(
        self, client, cur: Dict, reason: str, played_sec=None
    ) -> Dict:
        self._mark_music_played(cur)
        self._current = None
        resolved = await self._music_next_track(
            client, cur.get("title", ""), str(cur.get("id") or "")
        )
        if not resolved:
            await self._reset_locked()
            return {"ok": False, "stop": True}
        return await self._music_emit_track(resolved)

    # ----------------------------------------------------------------- music
    async def _resolve_by_query(self, client, query: str) -> Optional[Dict]:
        try:
            search_res = await client.search(query, type_="track")
            tracks = (
                search_res.tracks.results
                if search_res and search_res.tracks and search_res.tracks.results
                else []
            )
        except Exception as exc:
            self._mark_rate_limited(exc)
            logger.bind(tag=TAG).warning(
                f"local_music search '{query}' failed: {repr(exc)}"
            )
            return None
        for cand in tracks[:5]:
            title = self._track_title(cand)
            url = await self._track_url(cand)
            if not url:
                continue
            return {
                "id": str(getattr(cand, "id", "") or ""),
                "title": title,
                "album": self._track_album(cand),
                "url": url,
                "duration_sec": (
                    (cand.duration_ms / 1000.0)
                    if getattr(cand, "duration_ms", None)
                    else None
                ),
            }
        return None

    async def _resolve_from_likes(
        self, client, exclude_title: str = ""
    ) -> Optional[Dict]:
        try:
            likes = await client.users_likes_tracks()
            shorts = list(getattr(likes, "tracks", None) or [])
        except Exception as exc:
            self._mark_rate_limited(exc)
            logger.bind(tag=TAG).warning(
                f"local_music likes list failed: {repr(exc)}"
            )
            return None
        if not shorts:
            return None
        norm_excl = self._norm_title(exclude_title)
        random.shuffle(shorts)
        for short in shorts[:15]:
            track = getattr(short, "track", None)
            if track is None:
                try:
                    track = await short.fetch_track_async()
                except Exception:
                    continue
            if track is None:
                continue
            title = self._track_title(track)
            if norm_excl and self._norm_title(title) == norm_excl:
                continue
            url = await self._track_url(track)
            if not url:
                continue
            return {
                "id": str(getattr(track, "id", "") or ""),
                "title": title,
                "album": self._track_album(track),
                "url": url,
                "duration_sec": (
                    (track.duration_ms / 1000.0)
                    if getattr(track, "duration_ms", None)
                    else None
                ),
            }
        return None

    async def play_query(self, query: str) -> Dict:
        query = str(query or "").strip()
        if not query:
            return {"ok": False, "error": "empty query"}
        async with self._lock:
            await self._stop_ws_skills()
            await self._reset_locked()
            client = await self._get_client()
            if client is None:
                return {"ok": False, "error": "yandex unavailable"}
            resolved = await self._resolve_by_query(client, query)
            if not resolved:
                return {"ok": False, "error": "track not found"}
            self._mode = "music"
            self._music_queue = []
            self._music_pos = -1
            logger.bind(tag=TAG).info(f"local music query: '{query}'")
            return await self._music_emit_track(resolved)

    async def play_likes(self) -> Dict:
        async with self._lock:
            await self._stop_ws_skills()
            await self._reset_locked()
            client = await self._get_client()
            if client is None:
                return {"ok": False, "error": "yandex unavailable"}
            resolved = await self._resolve_from_likes(client)
            if not resolved:
                return {"ok": False, "error": "no liked tracks"}
            self._mode = "music"
            self._music_queue = []
            self._music_pos = -1
            logger.bind(tag=TAG).info("local music likes")
            return await self._music_emit_track(resolved)

    async def _resolve_by_id(self, client, track_id: str) -> Optional[Dict]:
        try:
            tracks = await client.tracks([str(track_id)])
            track = tracks[0] if tracks else None
            if track is None:
                return None
            title = self._track_title(track)
            url = await self._track_url(track)
            if not url:
                return None
            return {
                "id": str(getattr(track, "id", "") or track_id),
                "title": title,
                "album": self._track_album(track),
                "url": url,
                "duration_sec": (
                    (track.duration_ms / 1000.0)
                    if getattr(track, "duration_ms", None)
                    else None
                ),
            }
        except Exception as exc:
            self._mark_rate_limited(exc)
            logger.bind(tag=TAG).warning(f"local_music resolve by id error: {repr(exc)}")
            return None

    def _mark_music_played(self, track: Dict) -> None:
        tid = str(track.get("id") or track.get("track_id") or "").strip()
        if tid:
            self._music_played_ids.add(tid)
        title = self._norm_title(track.get("title", ""))
        if title:
            self._music_played_titles.add(title)

    async def _music_next_from_queue(self, client) -> Optional[Dict]:
        if not self._music_queue:
            return None
        start = self._music_pos + 1 if self._music_pos >= 0 else 0
        for idx in range(start, len(self._music_queue)):
            item = self._music_queue[idx]
            tid = str(item.get("id") or "").strip()
            self._music_pos = idx
            if not tid or tid in self._music_played_ids:
                continue
            resolved = await self._resolve_by_id(client, tid)
            if resolved:
                return resolved
        return None

    async def _music_next_by_shared_word(
        self, client, current_title: str, current_id: str = ""
    ) -> Optional[Dict]:
        try:
            from core.fast_skills_bridge import music_skill

            tokens = music_skill._name_tokens(current_title)
        except Exception:
            tokens = []
        if not tokens:
            return None
        current_id = str(current_id or "")
        current_norm = self._norm_title(current_title)
        for token in tokens[:3]:
            try:
                search_res = await client.search(token, type_="track")
                results = (
                    search_res.tracks.results
                    if search_res and search_res.tracks and search_res.tracks.results
                    else []
                )
            except Exception as exc:
                self._mark_rate_limited(exc)
                logger.bind(tag=TAG).warning(
                    f"local_music shared-word search '{token}' failed: {repr(exc)}"
                )
                return None
            for cand in results[:15]:
                cid = str(getattr(cand, "id", "") or "").strip()
                if not cid or cid == current_id or cid in self._music_played_ids:
                    continue
                ctitle = self._track_title(cand)
                if not ctitle or ctitle == "трек":
                    continue
                ctitle_norm = self._norm_title(ctitle)
                if ctitle_norm == current_norm or ctitle_norm in self._music_played_titles:
                    continue
                try:
                    matched = any(
                        music_skill._tokens_match(token, ctok)
                        for ctok in music_skill._name_tokens(ctitle)
                    )
                except Exception:
                    matched = False
                if not matched:
                    continue
                url = await self._track_url(cand)
                if not url:
                    continue
                return {
                    "id": cid,
                    "title": ctitle,
                    "album": self._track_album(cand),
                    "url": url,
                    "duration_sec": (
                        (cand.duration_ms / 1000.0)
                        if getattr(cand, "duration_ms", None)
                        else None
                    ),
                }
        return None

    async def _music_next_track(
        self, client, current_title: str = "", current_id: str = ""
    ) -> Optional[Dict]:
        resolved = await self._music_next_from_queue(client)
        if resolved:
            return resolved
        if current_title:
            resolved = await self._music_next_by_shared_word(
                client, current_title, current_id
            )
            if resolved:
                return resolved
        return None

    async def _music_emit_track(self, resolved: Dict) -> Dict:
        self._mark_music_played(resolved)
        album = str(resolved.get("album") or "")
        self._current = {
            "kind": "music",
            "track_id": resolved["id"],
            "id": resolved["id"],
            "title": resolved["title"],
            "album": album,
            "url": resolved["url"],
            "duration_sec": resolved.get("duration_sec"),
            "started_mono": time.monotonic(),
        }
        logger.bind(tag=TAG).info(f"local music track: '{resolved['title']}'")
        return self._payload(
            "music", resolved["title"], resolved["url"], resolved["id"],
            resolved.get("duration_sec"), album,
        )

    async def play_section(self, section: str, track_id: str) -> Dict:
        section = str(section or "").strip().lower()
        track_id = str(track_id or "").strip()
        if (
            not music_catalog.is_valid_section(section)
            or section in ("genres", "genre")
            or not re.match(r"^[0-9A-Za-z_-]{1,64}$", track_id)
        ):
            return {"ok": False, "error": "bad request"}
        async with self._lock:
            await self._stop_ws_skills()
            await self._reset_locked()
            try:
                items = await music_catalog.get_section_items(section)
            except Exception:
                items = []
            queue = [
                it for it in items
                if isinstance(it, dict) and it.get("id") and it.get("title")
            ]
            self._music_queue = queue
            self._music_pos = -1
            for idx, it in enumerate(queue):
                if str(it.get("id")) == track_id:
                    self._music_pos = idx
                    break
            client = await self._get_client()
            if client is None:
                return {"ok": False, "error": "yandex unavailable"}
            resolved = await self._resolve_by_id(client, track_id)
            if not resolved:
                return {"ok": False, "error": "track not found"}
            self._mode = "music"
            return await self._music_emit_track(resolved)

    async def next_track(self, reason: str = "eof", played_sec=None) -> Dict:
        reason = "skip" if str(reason or "").lower() == "skip" else "eof"
        async with self._lock:
            if not self._mode or not self._current:
                return {"ok": False, "stop": True}
            client = await self._get_client()
            if self._mode == "wave":
                if client is None:
                    await self._reset_locked()
                    return {"ok": False, "stop": True}
                return await self._wave_advance(client, reason, played_sec)
            # music
            cur = self._current
            if reason == "eof":
                cur["played_sec"] = self._played_seconds(cur, played_sec)
            if client is None:
                await self._reset_locked()
                return {"ok": False, "stop": True}
            return await self._music_advance_locked(client, cur, reason, played_sec)

    async def stop(self, played_sec=None) -> Dict:
        async with self._lock:
            if self._mode == "wave" and self._current:
                client = await self._get_client()
                if client is not None:
                    cur = self._current
                    played = self._played_seconds(cur, played_sec)
                    await self._feedback(
                        client, _FB_SKIP, self._session_id,
                        cur.get("numeric_id"), played, cur.get("batch_id"),
                    )
            if self._mode is not None:
                logger.bind(tag=TAG).info(f"local_music stopped (was {self._mode})")
            await self._reset_locked()
            return {"ok": True, "stop": True}


local_music = LocalMusicService()
