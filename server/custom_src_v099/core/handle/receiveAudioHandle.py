import time
import json
import asyncio
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from core.connection import ConnectionHandler
from core.utils.util import audio_to_conn_data
from core.handle.abortHandle import handleAbortMessage
from core.handle.intentHandler import handle_user_intent
from core.utils.output_counter import check_device_output_limit
from core.handle.sendAudioHandle import send_stt_message, send_tts_message, SentenceType
from core.fast_skills_bridge import any_music_skill_playing

TAG = __name__


async def handleAudioMessage(conn: "ConnectionHandler", pcm_frame):
    # 当前片段是否有人说话
    have_voice = conn.vad.is_vad(conn, pcm_frame)
    # 如果设备刚刚被唤醒，短暂忽略VAD检测
    if hasattr(conn, "just_woken_up") and conn.just_woken_up:
        have_voice = False
        # 设置一个短暂延迟后恢复VAD检测
        if not hasattr(conn, "vad_resume_task") or conn.vad_resume_task.done():
            conn.vad_resume_task = asyncio.create_task(resume_vad_detection(conn))
        return
    # 服务端AEC功能需要实时触发打断
    if conn.client_aec and have_voice:
        if conn.client_is_speaking and conn.client_listen_mode != "manual":
            await handleAbortMessage(conn)
    # 设备长时间空闲检测，用于say goodbye
    await no_voice_close_connect(conn, have_voice)
    # 接收音频
    await conn.asr.receive_audio(conn, pcm_frame, have_voice)


async def resume_vad_detection(conn: "ConnectionHandler"):
    # 等待2秒后恢复VAD检测
    await asyncio.sleep(2)
    conn.just_woken_up = False


async def startToChat(conn: "ConnectionHandler", text, speaker=None):
    """speaker: 本轮声纹身份快照，随调用链传递。"""
    # 检查输入是否是JSON格式（包含说话人信息）
    speaker_name = None
    actual_text = text

    try:
        # 尝试解析JSON格式的输入
        if text.strip().startswith("{") and text.strip().endswith("}"):
            data = json.loads(text)
            if "speaker" in data and "content" in data:
                speaker_name = data["speaker"]
                actual_content = data["content"]
                conn.logger.bind(tag=TAG).info(f"解析到说话人信息: {speaker_name}")

                # 仅在该说话人首次出现时保留 {"speaker":...} JSON，让模型自然称呼一次；
                # 后续轮降为纯文本，避免每轮重复出现名字诱导模型反复称呼
                if speaker_name not in conn.introduced_speakers:
                    conn.introduced_speakers.add(speaker_name)
                    actual_text = text
                else:
                    actual_text = actual_content
            elif "content" in data:
                # FunASR 等返回 {"content","language","emotion"}：只把识别正文交给 LLM，
                # 否则整段 JSON 会进入对话历史
                actual_text = data["content"]
    except (json.JSONDecodeError, KeyError):
        # 如果解析失败，继续使用原始文本
        pass

    # 说话人名供提示词注入；声纹身份走 speaker 快照，不挂连接
    conn.current_speaker = speaker_name

    if conn.need_bind:
        await check_bind_device(conn)
        return

    # 如果当日的输出字数大于限定的字数
    if conn.max_output_size > 0:
        if check_device_output_limit(
            conn.headers.get("device-id"), conn.max_output_size
        ):
            await max_out_size(conn)
            return

    # manual 模式下不打断正在播放的内容
    if conn.client_is_speaking and conn.client_listen_mode != "manual":
        await handleAbortMessage(conn)

    # 首先进行意图分析，使用实际文本内容
    intent_handled = await handle_user_intent(conn, actual_text, speaker=speaker)

    if intent_handled:
        # 如果意图已被处理，不再进行聊天
        return

    # 意图未被处理，继续常规聊天流程，使用实际文本内容
    await send_stt_message(conn, actual_text)

    # 准备开始新会话
    conn.client_abort = False

    conn.executor.submit(conn.chat, actual_text, depth=0, speaker=speaker)


