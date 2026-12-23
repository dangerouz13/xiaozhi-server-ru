import os
import re
import time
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

TAG = __name__
logger = setup_logging()

# Same pacing contract as music.py: AudioRateController owns the 60ms cadence,
# the producer only throttles itself when the lookahead queue is full.
LOOKAHEAD_PACKETS = 20

# Yandex "Моя волна" personal radio seed.
WAVE_SEED = "user:onyourwave"

try:
    from yandex_music import ClientAsync as YandexClientAsync
except Exception:
    YandexClientAsync = None


def _queue_depth(conn) -> int:
    """Pending packets in the rate controller (0 when absent, e.g. in tests)."""
    rc = getattr(conn, "audio_rate_controller", None)
    q = getattr(rc, "queue", None) if rc is not None else None
    return len(q) if q is not None else 0


class WaveSkill:
    """Voice-driven Yandex Music personal wave ("Моя волна").

    Tracks play one after another inside a rotor session; playback and skips
    are reported back through rotor feedback so recommendations improve.
    """

    def __init__(self):
        self.volume: int = 100
        self.playing: bool = False
        self._client = None
        self._token: str = self._load_ym_token()
        self._rate_guard = RateLimitCooldown()
        self._session_id: Optional[str] = None
        self._batch_id: Optional[str] = None
        self._seq: List = []
        self._played_ids: List[str] = []
        self._current: Optional[Dict] = None
        self._stream_task: Optional[asyncio.Task] = None
        self._stream_proc: Optional[asyncio.subprocess.Process] = None
        self._skip_request: bool = False
        self._volume_restart: bool = False
        self._dislike_pending: bool = False
        self._conn: Optional[object] = None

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

    async def _get_client(self):
        if not self._token or YandexClientAsync is None or self._rate_guard.limited:
            return None
        if self._client is None:
            try:
                client = YandexClientAsync(self._token)
                await client.init()
                self._client = client
            except Exception as exc:
                msg = repr(exc)
                if is_rate_limit_error(exc):
                    cooldown = self._rate_guard.mark()
                    logger.bind(tag=TAG).warning(
                        f"YandexWave init rate-limited, cooldown {cooldown:.0f}s: {msg}"
                    )
                else:
                    logger.bind(tag=TAG).warning(f"YandexWave init failed: {msg}")
                return None
        return self._client

    def _mark_rate_limited(self, exc) -> None:
        if is_rate_limit_error(exc):
            self._rate_guard.mark()

    async def _feedback(self, client, coro_name: str, *args, **kwargs):
        """Rotor feedback is best-effort: a failed call must never stop music."""
        try:
            await getattr(client, coro_name)(*args, **kwargs)
        except Exception as exc:
            self._mark_rate_limited(exc)
            logger.bind(tag=TAG).warning(f"YandexWave feedback {coro_name} failed: {repr(exc)}")

    def _conn_alive(self, conn) -> bool:
        """Живо ли WS-соединение (см. core.skills._common.conn_alive)."""
        return conn_alive(conn)

    async def stop_stream(self):
        self.playing = False
        self._skip_request = False
        self._volume_restart = False
        self._dislike_pending = False
        self._current = None
        self._session_id = None
        self._batch_id = None
        self._seq = []
        self._conn = None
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
            if not self._conn_alive(conn):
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
                    if not self._conn_alive(conn):
                        task.cancel()
                        return None
                    await sendAudio(conn, [silent_pkt])
                    if loop.time() > deadline:
                        return await task
        except asyncio.CancelledError:
            task.cancel()
            raise
        return task.result()

    async def _refill_sequence(self, max_retries: int = 5) -> bool:
        """Fetch the next batch of wave tracks; False when the wave is over.

        Retries on transient errors (429, network) with exponential backoff
        so a single rate-limit blip doesn't kill the whole session.
        """
        client = await self._get_client()
        if client is None or not self._session_id:
            return False
        for attempt in range(max_retries):
            try:
                res = await client.rotor_session_tracks(
                    self._session_id, queue=self._played_ids[-10:]
                )
                if res and res.sequence:
                    self._seq.extend(res.sequence)
                    if getattr(res, "batch_id", None):
                        self._batch_id = res.batch_id
                    return True
                # Empty sequence = wave genuinely exhausted
                return False
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._mark_rate_limited(exc)
                msg = repr(exc)
                is_transient = ("429" in msg or "too-many-requests" in msg
                               or "NetworkError" in msg or "Timeout" in msg)
                if is_transient and attempt < max_retries - 1:
                    delay = min(2 ** attempt * 2, 30)
                    logger.bind(tag=TAG).warning(
                        f"YandexWave batch fetch failed (attempt {attempt+1}/{max_retries}), "
                        f"retrying in {delay}s: {msg}"
                    )
                    await asyncio.sleep(delay)
                    continue
                logger.bind(tag=TAG).warning(f"YandexWave batch fetch failed: {msg}")
                return False
        return False

    def _track_title(self, track) -> str:
        try:
            artists = ", ".join(a.name for a in (track.artists or []) if a.name)
        except Exception:
            artists = ""
        return f"{artists} - {track.title}".strip(" -") or "трек"

    async def _next_track_with_url(self) -> Optional[Tuple[object, str, str]]:
        """Pop the next playable track; returns (track, title, direct_url)."""
        attempts = 0
        while attempts < 5:
            attempts += 1
            while self._seq:
                item = self._seq.pop(0)
                track = getattr(item, "track", None)
                if track is None or getattr(track, "id", None) is None:
                    continue
                title = self._track_title(track)
                url = await self._track_url(track)
                if not url:
                    logger.bind(tag=TAG).warning(
                        f"YandexWave: no playable url for '{title}', skipping"
                    )
                    continue
                return track, title, url
            if not await self._refill_sequence():
                return None
        return None

    async def _track_url(self, track) -> Optional[str]:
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
            self._mark_rate_limited(exc)
            logger.bind(tag=TAG).warning(f"YandexWave url error: {repr(exc)}")
        return None

    def _played_seconds(self) -> float:
        cur = self._current
        if not cur:
            return 0.0
        started = cur.get("play_started_mono")
        played = (time.monotonic() - started) if started else cur.get("played_before", 0.0)
        duration = cur.get("duration_sec")
        if duration:
            played = min(played, duration)
        return max(0.0, played)

    async def _worker(self, conn):
        try:
            await self._wait_for_tts_done(conn)
        except asyncio.CancelledError:
            return
        except Exception:
            await asyncio.sleep(3.0)

        if not self.playing:
            return
        if getattr(conn, "client_abort", False) or not self._conn_alive(conn):
            self.playing = False
            conn.music_skill_playing = False
            return

        client = await self._get_client()
        if client is None:
            self.playing = False
            if conn is not None:
                conn.music_skill_playing = False
                try:
                    await send_tts_message(conn, "stop", None)
                except Exception:
                    pass
            return

        sample_rate = int(getattr(conn, "sample_rate", 24000) or 24000)
        channels = 1
        frame_ms = 60
        samples_per_frame = int(sample_rate * frame_ms / 1000)
        bytes_per_frame = samples_per_frame * channels * 2

        try:
            encoder = opuslib_next.Encoder(
                sample_rate, channels, opuslib_next.APPLICATION_AUDIO
            )
        except Exception as exc:
            logger.bind(tag=TAG).warning(f"YandexWave encoder init failed: {repr(exc)}")
            self.playing = False
            conn.music_skill_playing = False
            try:
                await send_tts_message(conn, "stop", None)
            except Exception:
                pass
            return

        if hasattr(conn, "client_abort"):
            conn.client_abort = False
        conn.music_skill_playing = True
        silence_frame = b"\x00" * bytes_per_frame
        aborted = False

        await self._feedback(
            client, "rotor_session_feedback_radio_started",
            self._session_id, self._batch_id,
        )
        logger.bind(tag=TAG).info(f"YandexWave session started: {self._session_id}")

        try:
            while self.playing and not getattr(conn, "client_abort", False) and self._conn_alive(conn):
                resolved = await self._silence_while(conn, self._next_track_with_url())
                if getattr(conn, "client_abort", False) or not self._conn_alive(conn):
                    aborted = True
                    break
                if not resolved or not self.playing:
                    break
                track, title, url = resolved

                self._played_ids.append(track.track_id)
                self._current = {
                    "track_id": track.track_id,
                    "track_numeric_id": track.id,
                    "title": title,
                    "duration_sec": (track.duration_ms / 1000.0)
                    if getattr(track, "duration_ms", None)
                    else None,
                    "play_started_mono": None,
                    "played_before": 0.0,
                }
                await self._feedback(
                    client, "rotor_session_feedback_track_started",
                    self._session_id, track.id, self._batch_id,
                )

                # Громкость фиксируется на трек (а не на всю сессию), чтобы
                # смена громкости применялась со следующего трека.
                vol_factor = max(0.0, min(1.5, (self.volume / 100.0) ** 1.5))
                cmd = [
                    "ffmpeg",
                    "-loglevel", "error",
                    "-reconnect", "1",
                    "-reconnect_streamed", "1",
                    "-reconnect_delay_max", "5",
                    "-rw_timeout", "15000000",
                    "-i", url,
                    "-af", f"volume={vol_factor:.3f}",
                    "-f", "s16le",
                    "-ac", str(channels),
                    "-ar", str(sample_rate),
                    "pipe:1",
                ]
                try:
                    proc = await asyncio.create_subprocess_exec(
                        *cmd,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.DEVNULL,
                    )
                except Exception as exc:
                    logger.bind(tag=TAG).warning(f"YandexWave ffmpeg spawn failed: {repr(exc)}")
                    continue
                self._stream_proc = proc
                stop_reason = "running"
                stall_deadline = time.monotonic() + 45.0
                logger.bind(tag=TAG).info(f"YandexWave track started: '{title}'")
                # Заголовок трека на экран устройства (чистый display-канал,
                # без tts-start — в отличие от send_stt_message).
                try:
                    if self._conn_alive(conn):
                        await send_display_message(conn, title)
                except Exception:
                    pass

                try:
                    while self.playing and proc.stdout:
                        if getattr(conn, "client_abort", False):
                            aborted = True
                            stop_reason = "client_abort"
                            break
                        if not self._conn_alive(conn):
                            aborted = True
                            stop_reason = "conn_closed"
                            break
                        if getattr(conn, "stop_event", None) and conn.stop_event.is_set():
                            stop_reason = "stop_event"
                            break
                        if self._skip_request:
                            stop_reason = "skip"
                            break
                        if self._volume_restart:
                            # Смена громкости: обрываем трек без skip-фидбека,
                            # следующий пойдёт уже с новым vol_factor.
                            self._volume_restart = False
                            stop_reason = "volume"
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
                            stop_reason = "eof"
                            break
                        opus_pkt = encoder.encode(chunk, samples_per_frame)
                        await sendAudio(conn, [opus_pkt])
                        if is_silence:
                            if proc.returncode is not None:
                                stop_reason = "ffmpeg_exit"
                                break
                        elif self._current and self._current["play_started_mono"] is None:
                            self._current["play_started_mono"] = time.monotonic()
                            stall_deadline = time.monotonic() + 45.0
                        elif self._current:
                            stall_deadline = time.monotonic() + 45.0
                except asyncio.CancelledError:
                    stop_reason = "cancelled"
                except asyncio.IncompleteReadError:
                    stop_reason = "eof"
                except Exception as exc:
                    stop_reason = f"error:{repr(exc)}"
                    logger.bind(tag=TAG).warning(f"YandexWave stream error: {repr(exc)}")
                finally:
                    if proc.returncode is None:
                        try:
                            proc.terminate()
                            await asyncio.wait_for(proc.wait(), timeout=1.5)
                        except Exception:
                            pass
                    if self._stream_proc is proc:
                        self._stream_proc = None
                    played = self._played_seconds()
                    cur = self._current
                    logger.bind(tag=TAG).info(
                        f"YandexWave track stopped: '{title}' at {played:.1f}s ({stop_reason})"
                    )
                    if cur and stop_reason in ("skip", "cancelled", "client_abort", "stop_event", "conn_closed"):
                        # Skip feedback: anything cut short (user skip, dislike,
                        # abort, stop) teaches the wave what not to replay.
                        await self._feedback(
                            client, "rotor_session_feedback_skip",
                            self._session_id, cur["track_numeric_id"], played, self._batch_id,
                        )
                    elif cur:
                        await self._feedback(
                            client, "rotor_session_feedback_track_finished",
                            self._session_id, cur["track_numeric_id"], played, self._batch_id,
                        )
                    if stop_reason == "skip":
                        if self._dislike_pending:
                            try:
                                await client.users_dislikes_tracks_add(cur["track_id"])
                                logger.bind(tag=TAG).info(f"YandexWave disliked: '{title}'")
                            except Exception as exc:
                                self._mark_rate_limited(exc)
                            self._dislike_pending = False
                        self._skip_request = False
                    self._current = None
                    if stop_reason in ("client_abort", "stop_event", "cancelled", "conn_closed"):
                        aborted = stop_reason in ("client_abort", "conn_closed")
                        break
                    if not self.playing:
                        break
        finally:
            self.playing = False
            if conn is not None:
                conn.music_skill_playing = False
                try:
                    await send_tts_message(conn, "stop", None)
                except Exception as exc:
                    logger.bind(tag=TAG).warning(f"YandexWave TTS stop error: {repr(exc)}")
            logger.bind(tag=TAG).info(
                f"YandexWave stopped (aborted={aborted}, played={len(self._played_ids)})"
            )

    async def _start_wave(self, conn) -> str:
        client = await self._get_client()
        if client is None:
            if YandexClientAsync is None:
                return "Библиотека Яндекс Музыки не установлена."
            if not self._token:
                return "Не задан токен Яндекс Музыки."
            return "Яндекс Музыка сейчас недоступна, попробуй позже."
        try:
            session = await client.rotor_session_new(WAVE_SEED)
        except Exception as exc:
            self._mark_rate_limited(exc)
            logger.bind(tag=TAG).warning(f"YandexWave session create failed: {repr(exc)}")
            return "Не удалось запустить мою волну, попробуй позже."
        if session is None or getattr(session, "radio_session_id", None) is None:
            return "Не удалось запустить мою волну."

        # Stop conflicting streams (music/radio/story) so only the wave plays.
        try:
            from core.fast_skills_bridge import music_skill, radio_skill, story_skill
            if music_skill.playing:
                await music_skill.stop_stream(save_pause=False)
            if radio_skill.playing:
                await radio_skill.stop_stream()
            if story_skill.playing:
                await story_skill.stop_stream()
        except Exception:
            pass

        self._session_id = session.radio_session_id
        self._batch_id = getattr(session, "batch_id", None)
        self._seq = list(session.sequence or [])
        self._played_ids = []
        self._skip_request = False
        self._volume_restart = False
        self._dislike_pending = False
        self.playing = True
        self._conn = conn
        if conn is not None and getattr(conn, "loop", None) and not conn.loop.is_closed():
            self._stream_task = conn.loop.create_task(self._worker(conn))
        return "Включаю мою волну Яндекс Музыки."

    async def set_volume(self, vol: int, conn=None) -> None:
        self.volume = max(0, min(100, int(vol)))
        # Громкость фиксируется при старте ffmpeg на каждом треке: чтобы
        # применить её сразу, мягко завершаем текущий трек (без skip-фидбека
        # и дислайка) — волна продолжит следующим уже с новой громкостью.
        if self.playing and self._current:
            self._volume_restart = True

    async def handle(self, text: str, conn=None) -> Optional[str]:
        t = re.sub(r"\s+", " ", (text or "").lower().strip())
        # Device reconnect: the worker on the dead conn is a zombie (WS-close
        # never sets client_abort) and its playing=True made the fresh session
        # only hear «Моя волна уже играет». A new connection takes the skill over.
        if self.playing and conn is not None and self._conn is not conn:
            await self.stop_stream()
        # Recover playing state after reconnect: if stream task is alive,
        # the old worker is still feeding audio — treat as playing. Только
        # если поток реально на этом же живом соединении, иначе это зомби.
        if (
            not self.playing
            and self._stream_task
            and not self._stream_task.done()
            and self._conn is conn
            and conn_alive(conn)
        ):
            self.playing = True
        has_wave = bool(re.search(r"волн[ауые]", t))
        if not has_wave and not self.playing:
            return None

        if re.search(
            r"\b(стоп|выключи|останови|хватит|прекрати)\b.*волн[ауые]", t
        ):
            if self.playing:
                await self.stop_stream()
                return "Останавливаю мою волну."
            return None

        if self.playing and re.search(
            r"\b(пропусти|пропустить|скип|следующий трек|следующая песня|следующую)\b", t
        ):
            self._skip_request = True
            return "Пропускаю трек."

        if self.playing and re.search(r"\bне нравится\b", t):
            self._dislike_pending = True
            self._skip_request = True
            return "Больше не порекомендую этот трек."

        if self.playing and re.search(
            r"\b(мне нравится|нравится|добавь в нравится|добавь в любимое|лайк)\b", t
        ) and self._current:
            cur = self._current
            client = await self._get_client()
            if client is not None:
                try:
                    await client.users_likes_tracks_add(cur["track_id"])
                    return f"Добавил «{cur['title']}» в нравится."
                except Exception as exc:
                    self._mark_rate_limited(exc)
                    logger.bind(tag=TAG).warning(f"YandexWave like failed: {repr(exc)}")
            return "Не получилось добавить трек в нравится."

        # Start: wave word + play verb, or the bare phrase "моя волна".
        # ASR иногда теряет «включи» («я моя волну») или искажает глагол
        # («включ...»/«вруб...»), поэтому кроме глаголов допускаем короткую
        # фразу про волну без отрицания и без других действий.
        is_bare = bool(re.fullmatch(r"\s*(?:моя\s+волна|мою\s+волну)\s*[!.]?\s*", t))
        has_neg = bool(
            re.search(
                r"\bне\s+(?:включай|надо|хочу|хочется|ставить|врубай|запускай|играй)\b",
                t,
            )
        )
        has_play_verb = bool(
            re.search(
                r"\b(включ\w*|вкл\w*|вруб\w*|запуст\w*|постав\w*|играй\w*"
                r"|дава\w*|хочу|хочется|слуша\w*)\b",
                t,
            )
        )
        is_short_wave = (
            len(t.split()) <= 4
            and bool(re.search(r"\bмо[яю]|\bволн[ауые]", t))
            and not has_neg
        )
        if is_bare or (has_wave and not has_neg and (has_play_verb or is_short_wave)):
            if self.playing:
                return "Моя волна уже играет. Можно сказать «пропусти», «нравится» или «стоп»."
            return await self._start_wave(conn)

        return None
