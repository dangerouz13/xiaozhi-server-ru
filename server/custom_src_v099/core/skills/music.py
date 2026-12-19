import os
import re
import time
import random
import asyncio
from typing import List, Dict, Optional, Tuple
import opuslib_next
from config.logger import setup_logging
from core.handle.sendAudioHandle import (
    sendAudio,
    send_display_message,
    send_tts_message,
)
from core.skills._common import RateLimitCooldown, conn_alive, is_rate_limit_error
from core.skills import music_catalog

TAG = __name__
logger = setup_logging()

# Стоп-слова при поиске следующего трека по общему слову названия.
_SHARED_STOPWORDS = {
    "песня", "песни", "песню", "трек", "трека", "треки", "музыка", "музыку",
    "ремикс", "remix", "версия", "version", "feat", "official", "video",
    "audio", "live", "radio", "edit", "extended", "original", "prod", "dj",
    "микс", "mix", "кавер", "cover", "минус", "плюс", "караоке", "концерт",
    "soundtrack", "music", "song",
}

# Pacing is owned by AudioRateController (exact 60ms cadence per packet).
# A per-frame sleep(0.06) in the producer plus read/encode/send overhead ran
# slower than realtime, keeping the send queue at 0-1 packets so the device
# buffer drained every few seconds ("hiccups"). The producer now only
# throttles itself when the lookahead queue is full.
LOOKAHEAD_PACKETS = 20


def _queue_depth(conn) -> int:
    """Pending packets in the rate controller (0 when absent, e.g. in tests)."""
    rc = getattr(conn, "audio_rate_controller", None)
    q = getattr(rc, "queue", None) if rc is not None else None
    return len(q) if q is not None else 0


try:
    from yandex_music import ClientAsync as YandexClientAsync
except Exception:
    YandexClientAsync = None