async def _speak_farewell_direct(
    conn: "ConnectionHandler", phrase: str, user_query: str = ""
) -> bool:
    """Произнести настроенную фразу прощания из готового аудиофайла, без LLM.

    Файл кэшируется в data/tts_cache/farewell по ключу (фраза, голос):
    TTS вызывается один раз, повторные прощания идут мгновенно, а при смене
    фразы/голоса создаётся новый файл. Если файла ещё нет или TTS недоступен —
    откатываемся к прежней очереди живого синтеза.
    """
    phrase = " ".join(str(phrase or "").split())
    if not phrase or getattr(conn, "tts", None) is None:
        return False
    display_phrase = phrase
    try:
        from core.providers.tts.ru_normalizer import strip_stress_marks

        display_phrase = strip_stress_marks(phrase)
    except Exception:
        pass
    try:
        import uuid
        from core.providers.tts.dto.dto import ContentType, TTSMessageDTO
        from core.utils.dialogue import Message

        voice = (
            getattr(conn, "farewell_voice", None)
            or getattr(conn.tts, "speaker", None)
            or ""
        )
        rate = getattr(conn, "farewell_rate", None)
        if rate is None:
            rate = getattr(conn.tts, "rate", 1.0)
        express = getattr(conn, "farewell_express", None)
        if express is None:
            express = getattr(conn.tts, "expressiveness", 1.0)
        wav_path = None
        try:
            from core import tts_cache

            wav_path = await tts_cache.ensure_farewell_cached(
                phrase, voice, tts_cache.resolve_tera_tts_url(conn.config),
                rate=rate, expressiveness=express,
            )
        except Exception as exc:
            try:
                conn.logger.bind(tag=TAG).warning(
                    f"farewell cache unavailable, use live TTS: {exc!r}"
                )
            except Exception:
                pass
            wav_path = None

        # Новая sentence_id сбрасывает старый аудио-флоу-контроллер и
        # гарантирует, что сообщения не отфильтруются как чужая сессия.
        sentence_id = str(uuid.uuid4().hex)
        conn.sentence_id = sentence_id
        conn.client_abort = False
        try:
            if user_query:
                conn.dialogue.put(Message(role="user", content=user_query))
            conn.dialogue.put(Message(role="assistant", content=display_phrase))
        except Exception:
            pass
        conn.tts.store_tts_text(sentence_id, display_phrase)

        # Устройство начинает принимать аудио только в состоянии Speaking:
        # tts start переводит его туда (раньше прощание уходило без start).
        await send_tts_message(conn, "start")
        conn.client_is_speaking = True

        if wav_path:
            audio_packets = await audio_to_conn_data(conn, wav_path)
            if audio_packets:
                conn.tts.tts_audio_queue.put(
                    (SentenceType.FIRST, audio_packets, display_phrase, sentence_id)
                )
                conn.tts.tts_audio_queue.put(
                    (SentenceType.LAST, [], None, sentence_id)
                )
                return True

        # Fallback: живой синтез через штатную очередь текстов.
        conn.tts.tts_text_queue.put(
            TTSMessageDTO(
                sentence_id=sentence_id,
                sentence_type=SentenceType.FIRST,
                content_type=ContentType.ACTION,
            )
        )
        conn.tts.tts_text_queue.put(
            TTSMessageDTO(
                sentence_id=sentence_id,
                sentence_type=SentenceType.MIDDLE,
                content_type=ContentType.TEXT,
                content_detail=phrase,
            )
        )
        conn.tts.tts_text_queue.put(
            TTSMessageDTO(
                sentence_id=sentence_id,
                sentence_type=SentenceType.LAST,
                content_type=ContentType.ACTION,
            )
        )
        return True
    except Exception as exc:
        try:
            conn.logger.bind(tag=TAG).warning(f"direct farewell failed: {exc!r}")
        except Exception:
            pass
        return False


async def no_voice_close_connect(conn: "ConnectionHandler", have_voice):
    if have_voice:
        conn.last_activity_time = time.time() * 1000
        return
    # 只有在已经初始化过时间戳的情况下才进行超时检查
    if conn.last_activity_time > 0.0:
        if any_music_skill_playing():
            if not getattr(conn, "_no_voice_suppressed_logged", False):
                conn.logger.bind(tag=TAG).info(
                    "no_voice_close_connect suppressed: music skill is playing"
                )
                conn._no_voice_suppressed_logged = True
            return
        conn._no_voice_suppressed_logged = False
        no_voice_time = time.time() * 1000 - conn.last_activity_time
        close_connection_no_voice_time = int(
            conn.config.get("close_connection_no_voice_time", 120)
        )
        if (
            not conn.close_after_chat
            and no_voice_time > 1000 * close_connection_no_voice_time
        ):
            conn.close_after_chat = True
            conn.client_abort = False
            end_prompt = conn.config.get("end_prompt", {})
            if end_prompt and end_prompt.get("enable", True) is False:
                conn.logger.bind(tag=TAG).info("结束对话，无需发送结束提示语")
                await conn.close()
                return
            # Настроена конкретная фраза прощания (админка) — произносим её
            # напрямую через TTS, без LLM: коротко и без утечки JSON tool-call.
            farewell_phrase = (
                getattr(conn, "farewell_phrase", None)
                or (end_prompt.get("phrase") if isinstance(end_prompt, dict) else "")
                or ""
            )
            if farewell_phrase and await _speak_farewell_direct(conn, farewell_phrase):
                conn.logger.bind(tag=TAG).info(
                    f"Прощание произнесено напрямую: {farewell_phrase}"
                )
                return
            prompt = end_prompt.get("prompt")
            if not prompt:
                prompt = "请你以```时间过得真快```未来头，用富有感情、依依不舍的话来结束这场对话吧。！"
            await startToChat(conn, prompt)


async def max_out_size(conn: "ConnectionHandler"):
    # 播放超出最大输出字数的提示
    conn.client_abort = False
    text = "不好意思，我现在有点事情要忙，明天这个时候我们再聊，约好了哦！明天不见不散，拜拜！"
    await send_stt_message(conn, text)
    if not await _ensure_tts(conn):
        return

    file_path = "config/assets/max_output_size.wav"
    audio_packets = await audio_to_conn_data(conn, file_path)
    conn.tts.tts_audio_queue.put((SentenceType.LAST, audio_packets, text))
    conn.close_after_chat = True


async def _ensure_tts(conn):
    """Ensure TTS is initialized before use, with fallback to DefaultTTS."""
    if conn.tts is None:
        try:
            from core.utils.modules_initialize import initialize_tts
            conn.tts = initialize_tts(conn.config)
        except Exception as e:
            conn.logger.bind(tag=TAG).warning(f"Primary TTS init failed ({e}), falling back to DefaultTTS")
            try:
                from core.providers.tts.default import DefaultTTS
                conn.tts = DefaultTTS(conn.config, delete_audio_file=True)
            except Exception as e2:
                conn.logger.bind(tag=TAG).error(f"Failed to initialize TTS (both primary and default): {e2}")
                return False
        try:
            await conn.tts.open_audio_channels(conn)
            conn.logger.bind(tag=TAG).info("TTS dynamically initialized for bind prompt")
        except Exception as e:
            conn.logger.bind(tag=TAG).error(f"Failed to open TTS audio channels: {e}")
            return False
    return True


async def check_bind_device(conn: "ConnectionHandler"):
    if conn.bind_code:
        # 确保bind_code是6位数字
        if len(conn.bind_code) != 6:
            conn.logger.bind(tag=TAG).error(f"无效的绑定码格式: {conn.bind_code}")
            text = "绑定码格式错误，请检查配置。"
            await send_stt_message(conn, text)
            return

        text = f"请登录控制面板，输入{conn.bind_code}，绑定设备。"
        await send_stt_message(conn, text)

        # 播放提示音
        music_path = "config/assets/bind_code.wav"
        if not await _ensure_tts(conn):
            return

        audio_packets = await audio_to_conn_data(conn, music_path)
        conn.tts.tts_audio_queue.put((SentenceType.FIRST, audio_packets, text))

        # 逐个播放数字
        for i in range(6):  # 确保只播放6位数字
            try:
                digit = conn.bind_code[i]
                num_path = f"config/assets/bind_code/{digit}.wav"
                num_packets = await audio_to_conn_data(conn, num_path)
                conn.tts.tts_audio_queue.put((SentenceType.MIDDLE, num_packets, None))
            except Exception as e:
                conn.logger.bind(tag=TAG).error(f"播放数字音频失败: {e}")
                continue
        conn.tts.tts_audio_queue.put((SentenceType.LAST, [], None))
    else:
        # 播放未绑定提示
        conn.client_abort = False
        text = f"没有找到该设备的版本信息，请正确配置 OTA地址，然后重新编译固件。"
        await send_stt_message(conn, text)
        if not await _ensure_tts(conn):
            return

        music_path = "config/assets/bind_not_found.wav"
        audio_packets = await audio_to_conn_data(conn, music_path)
        conn.tts.tts_audio_queue.put((SentenceType.LAST, audio_packets, text))