class MusicSkill:
    def __init__(self, cache_dir: str = "/tmp/xz_music"):
        os.makedirs(cache_dir, exist_ok=True)
        self.cache_dir = cache_dir
        self.playlist: List[Dict[str, str]] = []
        self.index: int = 0
        self.volume: int = 100
        self.position_sec: float = 0.0
        self.playing: bool = False
        self.paused_track: Optional[Dict[str, str]] = None
        self.last_query: Optional[str] = None
        self._stream_task: Optional[asyncio.Task] = None
        self._stream_proc: Optional[asyncio.subprocess.Process] = None
        self._ym_client = None
        self._ym_token = self._load_ym_token()
        self._rate_guard = RateLimitCooldown()
        self._resolve_cache: Dict[str, Tuple[str, str]] = {}
        self._current_track_id: Optional[str] = None
        # Автопереход и меню: очередь выбранного раздела, позиция в ней и
        # множество уже игравших треков (id + нормализованные названия).
        self._menu_queue: List[Dict[str, str]] = []
        self._menu_pos: int = -1
        self._played_ids: set = set()
        self._played_titles: set = set()
        # Поколение потока: старый воркер после рестарта (смена громкости,
        # ручной запуск) не должен сбрасывать состояние нового.
        self._stream_gen: int = 0

    def _load_ym_token(self) -> str:
        env_tok = os.getenv("YANDEX_MUSIC_TOKEN", "").strip()
        if env_tok:
            return env_tok
        for cfg_path in (
            "/opt/xiaozhi-esp32-server/data/.config.yaml",
            "/root/xiaozhi-esp32-server/data/.config.yaml",
        ):
            if os.path.exists(cfg_path):
                try:
                    import yaml
                    with open(cfg_path, "r", encoding="utf-8") as f:
                        data = yaml.safe_load(f) or {}
                    tok = str(
                        data.get("yandex_music_token")
                        or (data.get("skills") or {}).get("yandex_music_token")
                        or ""
                    ).strip()
                    if tok:
                        return tok
                except Exception:
                    pass
        return ""

    async def _get_ym_client(self):
        if not self._ym_token or YandexClientAsync is None or self._rate_guard.limited:
            return None
        if self._ym_client is None:
            try:
                # on_schema_mismatch: API Яндекса отдаёт Genre без images —
                # библиотека 3.2.3 пишет WARNING на каждый genres(); это
                # безвредное расхождение модели, глушим его.
                try:
                    client = YandexClientAsync(
                        self._ym_token, on_schema_mismatch=lambda _m: None
                    )
                except TypeError:
                    client = YandexClientAsync(self._ym_token)
                await client.init()
                self._ym_client = client
            except Exception as exc:
                msg = repr(exc)
                if is_rate_limit_error(exc):
                    cooldown = self._rate_guard.mark()
                    logger.bind(tag=TAG).warning(
                        f"YandexMusic init rate-limited, cooldown {cooldown:.0f}s: {msg}"
                    )
                else:
                    logger.bind(tag=TAG).warning(f"YandexMusic init failed: {msg}")
                return None
        return self._ym_client

    async def _resolve_yandex_music(
        self, query: str, exclude_title: Optional[str] = None
    ) -> Optional[Tuple[str, str]]:
        if self._rate_guard.limited:
            return None
        client = await self._get_ym_client()
        if client is None:
            return None

        try:
            search_res = await client.search(query, type_="track")
            tracks = (
                search_res.tracks.results
                if search_res and search_res.tracks and search_res.tracks.results
                else []
            )
            if not tracks:
                return None

            norm_excl = (exclude_title or "").strip().lower()
            chosen = None
            for cand in tracks[:5]:
                c_artists = ", ".join(
                    a.name for a in (cand.artists or []) if getattr(a, "name", None)
                )
                c_title = (
                    f"{c_artists} - {cand.title}".strip(" -")
                    if cand.title
                    else query
                )
                if not norm_excl or c_title.strip().lower() != norm_excl:
                    chosen = (cand, c_title)
                    break
            if chosen is None:
                return None

            track, title = chosen
            download_info_list = await track.get_download_info_async()
            if not download_info_list:
                return None

            mp3_infos = [
                d for d in download_info_list if getattr(d, "codec", "") == "mp3"
            ]
            best = sorted(
                mp3_infos or download_info_list,
                key=lambda x: getattr(x, "bitrate_in_kbps", 0) or 0,
                reverse=True,
            )[0]
            direct_url = await best.get_direct_link_async()
            if direct_url and direct_url.startswith("http"):
                self._current_track_id = getattr(track, "id", None)
                logger.bind(tag=TAG).info(
                    f"MusicSkill [YandexMusic] '{query}' -> '{title}'"
                )
                return title, direct_url
        except Exception as exc:
            msg = repr(exc)
            if is_rate_limit_error(exc):
                cooldown = self._rate_guard.mark()
                logger.bind(tag=TAG).warning(
                    f"YandexMusic resolve rate-limited, cooldown {cooldown:.0f}s: {msg}"
                )
            else:
                logger.bind(tag=TAG).warning(f"YandexMusic resolve error: {msg}")
        return None

    async def _resolve_yt_dlp(
        self, query: str, exclude_title: Optional[str] = None
    ) -> Optional[Tuple[str, str]]:
        search_q = query.strip()
        try:
            proc = await asyncio.create_subprocess_exec(
                "yt-dlp",
                "--no-playlist",
                "-f", "bestaudio/best",
                "--print", "%(title)s\t%(url)s",
                "ytsearch3:" + search_q,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=20.0)
            if proc.returncode == 0 and stdout:
                norm_excl = (exclude_title or "").strip().lower()
                for line in stdout.decode("utf-8", errors="ignore").splitlines():
                    if "\t" in line:
                        title, url = line.split("\t", 1)
                        title, url = title.strip(), url.strip()
                        if url.startswith("http") and (
                            not norm_excl or (title or search_q).lower() != norm_excl
                        ):
                            self._current_track_id = None
                            logger.bind(tag=TAG).info(
                                f"MusicSkill [yt-dlp] '{search_q}' -> '{title}'"
                            )
                            return title or search_q, url
        except Exception as exc:
            logger.bind(tag=TAG).warning(f"yt-dlp resolve error: {repr(exc)}")
        return None

    async def _resolve_track(
        self,
        query: str,
        bypass_cache: bool = False,
        exclude_title: Optional[str] = None,
    ) -> Optional[Tuple[str, str]]:
        cache_key = re.sub(r"\s+", " ", query.lower().strip())
        if not bypass_cache and not exclude_title and cache_key in self._resolve_cache:
            return self._resolve_cache[cache_key]

        ym_track = await self._resolve_yandex_music(query, exclude_title=exclude_title)
        if ym_track:
            if not exclude_title:
                self._resolve_cache[cache_key] = ym_track
            return ym_track

        yt_track = await self._resolve_yt_dlp(query, exclude_title=exclude_title)
        if yt_track:
            if not exclude_title:
                self._resolve_cache[cache_key] = yt_track
            return yt_track

        return None

    def _track_title(self, track) -> str:
        """Название вида «Исполнитель - Трек».

        TrackShort (users_likes_tracks) не имеет artists/title — вызывающий
        код обязан передавать полный Track, здесь же только защита от None.
        """
        artists = ""
        try:
            artists = ", ".join(
                a.name for a in (getattr(track, "artists", None) or []) if getattr(a, "name", None)
            )
        except Exception:
            artists = ""
        title = getattr(track, "title", "") or ""
        return f"{artists} - {title}".strip(" -") or "трек"

    async def _track_url(self, track) -> Optional[str]:
        """Get the best-quality direct stream URL for a track object."""
        try:
            infos = await track.get_download_info_async()
            if not infos:
                return None
            mp3_infos = [d for d in infos if getattr(d, "codec", "") == "mp3"]
            best = sorted(
                mp3_infos or infos,
                key=lambda x: getattr(x, "bitrate_in_kbps", 0) or 0,
                reverse=True,
            )[0]
            url = await best.get_direct_link_async()
            if url and url.startswith("http"):
                return url
        except Exception as exc:
            msg = repr(exc)
            if is_rate_limit_error(exc):
                self._rate_guard.mark()
            logger.bind(tag=TAG).warning(f"MusicSkill track url error: {msg}")
        return None

    # --- Состояние автоперехода / меню --------------------------------------

    def _make_track(self, title: str, url: str) -> Dict[str, str]:
        track: Dict[str, str] = {"title": title, "url": url}
        tid = str(self._current_track_id or "").strip()
        if tid:
            track["id"] = tid
        return track

    def _mark_played(self, track: Dict[str, str]) -> None:
        tid = str(track.get("id") or "").strip()
        if tid:
            self._played_ids.add(tid)
        title = re.sub(r"\s+", " ", str(track.get("title") or "").lower().strip())
        if title:
            self._played_titles.add(title)
        # Не даём множествам расти бесконечно за долгоживущий процесс.
        if len(self._played_ids) > 512:
            self._played_ids = set(list(self._played_ids)[-256:])
        if len(self._played_titles) > 512:
            self._played_titles = set(list(self._played_titles)[-256:])

    def _reset_autoplay(self) -> None:
        self._menu_queue = []
        self._menu_pos = -1
        self._played_ids = set()
        self._played_titles = set()

    async def _resolve_by_id(self, track_id: str) -> Optional[Tuple[str, str]]:
        tid = str(track_id or "").strip()
        if not tid:
            return None
        client = await self._get_ym_client()
        if client is None:
            return None
        try:
            tracks = await client.tracks([tid])
            track = tracks[0] if tracks else None
            if track is None:
                return None
            title = self._track_title(track)
            url = await self._track_url(track)
            if not url:
                return None
            self._current_track_id = str(getattr(track, "id", "") or tid)
            logger.bind(tag=TAG).info(f"MusicSkill [id:{tid}] -> '{title}'")
            return title, url
        except Exception as exc:
            msg = repr(exc)
            if is_rate_limit_error(exc):
                self._rate_guard.mark()
            logger.bind(tag=TAG).warning(f"MusicSkill resolve by id error: {msg}")
        return None

    def _name_tokens(self, title: str) -> List[str]:
        """Токены названия (часть после « - »), без стоп-слов и коротких."""
        text = str(title or "")
        part = text.split(" - ", 1)[1] if " - " in text else text
        tokens = re.findall(r"[0-9a-zA-Zа-яёА-ЯЁ]+", part.lower())
        seen = []
        for tok in tokens:
            if len(tok) < 4 or tok in _SHARED_STOPWORDS or tok in seen:
                continue
            seen.append(tok)
        # Более длинные слова информативнее для поиска.
        seen.sort(key=len, reverse=True)
        return seen

    @staticmethod
    def _tokens_match(a: str, b: str) -> bool:
        if not a or not b:
            return False
        if a == b:
            return True
        k = min(len(a), len(b))
        need = 4 if k >= 5 else 3
        if k < need:
            return False
        return a[:need] == b[:need]

    async def _resolve_by_shared_word(self, current_title: str) -> Optional[Tuple[str, str]]:
        """Следующий трек с общим словом в названии (без similar/tracks_similar)."""
        tokens = self._name_tokens(current_title)
        if not tokens or self._rate_guard.limited:
            return None
        client = await self._get_ym_client()
        if client is None:
            return None
        current_id = str(self._current_track_id or "").strip()
        current_title_norm = re.sub(r"\s+", " ", str(current_title or "").lower().strip())
        for token in tokens[:3]:
            try:
                search_res = await client.search(token, type_="track")
                results = (
                    search_res.tracks.results
                    if search_res and search_res.tracks and search_res.tracks.results
                    else []
                )
            except Exception as exc:
                msg = repr(exc)
                if is_rate_limit_error(exc):
                    self._rate_guard.mark()
                logger.bind(tag=TAG).warning(
                    f"MusicSkill shared-word search '{token}' error: {msg}"
                )
                return None
            for cand in results[:15]:
                cid = str(getattr(cand, "id", "") or "").strip()
                if not cid or cid == current_id or cid in self._played_ids:
                    continue
                ctitle = self._track_title(cand)
                if not ctitle or ctitle == "трек":
                    continue
                ctitle_norm = re.sub(r"\s+", " ", ctitle.lower().strip())
                if ctitle_norm == current_title_norm or ctitle_norm in self._played_titles:
                    continue
                if not any(
                    self._tokens_match(token, ctok)
                    for ctok in self._name_tokens(ctitle)
                ):
                    continue
                url = await self._track_url(cand)
                if not url:
                    continue
                self._current_track_id = cid
                logger.bind(tag=TAG).info(
                    f"MusicSkill [shared-word:{token}] -> '{ctitle}'"
                )
                return ctitle, url
        return None

    async def _resolve_next_from_menu(self) -> Optional[Tuple[str, str]]:
        """Следующий непроигранный трек из очереди выбранного раздела меню."""
        if not self._menu_queue:
            return None
        start = self._menu_pos + 1 if self._menu_pos >= 0 else 0
        for idx in range(start, len(self._menu_queue)):
            item = self._menu_queue[idx]
            tid = str(item.get("id") or "").strip()
            if not tid or tid in self._played_ids:
                self._menu_pos = idx
                continue
            self._menu_pos = idx
            resolved = await self._resolve_by_id(tid)
            if resolved:
                return resolved
        return None

    async def _play_from_likes(
        self, conn, reply_prefix: str = "Из любимых"
    ) -> Optional[str]:
        resolved = await self._resolve_from_likes()
        if not resolved:
            return None
        title, url = resolved
        track = self._make_track(title, url)
        self._reset_autoplay()
        self.playlist.append(track)
        self.index = len(self.playlist) - 1
        return await self._start_track(
            conn, track, reply_prefix=reply_prefix, start_sec=0.0, wait_tts=True
        )

    async def _handle_service_command(self, text: str, conn=None) -> Optional[str]:
        """Служебная команда меню: __xz_music__:play:<section>|<track_id>."""
        rest = text[len(music_catalog.SERVICE_PREFIX):].strip()
        if not rest.startswith("play:"):
            return None
        payload = rest[len("play:"):].strip()
        section, sep, track_id = payload.partition("|")
        section = section.strip().lower()
        track_id = track_id.strip()
        if (
            not sep
            or not music_catalog.is_valid_section(section)
            or section in ("genres", "genre")
            or not re.match(r"^[0-9A-Za-z_-]{1,64}$", track_id)
        ):
            return None
        self._reset_autoplay()
        try:
            items = await music_catalog.get_section_items(section)
        except Exception:
            items = []
        queue = [
            it for it in items
            if isinstance(it, dict) and it.get("id") and it.get("title")
        ]
        self._menu_queue = queue
        for idx, it in enumerate(queue):
            if str(it.get("id")) == track_id:
                self._menu_pos = idx
                break
        resolved = await self._resolve_by_id(track_id)
        if not resolved:
            return "Не удалось включить выбранный трек."
        title, url = resolved
        track = self._make_track(title, url)
        self.playlist.append(track)
        self.index = len(self.playlist) - 1
        return await self._start_track(
            conn, track, reply_prefix="Включаю трек", start_sec=0.0, wait_tts=True
        )

    async def _resolve_from_likes(self, exclude_title: Optional[str] = None) -> Optional[Tuple[str, str]]:
        """Pick a random track from the user's 'likes' list.

        users_likes_tracks() возвращает TracksList (поле .tracks — список
        TrackShort), а не список треков: у TrackShort нет artists/title,
        полный трек лежит в .track либо догружается fetch_track_async().
        """
        client = await self._get_ym_client()
        if client is None:
            return None
        try:
            likes = await client.users_likes_tracks()
            shorts = list(getattr(likes, "tracks", None) or [])
            if not shorts:
                return None
            norm_excl = (exclude_title or "").strip().lower()
            random.shuffle(shorts)
            for short in shorts[:10]:
                track = getattr(short, "track", None)
                if track is None:
                    try:
                        track = await short.fetch_track_async()
                    except Exception as exc:
                        if is_rate_limit_error(exc):
                            self._rate_guard.mark()
                            logger.bind(tag=TAG).warning(
                                f"MusicSkill likes fetch rate-limited: {repr(exc)}"
                            )
                            return None
                        continue
                if track is None:
                    continue
                title = self._track_title(track)
                if norm_excl and title.lower() == norm_excl:
                    continue
                url = await self._track_url(track)
                if url:
                    self._current_track_id = getattr(track, "id", None)
                    logger.bind(tag=TAG).info(f"MusicSkill [likes] -> '{title}'")
                    return title, url
        except Exception as exc:
            msg = repr(exc)
            if is_rate_limit_error(exc):
                self._rate_guard.mark()
            logger.bind(tag=TAG).warning(f"MusicSkill likes resolve error: {msg}")
        return None

    async def _resolve_similar(self, exclude_title: Optional[str] = None) -> Optional[Tuple[str, str]]:
        """Find a track similar to the currently playing one."""
        if not self._current_track_id:
            return None
        client = await self._get_ym_client()
        if client is None:
            return None
        try:
            # ym>=3: tracks_similar(track_id) — ОДИН id, результат
            # SimilarTracks с полем .similar_tracks (раньше передавали список).
            similar = await client.tracks_similar(self._current_track_id)
            tracks = list(getattr(similar, "similar_tracks", None) or [])
            if not tracks:
                return None
            norm_excl = (exclude_title or "").strip().lower()
            for track in tracks[:10]:
                title = self._track_title(track)
                if norm_excl and title.lower() == norm_excl:
                    continue
                url = await self._track_url(track)
                if url:
                    self._current_track_id = getattr(track, "id", None)
                    logger.bind(tag=TAG).info(f"MusicSkill [similar] -> '{title}'")
                    return title, url
        except Exception as exc:
            msg = repr(exc)
            if is_rate_limit_error(exc):
                self._rate_guard.mark()
            logger.bind(tag=TAG).warning(f"MusicSkill similar resolve error: {msg}")
        return None

    async def stop_stream(self, save_pause: bool = False):
        was_playing = self.playing
        current_track = (
            self.playlist[self.index]
            if self.playlist and 0 <= self.index < len(self.playlist)
            else None
        )
        self.playing = False
        if save_pause and was_playing and current_track:
            self.paused_track = current_track
        elif not save_pause:
            self.paused_track = None

        if self._stream_proc and self._stream_proc.returncode is None:
            try:
                self._stream_proc.terminate()
                await asyncio.wait_for(self._stream_proc.wait(), timeout=2.0)
            except Exception:
                pass
        self._stream_proc = None

        if self._stream_task and not self._stream_task.done():
            self._stream_task.cancel()
        self._stream_task = None

    async def _wait_for_tts_done(self, conn, max_wait: float = 10.0):
        if conn is None or not getattr(conn, "tts", None):
            await asyncio.sleep(3.0)
            return
        deadline = asyncio.get_running_loop().time() + max_wait
        await asyncio.sleep(1.2)
        while asyncio.get_running_loop().time() < deadline:
            if getattr(conn, "client_abort", False):
                return
            if not conn_alive(conn):
                return
            if getattr(conn, "music_tts_pending", False):
                await asyncio.sleep(0.1)
                continue
            text_q = getattr(conn.tts, "tts_text_queue", None)
            audio_q = getattr(conn.tts, "tts_audio_queue", None)
            text_busy = bool(text_q is not None and not text_q.empty())
            audio_busy = bool(audio_q is not None and not audio_q.empty())
            if not text_busy and not audio_busy:
                break
            await asyncio.sleep(0.25)
        await asyncio.sleep(0.25)

    async def _silence_while(self, conn, coro, max_silence: float = 60.0):
        """Run coro while keeping the device in Speaking via silent opus frames."""
        if conn is None:
            return await coro
        task = asyncio.ensure_future(coro)
        try:
            sample_rate = int(getattr(conn, "sample_rate", 24000) or 24000)
            spf = int(sample_rate * 60 / 1000)
            encoder = opuslib_next.Encoder(
                sample_rate, 1, opuslib_next.APPLICATION_AUDIO
            )
            silent_pkt = encoder.encode(b"\x00" * (spf * 2), spf)
        except Exception:
            return await task
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max_silence
        try:
            while not task.done():
                try:
                    await asyncio.wait_for(asyncio.shield(task), timeout=0.06)
                except asyncio.TimeoutError:
                    if getattr(conn, "client_abort", False):
                        task.cancel()
                        return None
                    if not conn_alive(conn):
                        task.cancel()
                        return None
                    await sendAudio(conn, [silent_pkt])
                    if loop.time() > deadline:
                        return await task
        except asyncio.CancelledError:
            task.cancel()
            raise
        return task.result()

    async def _auto_next_on_eof(self, conn, current_track: Dict[str, str]):
        # Track eof: continue with the next track without ever letting the
        # device see a TTS stop (stop would drop it into Listening mid-music).
        # Silence is pumped while the next track is being resolved.
        # Priority: очередь раздела меню > общее слово названия > стоп.
        handed_off = False
        gen = self._stream_gen
        try:
            if getattr(conn, "client_abort", False):
                return
            self._mark_played(current_track)
            current_title = current_track.get("title", "")
            resolved = await self._silence_while(
                conn,
                self._resolve_next_from_menu(),
            )
            if not resolved and not getattr(conn, "client_abort", False):
                resolved = await self._silence_while(
                    conn,
                    self._resolve_by_shared_word(current_title),
                )
            if (
                resolved
                and not getattr(conn, "client_abort", False)
                and gen == self._stream_gen
            ):
                title, url = resolved
                track = self._make_track(title, url)
                self.playlist.append(track)
                self.index = len(self.playlist) - 1
                self.playing = True
                self.position_sec = 0.0
                if conn is not None and getattr(conn, "loop", None) and not conn.loop.is_closed():
                    self._stream_gen += 1
                    self._stream_task = conn.loop.create_task(
                        self._stream_worker(
                            conn,
                            track,
                            start_sec=0.0,
                            wait_tts=False,
                            gen=self._stream_gen,
                        )
                    )
                    handed_off = True
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.bind(tag=TAG).warning(f"Music auto-next error: {repr(exc)}")
        finally:
            if not handed_off and conn is not None and gen == self._stream_gen:
                # No continuation: release the music flag and let device listen.
                self.playing = False
                conn.music_skill_playing = False
                try:
                    await send_tts_message(conn, "stop", None)
                except Exception:
                    pass

    async def _stream_worker(
        self,
        conn,
        track: Dict[str, str],
        start_sec: float = 0.0,
        wait_tts: bool = True,
        gen: Optional[int] = None,
    ):
        if wait_tts:
            try:
                await self._wait_for_tts_done(conn)
            except asyncio.CancelledError:
                return
            except Exception:
                await asyncio.sleep(3.0)

        if not self.playing or getattr(conn, "client_abort", False):
            return

        sample_rate = int(getattr(conn, "sample_rate", 24000) or 24000)
        channels = 1
        frame_ms = 60
        samples_per_frame = int(sample_rate * frame_ms / 1000)
        bytes_per_frame = samples_per_frame * channels * 2
        vol_factor = max(0.0, min(1.5, (self.volume / 100.0) ** 1.5))

        try:
            encoder = opuslib_next.Encoder(
                sample_rate, channels, opuslib_next.APPLICATION_AUDIO
            )
        except Exception as exc:
            logger.bind(tag=TAG).warning(f"Opus encoder init failed: {repr(exc)}")
            return

        if hasattr(conn, "client_abort"):
            conn.client_abort = False

        cmd = [
            "ffmpeg",
            "-loglevel", "error",
            "-reconnect", "1",
            "-reconnect_streamed", "1",
            "-reconnect_delay_max", "5",
            "-rw_timeout", "15000000",
        ]
        if start_sec > 0.2:
            cmd += ["-ss", f"{start_sec:.2f}"]
        cmd += [
            "-i", track["url"],
            "-af", f"volume={vol_factor:.3f}",
            "-f", "s16le",
            "-ac", str(channels),
            "-ar", str(sample_rate),
            "pipe:1",
        ]

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        self._stream_proc = proc
        aborted_by_user = False
        stop_reason = "running"
        base_pos = start_sec
        # Music clock starts on the first real frame, not at spawn:
        # silence frames pumped during intro/connect are not music time.
        music_clock_started = False
        started_mono = time.monotonic()
        silence_frame = b"\x00" * bytes_per_frame
        # Gaps in the audio stream make the firmware drain its playback
        # queue and auto-switch Speaking -> Listening (mic opens during
        # music). Never let the stream stall: send a silent opus frame
        # whenever ffmpeg is slow (intro overlap, connect, buffering).
        stall_deadline = time.monotonic() + 45.0
        logger.bind(tag=TAG).info(
            f"Music stream started: '{track['title']}' at {start_sec:.1f}s (sr={sample_rate}, vol={self.volume}%)"
        )

        if conn is not None:
            conn.music_skill_playing = True
            # Название трека на экран устройства (display-канал без tts-start).
            try:
                await send_display_message(conn, str(track["title"]))
            except Exception:
                pass

        try:
            while self.playing and proc.stdout:
                if getattr(conn, "client_abort", False):
                    aborted_by_user = True
                    stop_reason = "client_abort"
                    break
                if not conn_alive(conn):
                    stop_reason = "conn_closed"
                    break
                if getattr(conn, "stop_event", None) and conn.stop_event.is_set():
                    stop_reason = "stop_event"
                    break
                if _queue_depth(conn) >= LOOKAHEAD_PACKETS:
                    await asyncio.sleep(0.02)
                    continue
                try:
                    chunk = await asyncio.wait_for(
                        proc.stdout.readexactly(bytes_per_frame), timeout=0.09
                    )
                    is_silence = False
                except asyncio.TimeoutError:
                    if proc.returncode is not None:
                        stop_reason = "ffmpeg_exit"
                        break
                    if time.monotonic() > stall_deadline:
                        stop_reason = "stall_timeout"
                        break
                    chunk = silence_frame
                    is_silence = True
                if not chunk or len(chunk) < bytes_per_frame:
                    stop_reason = "short_read"
                    break
                opus_pkt = encoder.encode(chunk, samples_per_frame)
                await sendAudio(conn, [opus_pkt])
                if is_silence:
                    if proc.returncode is not None:
                        # ffmpeg died while we were pumping silence
                        stop_reason = "ffmpeg_exit"
                        break
                else:
                    if not music_clock_started:
                        music_clock_started = True
                        started_mono = time.monotonic()
                    self.position_sec = base_pos + (
                        time.monotonic() - started_mono
                    )
                    stall_deadline = time.monotonic() + 45.0
            else:
                if not self.playing:
                    stop_reason = "playing_false"
        except asyncio.CancelledError:
            stop_reason = "cancelled"
        except asyncio.IncompleteReadError:
            stop_reason = "eof"
        except Exception as exc:
            stop_reason = f"error:{repr(exc)}"
            logger.bind(tag=TAG).warning(f"Music stream error: {repr(exc)}")
        finally:
            played_sec = max(0.0, self.position_sec)
            rc = proc.returncode
            if rc is None:
                try:
                    proc.terminate()
                    await asyncio.wait_for(proc.wait(), timeout=1.5)
                    rc = proc.returncode
                except Exception:
                    pass
            if self._stream_proc is proc:
                self._stream_proc = None
            # Поколение сменилось = поток уже перезапущен (смена громкости,
            # ручной запуск): новый воркер владеет устройством, старый не
            # должен слать TTS «stop» и сбрасывать playing/флаги.
            is_current = gen is None or gen == self._stream_gen
            handoff = (
                is_current
                and stop_reason == "eof"
                and self.playing
                and conn is not None
                and getattr(conn, "loop", None) is not None
                and not conn.loop.is_closed()
            )
            if conn is not None and is_current:
                if handoff:
                    # Keep the music flag set and do NOT send stop:
                    # _auto_next_on_eof pumps silence until the next
                    # track's stream takes over, so the device stays
                    # in Speaking instead of dropping to Listening.
                    pass
                else:
                    conn.music_skill_playing = False
                    try:
                        await send_tts_message(conn, "stop", None)
                    except Exception as exc:
                        logger.bind(tag=TAG).warning(
                            f"Music TTS stop error: {repr(exc)}"
                        )
            logger.bind(tag=TAG).info(
                f"Music stream stopped: '{track['title']}' at {played_sec:.1f}s "
                f"(aborted={aborted_by_user}, reason={stop_reason}, rc={rc})"
            )
            if not is_current:
                return
            if aborted_by_user:
                self.playing = False
                self.paused_track = track
            elif stop_reason in ("conn_closed",):
                self.playing = False
                self.paused_track = None
            elif stop_reason == "eof" and self.playing:
                self.playing = False
                if handoff:
                    self._stream_task = conn.loop.create_task(
                        self._auto_next_on_eof(conn, current_track=track)
                    )
            elif self._stream_proc is None and not self.playing:
                self.paused_track = None

    async def _start_track(
        self,
        conn,
        track: Dict[str, str],
        reply_prefix: str = "Включаю трек",
        start_sec: float = 0.0,
        wait_tts: bool = True,
    ) -> str:
        self._stream_gen += 1
        gen = self._stream_gen
        await self.stop_stream(save_pause=False)
        # Only one stream can own the device at a time.
        try:
            from core.fast_skills_bridge import wave_skill, story_skill
            if wave_skill.playing:
                await wave_skill.stop_stream()
            if story_skill.playing:
                await story_skill.stop_stream()
        except Exception:
            pass
        self.playing = True
        self.paused_track = None
        self._mark_played(track)
        self.position_sec = max(0.0, start_sec)
        if conn is not None and getattr(conn, "loop", None) and not conn.loop.is_closed():
            self._stream_task = conn.loop.create_task(
                self._stream_worker(
                    conn, track, start_sec=self.position_sec, wait_tts=wait_tts, gen=gen
                )
            )
        return f"{reply_prefix}: {track['title']}."

    async def set_volume(self, vol: int, conn=None) -> None:
        """Меняет громкость, в том числе для уже играющего потока.

        vol_factor фиксируется в момент старта ffmpeg, поэтому одного
        изменения self.volume мало: перезапускаем поток с текущей позиции.
        """
        self.volume = max(0, min(100, int(vol)))
        if not self.playing or conn is None:
            return
        track = (
            self.playlist[self.index]
            if self.playlist and 0 <= self.index < len(self.playlist)
            else self.paused_track
        )
        if not track:
            return
        await self._start_track(
            conn,
            track,
            reply_prefix="Громкость",
            start_sec=self.position_sec,
            wait_tts=False,
        )

    async def resume_if_paused(self, conn, wait_tts: bool = True) -> Optional[str]:
        if self.playing:
            return None
        target = self.paused_track or (
            self.playlist[self.index]
            if self.playlist and 0 <= self.index < len(self.playlist)
            else None
        )
        if not target:
            return None
        return await self._start_track(
            conn,
            target,
            reply_prefix="Продолжаю",
            start_sec=self.position_sec,
            wait_tts=wait_tts,
        )

    def _clean_query(self, raw: str) -> Optional[str]:
        q = raw.strip(" ?!.,")
        q = re.sub(
            r"^(?:какую-нибудь|какую нибудь|какое-нибудь|что-нибудь|любую|хорошую|интересную|красивую|новую|другую|мне)\s+",
            "",
            q,
            flags=re.I,
        )
        # «в интернете / в сети / на ютубе / в яндексе» — убираем в любой позиции.
        q = re.sub(
            r"\s*(?:на\s+ютуб(?:е|а)?(?:\s+музыке)?|в\s+ютуб(?:е|а)?(?:\s+музыке)?"
            r"|в\s+яндекс(?:е|а)?(?:\s+музыке)?|на\s+яндекс(?:е|а)?(?:\s+музыке)?"
            r"|в\s+интернете|из\s+интернета|в\s+сети|из\s+сети)\s*",
            " ",
            q,
            flags=re.I,
        )
        q = re.sub(r"\s+", " ", q).strip(" ?!.,")
        if not q:
            return None
        low = q.lower()
        generic = {
            "музыку", "музыка", "песню", "песня", "трек", "треки", "песни",
            "интересную музыку", "любимую музыку", "любимую песню",
            "любимый трек", "мою любимую музыку", "мою любимую песню",
            "мою музыку", "мои любимые", "мою любимую", "мои любимые треки",
            "любимые треки", "любимые песни", "любимые", "любимую",
            "какую-нибудь", "какую нибудь", "что-нибудь", "из любимых",
            "из моих", "из моих любимых", "мне",
        }
        if low in generic:
            return None
        if re.fullmatch(
            r"(?:мою\s+|мои\s+)?любим(?:ую|ый|ые|ых)?"
            r"(?:\s+(?:музыку|песню|трек|треки|песни))?",
            low,
        ):
            return None
        if re.fullmatch(
            r"(?:какую(?:-|\s)?нибудь|любую|что(?:-|\s)?нибудь)"
            r"\s+(?:музыку|песню|трек)",
            low,
        ):
            return None
        return q

    def _extract_query(self, text: str) -> Optional[str]:
        patterns = [
            r"(?:включи|поставь|запусти|вруби)\s+(?:мне\s+|пожалуйста\s+)?"
            r"(?:какую(?:-|\s)?нибудь\s+|какое(?:-|\s)?нибудь\s+|что(?:-|\s)?нибудь\s+"
            r"|новую\s+|другую\s+)?(?:песню|песня|трек|музыку|музыка)\s+(.+)",
            r"(?:включи|поставь|запусти|вруби)\s+(?:мне\s+|пожалуйста\s+)?"
            r"(.+?)\s+(?:музыку|музыка|песню|песня|трек)",
            r"^(?:песня|песню|трек|музыка|музыку)\s+(.+)",
        ]
        for pat in patterns:
            m = re.search(pat, text)
            if m:
                cleaned = self._clean_query(m.group(1))
                if cleaned:
                    return cleaned
        return None

    def _is_bare_music_intent(self, text: str) -> bool:
        t = re.sub(r"[,!?.]+", " ", text.lower())
        t = re.sub(r"\s+", " ", t).strip()
        m = re.match(
            r"^(?:давай\s+|ну\s+)?(?:включи|поставь|запусти|вруби|включай|запускай)\b"
            r"(?:\s+(?:мне|пожалуйста|же)\b)*(.*)$",
            t,
        )
        if not m:
            return False
        rest = m.group(1).strip()
        rest = re.sub(
            r"\b(?:какую(?:-|\s)?нибудь|какое(?:-|\s)?нибудь|какой(?:-|\s)?нибудь"
            r"|что(?:-|\s)?нибудь|любую|интересную|хорошую|новую|мою|мои|моих"
            r"|любимую|любимые|любимый|из)\b",
            " ",
            rest,
        )
        rest = re.sub(r"\s+", " ", rest).strip(" ?!.,")
        return rest in (
            "музыку", "музыка", "песню", "песня", "трек", "треки", "песни", "мелодию",
        )

    async def handle(self, text: str, conn=None) -> Optional[str]:
        raw = str(text or "").strip()
        # Служебная команда меню «Музыка»: запуск выбранного трека по id.
        if raw.startswith(music_catalog.SERVICE_PREFIX):
            return await self._handle_service_command(raw, conn)

        t = re.sub(r"\s+", " ", raw.lower())

        # Поиск в интернете/на устройстве («найди …», «поищи …») — не наш интент.
        if re.search(r"\b(?:найди|поищи)\b", t):
            return None
        # Нормализуем «в сети» → «в интернете» (чистится в _clean_query).
        t = re.sub(r"\bв\s+сети\b", "в интернете", t)

        # "волна" phrases belong to WaveSkill, not to generic track search.
        if re.search(r"волн[ауые]", t):
            return None

        # Фразы новостей («читай дальше», «ещё новости», «сводка») — не наши:
        # иначе «дальше» ниже перехватывалось как «следующий трек» и NewsSkill
        # (он в роутинге после музыки) не получал продолжение выпуска.
        if re.search(r"новост|сводк|дайджест", t):
            return None

        if any(
            w in t
            for w in (
                "стоп музыка",
                "выключи музыку",
                "хватит музыку",
                "останови музыку",
                "стоп трек",
                "выключи трек",
            )
        ):
            await self.stop_stream(save_pause=False)
            self.position_sec = 0.0
            return "Останавливаю воспроизведение музыки."

        if any(
            w in t
            for w in (
                "продолжи музыку",
                "продолжи песню",
                "продолжи трек",
                "продолжим музыку",
                "продолжи",
                "играй дальше",
            )
        ):
            resumed = await self.resume_if_paused(conn, wait_tts=True)
            if resumed:
                return resumed
            if self.last_query:
                q = self.last_query
            else:
                return "Нет трека на паузе для продолжения."
        else:
            q = None

        next_explicit = (
            "следующий трек",
            "следующая песня",
            "следующую песню",
            "некст",
        )
        # «дальше»/«следующий» — слишком общие слова: считаем командой
        # переключения только когда музыка реально играет.
        next_loose = ("дальше", "следующий")
        if not q and (
            any(w in t for w in next_explicit)
            or (self.playing and any(w in t for w in next_loose))
        ):
            if self._menu_queue:
                resolved = await self._resolve_next_from_menu()
                if resolved:
                    title, url = resolved
                    track = self._make_track(title, url)
                    self.playlist.append(track)
                    self.index = len(self.playlist) - 1
                    return await self._start_track(
                        conn,
                        track,
                        reply_prefix="Следующий трек",
                        start_sec=0.0,
                        wait_tts=True,
                    )
                return "Треки в выбранном разделе закончились."
            if self.playlist:
                self.index = (self.index + 1) % len(self.playlist)
                return await self._start_track(
                    conn,
                    self.playlist[self.index],
                    reply_prefix="Следующий трек",
                    start_sec=0.0,
                    wait_tts=True,
                )
            base = self.last_query or "популярная музыка"
            current_title = (
                self.playlist[self.index].get("title")
                if self.playlist and 0 <= self.index < len(self.playlist)
                else None
            )
            resolved = await self._resolve_track(
                base, bypass_cache=True, exclude_title=current_title
            )
            if resolved:
                title, url = resolved
                track = self._make_track(title, url)
                self.playlist.append(track)
                self.index = len(self.playlist) - 1
                return await self._start_track(
                    conn, track, reply_prefix="Следующий трек", start_sec=0.0, wait_tts=True
                )

        if not q and any(
            w in t
            for w in (
                "предыдущий трек",
                "предыдущая песня",
                "предыдущую песню",
                "назад",
            )
        ) and self.playlist:
            self.index = (self.index - 1) % len(self.playlist)
            return await self._start_track(
                conn,
                self.playlist[self.index],
                reply_prefix="Предыдущий трек",
                start_sec=0.0,
                wait_tts=True,
            )

        if not q:
            q = self._extract_query(t)

        if not q and re.search(r"(любим|из моих)", t):
            played = await self._play_from_likes(conn)
            return played or "Не удалось найти любимые треки."

        if not q and self._is_bare_music_intent(t):
            played = await self._play_from_likes(conn)
            return played or "Не удалось найти любимые треки."

        if not q and t in (
            "включай",
            "включи",
            "запускай",
            "запусти",
            "поставь",
            "давай включай",
        ):
            q = self.last_query

        if q:
            self._reset_autoplay()
            self.last_query = q
            resolved = await self._resolve_track(q)
            if resolved:
                title, url = resolved
                track = self._make_track(title, url)
                self.playlist.append(track)
                self.index = len(self.playlist) - 1
                return await self._start_track(
                    conn, track, reply_prefix="Включаю трек", start_sec=0.0, wait_tts=True
                )
            return f"Не удалось найти трек «{q}»."

        return None
