import os
import re
import time
import asyncio
import concurrent.futures
from typing import List, Dict, Optional, Tuple, Any
import httpx
from openai import AsyncOpenAI
from config.logger import setup_logging

TAG = __name__


def _g4f_http_client() -> httpx.AsyncClient:
    # g4f живёт в docker-сети по http-адресу; прокси-переменные контейнера
    # (SOCKS на хозяина) ломают такой запрос, поэтому trust_env=False.
    return httpx.AsyncClient(trust_env=False, timeout=30.0)
logger = setup_logging()

RU_MODEL_NAMES = {
    "gemini-3.5-flash-lite": "Джемини 3.5 Флэш Лайт",
    "gemini-flash-lite-latest": "Джемини Флэш Лайт (последняя)",
    "gemini-3-flash-preview": "Джемини 3 Флэш Превью",
    "gemini-flash-latest": "Джемини Флэш (последняя)",
    "groq:openai/gpt-oss-120b": "Грок GPT-OSS 120B",
    "groq:qwen/qwen3.8-27b": "Грок Qwen 3.8 27B",
    "openai:gpt-5.4-mini": "Джи Пи Ти 5.4 Мини",
    "openai:gpt-5.4-nano": "Джи Пи Ти 5.4 Нано",
    "openai:gpt-5.4": "Джи Пи Ти 5.4",
}

DEFAULT_FALLBACK_CHAIN = [
    "gemini-flash-lite-latest",
    "gemini-3-flash-preview",
    "gemini-flash-latest",
    "groq:openai/gpt-oss-120b",
    "groq:qwen/qwen3.8-27b",
]

RU_SYSTEM_GUARD = (
    "Отвечай исключительно на русском языке. Никогда не используй китайский или другие языки, "
    "если пользователь явно не попросил перевести. Будь кратким и естественным."
)


def _sanitize_messages(
    raw_messages: List[Dict[str, Any]],
    system_prompt: str,
    model_label: str = "",
) -> List[Dict[str, Any]]:
    # Системный промпт приходит в messages из dialogue (там же характер/имя
    # ассистента из админки). Раньше он отбрасывался, и LLM видел только
    # RU_SYSTEM_GUARD — настройки роли не действовали. Собираем все
    # непустые system-сообщения + system_prompt из конфига (если задан).
    sys_parts: List[str] = []
    for m in raw_messages or []:
        if isinstance(m, dict) and m.get("role") == "system":
            content = m.get("content")
            if isinstance(content, str):
                content = content.strip()
                if content and content not in sys_parts:
                    sys_parts.append(content)
    extra = (system_prompt or "").strip()
    if extra and not sys_parts:
        sys_parts.append(extra)
    if RU_SYSTEM_GUARD not in sys_parts:
        sys_parts.append(RU_SYSTEM_GUARD)
    if model_label:
        # Фактическая модель текущей попытки (включая fallback) — чтобы на
        # вопрос «какая ты модель» отвечала правду, а не из памяти/галлюцинаций.
        sys_parts.append(
            "Служебная информация: этот ответ генерирует языковая модель "
            f"«{model_label}». Если пользователь спрашивает, какая ты модель "
            "или версия, назови именно её; не выдумывай другие названия и "
            "не опирайся на прошлые догадки."
        )
    combined_sys = "\n\n".join(sys_parts)
    result: List[Dict[str, Any]] = [{"role": "system", "content": combined_sys}]
    pending_tool_ids = set()

    for m in raw_messages or []:
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        if not role or role == "system":
            continue

        if role == "assistant":
            tool_calls = m.get("tool_calls")
            content = m.get("content")
            msg: Dict[str, Any] = {
                "role": "assistant",
                "content": content if isinstance(content, str) else "",
            }
            extracted_ids = set()
            if isinstance(tool_calls, list) and tool_calls:
                valid_tcs = []
                for tc in tool_calls:
                    if isinstance(tc, dict) and tc.get("id"):
                        valid_tcs.append(tc)
                        extracted_ids.add(str(tc["id"]))
                if valid_tcs:
                    msg["tool_calls"] = valid_tcs
            if msg["content"] or msg.get("tool_calls"):
                result.append(msg)
                pending_tool_ids = extracted_ids
            continue

        if role == "tool":
            tc_id = m.get("tool_call_id")
            content = m.get("content")
            if tc_id and str(tc_id) in pending_tool_ids and isinstance(content, str):
                result.append(
                    {
                        "role": "tool",
                        "tool_call_id": str(tc_id),
                        "content": content,
                    }
                )
                pending_tool_ids.discard(str(tc_id))
            continue

        if role == "user":
            content = m.get("content")
            if isinstance(content, str) and content.strip():
                pending_tool_ids.clear()
                result.append({"role": "user", "content": content})

    return result


class CascadeLLMProvider:
    def __init__(self, config: dict):
        cfg = config if isinstance(config, dict) else {}
        llm_section = cfg.get("LLM") if isinstance(cfg.get("LLM"), dict) else {}
        if llm_section:
            llm_cfg = (
                llm_section.get("CascadeOpenAI")
                or llm_section.get("OpenAILLM")
                or {}
            )
        else:
            # modules_initialize/llm.create_instance передаёт секцию провайдера
            # напрямую (без обёртки config["LLM"][name]) — принимаем и такой вид,
            # иначе primary/fallback/балансировка/custom_providers терялись.
            llm_cfg = cfg
        if not isinstance(llm_cfg, dict):
            llm_cfg = {}

        def _pick_key(*names: str) -> str:
            for name in names:
                for src in (llm_cfg, llm_section, cfg):
                    if isinstance(src, dict) and src.get(name):
                        val = str(src[name]).strip()
                        if val:
                            return val
                env_val = os.getenv(name.upper(), "")
                if env_val and env_val.strip():
                    return env_val.strip()
            return ""

        self.primary_model = llm_cfg.get("primary_model", "gemini-3.5-flash-lite")
        self.timeout_sec = float(llm_cfg.get("primary_timeout_sec", 3.8))
        self.disable_thinking = bool(llm_cfg.get("disable_thinking", True))
        self.fallback_chain: List[str] = llm_cfg.get(
            "fallback_chain", DEFAULT_FALLBACK_CHAIN
        )
        self.system_prompt = (cfg.get("prompt") or "").strip()

        self._gemini_key = _pick_key("gemini_api_key", "GEMINI_API_KEY", "api_key")
        self._gemini_url = (
            _pick_key("gemini_base_url", "GEMINI_BASE_URL")
            or "https://generativelanguage.googleapis.com/v1beta/openai/"
        )
        self._groq_key = _pick_key("groq_api_key", "GROQ_API_KEY")
        self._groq_url = (
            _pick_key("groq_base_url", "GROQ_BASE_URL")
            or "https://api.groq.com/openai/v1"
        )
        self._openai_key = _pick_key("openai_api_key", "OPENAI_API_KEY")
        self._openai_url = (
            _pick_key("openai_base_url", "OPENAI_BASE_URL")
            or "https://api.openai.com/v1"
        )
        # g4f (gpt4free) — бесплатный OpenAI-совместимый last-resort провайдер.
        # Включается только явным g4f_base_url в конфиге; модель в chain — с
        # префиксом "g4f:" (обычно g4f:auto). Ответы медленные — свой таймаут.
        self._g4f_url = _pick_key("g4f_base_url", "G4F_BASE_URL")
        self._g4f_key = _pick_key("g4f_api_key", "G4F_API_KEY") or "g4f-local"
        self.g4f_timeout_sec = float(llm_cfg.get("g4f_timeout_sec", 25.0))

        # Реестр провайдеров: встроенные + пользовательские из админки
        # (custom_providers: {id: {base_url, api_key, timeout_sec}}).
        self._provider_cfgs: Dict[str, dict] = {
            "gemini": {"key": self._gemini_key, "url": self._gemini_url, "custom": False},
            "groq": {"key": self._groq_key, "url": self._groq_url, "custom": False},
            "openai": {"key": self._openai_key, "url": self._openai_url, "custom": False},
            "g4f": {"key": self._g4f_key, "url": self._g4f_url, "custom": False},
        }
        custom_raw = llm_cfg.get("custom_providers")
        if isinstance(custom_raw, dict):
            for pid, pc in custom_raw.items():
                if not isinstance(pc, dict):
                    continue
                name = str(pid or "").strip().lower()
                if not re.fullmatch(r"[a-z][a-z0-9_-]{1,23}", name):
                    continue
                if name in self._provider_cfgs:
                    continue
                url = str(pc.get("base_url") or "").strip()
                if not url.lower().startswith(("http://", "https://")):
                    continue
                t = pc.get("timeout_sec")
                timeout = None
                if t not in (None, ""):
                    try:
                        timeout = max(1.0, min(120.0, float(t)))
                    except (TypeError, ValueError):
                        timeout = None
                self._provider_cfgs[name] = {
                    "key": str(pc.get("api_key") or "").strip(),
                    "url": url,
                    "project": str(pc.get("project") or "").strip(),
                    "custom": True,
                    "timeout": timeout,
                }

        self._clients: Dict[str, AsyncOpenAI] = self._new_clients()

        self.forced_provider: Optional[str] = None
        self.active_model: str = self.primary_model
        self._sticky_wins: int = 0  # успехи резервной модели подряд (балансировщик)
        # priority (sticky, по умолчанию) | round_robin (ротация моделей)
        self.balancing = str(llm_cfg.get("balancing") or "priority").strip().lower()
        self._rr_counter: int = 0

        loaded = sorted(self._clients.keys())
        logger.bind(tag=TAG).info(
            "CascadeOpenAI: провайдеры с ключами — "
            + (", ".join(loaded) if loaded else "НИ ОДНОГО (cascade не будет работать)")
        )
        logger.bind(tag=TAG).info(
            f"CascadeOpenAI: primary={self.primary_model}, "
            f"chain={self.fallback_chain}, balancing={self.balancing}"
        )

    def _make_client(self, name: str) -> Optional[AsyncOpenAI]:
        cfg = self._provider_cfgs.get(name)
        if not cfg:
            return None
        if name == "g4f":
            if not cfg.get("url"):
                return None
            return AsyncOpenAI(
                api_key=cfg.get("key") or "g4f-local",
                base_url=cfg["url"],
                http_client=_g4f_http_client(),
            )
        if cfg.get("custom"):
            url = cfg.get("url")
            if not url:
                return None
            # Локальные OpenAI-совместимые серверы могут работать без ключа,
            # но клиент OpenAI SDK требует непустую строку.
            kwargs = {
                "api_key": cfg.get("key") or "sk-local",
                "base_url": url,
            }
            # Yandex Cloud AI Studio и др. требуют Project/Folder ID
            # (SDK отправит заголовок OpenAI-Project).
            project = str(cfg.get("project") or "").strip()
            if project:
                kwargs["project"] = project
            return AsyncOpenAI(**kwargs)
        if not cfg.get("key"):
            return None
        return AsyncOpenAI(api_key=cfg["key"], base_url=cfg.get("url"))

    def _new_clients(self) -> Dict[str, AsyncOpenAI]:
        """Новый комплект AsyncOpenAI-клиентов (создавать в том loop, где будут вызывать)."""
        out: Dict[str, AsyncOpenAI] = {}
        for name in self._provider_cfgs:
            client = self._make_client(name)
            if client is not None:
                out[name] = client
        return out

    def _provider_timeout(self, provider: str) -> float:
        if provider == "g4f":
            return self.g4f_timeout_sec
        cfg = self._provider_cfgs.get(provider) or {}
        t = cfg.get("timeout")
        try:
            return float(t) if t else 8.0
        except (TypeError, ValueError):
            return 8.0

    @property
    def api_key(self) -> str:
        # Внешний код (mem_local_short и др.) читает .api_key и передаёт его
        # в check_model_key, который делает `"你" in modelKey` и падает на None.
        key = self._gemini_key or self._groq_key or self._openai_key or ""
        if key:
            return key
        for name, cfg in self._provider_cfgs.items():
            if cfg.get("custom") or name == "g4f":
                if cfg.get("key"):
                    return str(cfg["key"])
        return ""

    def _split_provider(self, model_spec: str) -> Tuple[str, str]:
        if ":" in model_spec:
            prefix, rest = model_spec.split(":", 1)
            prov = prefix.strip().lower()
            if prov in self._provider_cfgs:
                return prov, rest.strip()
        return "gemini", model_spec

    def _client_for(self, provider: str):
        return self._clients.get(provider)

    def _available(self, specs: List[str]) -> List[str]:
        """Оставляет только модели тех провайдеров, у которых есть клиент с ключом."""
        out: List[str] = []
        for spec in specs:
            provider, _ = self._split_provider(spec)
            if self._client_for(provider) is not None:
                out.append(spec)
        return out

    def _model_label(self, spec: str) -> str:
        provider, model_name = self._split_provider(spec)
        human = RU_MODEL_NAMES.get(spec)
        if not human:
            if provider == "yandex":
                low = model_name.lower()
                if "alice" in low:
                    human = "Yandex Alice"
                elif "yandexgpt" in low:
                    tail = model_name.rsplit("/", 1)[-1]
                    human = "YandexGPT " + tail.replace("yandexgpt-", "")
        return f"{human} ({spec})" if human else spec

    def _ensure_russian_messages(
        self, messages: List[Dict[str, Any]], model_label: str = ""
    ) -> List[Dict[str, Any]]:
        return _sanitize_messages(messages, self.system_prompt, model_label)

    def _build_kwargs(
        self,
        provider: str,
        model_name: str,
        messages: List[Dict[str, Any]],
        max_tokens: int = 512,
        model_spec: str = "",
    ) -> dict:
        label = self._model_label(model_spec or model_name)
        kwargs = {
            "model": model_name,
            "messages": self._ensure_russian_messages(messages, label),
            "max_tokens": max_tokens,
            "temperature": 0.6,
        }
        if provider == "openai" and model_name.startswith("gpt-5"):
            # gpt-5.x на chat/completions: temperature только default,
            # max_tokens переименован в max_completion_tokens.
            kwargs.pop("temperature", None)
            kwargs["max_completion_tokens"] = kwargs.pop("max_tokens")
        return kwargs

    async def _call_single(
        self, model_spec: str, messages: List[Dict[str, Any]], timeout: float
    ) -> str:
        provider, model_name = self._split_provider(model_spec)
        client = self._client_for(provider)
        if client is None:
            raise RuntimeError(f"Клиент для провайдера {provider} не настроен")

        kwargs = self._build_kwargs(
            provider, model_name, messages, model_spec=model_spec
        )
        use_no_thinking = (
            provider == "gemini"
            and self.disable_thinking
            and model_name.startswith("gemini-3")
        )
        if use_no_thinking:
            # Gemini 3 (OpenAI-compat) расходует max_tokens на скрытые
            # reasoning-токены: при max_tokens=512 ответ обрывается на паре
            # фраз (сказка/ответ «слишком короткая»). Отключаем thinking.
            kwargs["extra_body"] = {
                "extra_body": {
                    "google": {"thinking_config": {"thinking_budget": 0}}
                }
            }
        try:
            resp = await asyncio.wait_for(
                client.chat.completions.create(**kwargs), timeout=timeout
            )
        except Exception as exc:
            # Модели без поддержки thinking_budget отвечают 400 — повторяем
            # без extra_body, чтобы cascade не терял провайдера.
            if use_no_thinking and getattr(exc, "status_code", None) == 400:
                kwargs.pop("extra_body", None)
                resp = await asyncio.wait_for(
                    client.chat.completions.create(**kwargs), timeout=timeout
                )
            else:
                raise
        return (resp.choices[0].message.content or "").strip()

    async def handle_voice_control(self, user_text: str) -> Optional[str]:
        norm = re.sub(r"\s+", " ", user_text.lower().strip())

        if "какая сейчас модель" in norm or "какая модель активна" in norm:
            t0 = time.perf_counter()
            active_prov = self._split_provider(self.active_model)[0]
            active_cfg = self._provider_cfgs.get(active_prov) or {}
            ping_timeout = (
                self._provider_timeout(active_prov)
                if active_prov == "g4f" or active_cfg.get("timeout")
                else 6.0
            )
            try:
                await self._call_single(
                    self.active_model,
                    [{"role": "user", "content": "Ответь одним словом: ок"}],
                    timeout=ping_timeout,
                )
                elapsed = time.perf_counter() - t0
                ru_name = RU_MODEL_NAMES.get(self.active_model, self.active_model)
                return f"Сейчас активна модель {ru_name}. Живой пинг занял {elapsed:.2f} секунды."
            except Exception as e:
                ru_name = RU_MODEL_NAMES.get(self.active_model, self.active_model)
                return f"Активна модель {ru_name}, но проверка отклика завершилась ошибкой: {e}"

        if any(
            k in norm
            for k in (
                "переключись на модель грок",
                "подключи модель грок",
                "отключи модель джемини",
            )
        ):
            self.forced_provider = "groq"
            self.active_model = "groq:openai/gpt-oss-120b"
            return "Принято. Жёстко переключился на модель Грок GPT-OSS 120B."

        if any(
            k in norm
            for k in (
                "вернись на модель джемини",
                "подключи модель джемини",
                "включи модель джемини",
            )
        ):
            self.forced_provider = "gemini"
            self.active_model = self.primary_model
            return "Принято. Вернулся на основную модель Джемини 3.5 Флэш Лайт."

        return None

    async def generate_response(
        self, messages: List[Dict[str, Any]], user_text: str = ""
    ) -> str:
        if user_text:
            ctrl_reply = await self.handle_voice_control(user_text)
            if ctrl_reply is not None:
                return ctrl_reply

        if self.forced_provider == "groq":
            candidates = ["groq:openai/gpt-oss-120b", "groq:qwen/qwen3.8-27b"]
        elif self.forced_provider == "gemini":
            candidates = [
                self.primary_model,
                "gemini-flash-lite-latest",
                "gemini-3-flash-preview",
                "gemini-flash-latest",
            ]
        else:
            base_chain = [self.primary_model] + [
                m for m in self.fallback_chain if m != self.primary_model
            ]
            if self.balancing == "round_robin":
                available_base = self._available(base_chain)
                if available_base:
                    idx = self._rr_counter % len(available_base)
                    self._rr_counter += 1
                    candidates = available_base[idx:] + available_base[:idx]
                else:
                    candidates = base_chain
            else:
                candidates = base_chain
                # Балансировщик: последняя успешная модель идёт первой, иначе
                # каждый запрос снова долбит упавшую primary до конца таймаута.
                # Каждое 5-е обращение — probe primary (при успехе активная
                # модель меняется на primary штатно, при провале липкость
                # продолжается; active_model при probe не трогаем).
                if (
                    self.active_model in candidates
                    and self.active_model != self.primary_model
                ):
                    self._sticky_wins += 1
                    if self._sticky_wins >= 5:
                        self._sticky_wins = 0
                    else:
                        candidates.remove(self.active_model)
                        candidates.insert(0, self.active_model)
                else:
                    self._sticky_wins = 0

        # Модели провайдеров без ключа сразу исключаются из цепочки,
        # иначе на каждый ответ сыпется WARNING на каждую gemini-модель.
        candidates = self._available(candidates)
        if not candidates:
            raise RuntimeError(
                "Не настроено ни одного LLM-провайдера: gemini_api_key и "
                "groq_api_key пустые"
            )

        last_err = None
        for idx, spec in enumerate(candidates):
            provider, _ = self._split_provider(spec)
            is_custom = bool(
                (self._provider_cfgs.get(provider) or {}).get("custom")
            )
            if (
                idx == 0
                and spec == self.primary_model
                and self.forced_provider is None
            ):
                per_call_timeout = self.timeout_sec
                if provider == "g4f" or is_custom:
                    per_call_timeout = max(
                        per_call_timeout, self._provider_timeout(provider)
                    )
            else:
                # g4f отвечает медленно (10-30 c), 8-секундный корсет его всегда
                # убивал бы — для него и пользовательских провайдеров свой таймаут.
                per_call_timeout = self._provider_timeout(provider)
            try:
                content = await self._call_single(
                    spec, messages, timeout=per_call_timeout
                )
                if content:
                    self.active_model = spec
                    logger.bind(tag=TAG).info(f"Cascade model used: {spec}")
                    return content
            except Exception as exc:
                last_err = exc
                logger.bind(tag=TAG).warning(
                    f"Cascade model {spec} failed: {repr(exc)}"
                )
                continue

        raise RuntimeError(
            f"Все модели каскада недоступны. Последняя ошибка: {last_err}"
        )

    def response_with_functions(
        self, session_id: str, dialogue, functions=None, **kwargs
    ):
        last_user_text = ""
        raw_msgs = (
            dialogue.get_llm_dialogue()
            if hasattr(dialogue, "get_llm_dialogue")
            else (dialogue or [])
        )
        for m in raw_msgs:
            if isinstance(m, dict) and m.get("role") == "user":
                c = m.get("content")
                if isinstance(c, str) and c.strip():
                    last_user_text = c

        messages = _sanitize_messages(raw_msgs, self.system_prompt)
        if not any(m.get("role") == "user" for m in messages):
            messages.append({"role": "user", "content": last_user_text or "Привет"})

        def _run_in_fresh_loop():
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            # httpx-транспорты привязаны к loop: клиенты, созданные в
            # основном loop, нельзя переиспользовать в свежем loop потока
            # (иначе после close() остаются сокеты на закрытом loop и GC
            # кидает RuntimeError('Event loop is closed') в aclose).
            fresh = self._new_clients()
            orig = self._clients
            self._clients = fresh
            try:
                return loop.run_until_complete(
                    self.generate_response(messages, last_user_text)
                )
            finally:
                try:
                    cleanup_coros = [c.close() for c in fresh.values()]
                    if cleanup_coros:
                        loop.run_until_complete(
                            asyncio.gather(*cleanup_coros, return_exceptions=True)
                        )
                finally:
                    self._clients = orig
                    asyncio.set_event_loop(None)
                    loop.close()

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            reply = pool.submit(_run_in_fresh_loop).result(timeout=30)

        yield reply, None

    def response(self, session_id: str, dialogue, **kwargs):
        # Контракт LLMProviderBase для прямого чата без tools (connection.py
        # зовёт response() на plain-ветке и на финальном проходе после
        # инструментов): синхронный генератор, отдающий текстовые фрагменты.
        for reply, _ in self.response_with_functions(session_id, dialogue):
            yield reply

    def response_no_stream(self, system, user_data=None, **kwargs) -> str:
        # Синхронный single-shot вызов (используется mem_local_short для
        # свёртки диалога). System-промпт сохраняется как есть, без RU-rewrite.
        messages: List[Dict[str, Any]] = []
        if isinstance(system, list):
            messages = list(system)
        else:
            if system:
                messages.append({"role": "system", "content": str(system)})
            if isinstance(user_data, list):
                messages.extend(user_data)
            elif user_data is not None:
                messages.append({"role": "user", "content": str(user_data)})

        max_tokens = int(kwargs.get("max_tokens", 512))
        temperature = float(kwargs.get("temperature", 0.6))

        async def _go() -> str:
            chain = self._available(
                [self.primary_model]
                + [m for m in self.fallback_chain if m != self.primary_model]
            )
            last_exc: Optional[Exception] = None
            for spec in chain:
                provider, model_name = self._split_provider(spec)
                client = self._client_for(provider)
                if client is None:
                    continue
                kwargs = {
                    "model": model_name,
                    "messages": messages,
                    "max_tokens": max_tokens,
                    "temperature": temperature,
                }
                use_no_thinking = (
                    provider == "gemini"
                    and self.disable_thinking
                    and model_name.startswith("gemini-3")
                )
                if use_no_thinking:
                    kwargs["extra_body"] = {
                        "extra_body": {
                            "google": {"thinking_config": {"thinking_budget": 0}}
                        }
                    }
                try:
                    try:
                        resp = await asyncio.wait_for(
                            client.chat.completions.create(**kwargs),
                            timeout=25.0,
                        )
                    except Exception as exc:
                        if use_no_thinking and getattr(exc, "status_code", None) == 400:
                            kwargs.pop("extra_body", None)
                            resp = await asyncio.wait_for(
                                client.chat.completions.create(**kwargs),
                                timeout=25.0,
                            )
                        else:
                            raise
                    text = (resp.choices[0].message.content or "").strip()
                    if text:
                        logger.bind(tag=TAG).info(f"Cascade(no-stream) model used: {spec}")
                        return text
                    # Пустой ответ (например, reasoning-модель потратила весь
                    # max_tokens) — считаем неудачей и пробуем следующую модель.
                    last_exc = RuntimeError(f"{spec} вернула пустой ответ")
                except Exception as exc:
                    last_exc = exc
                    logger.bind(tag=TAG).warning(
                        f"Cascade(no-stream) model {spec} failed: {repr(exc)}"
                    )
            if last_exc is not None:
                raise RuntimeError(
                    f"Все модели каскада (no-stream) недоступны: {last_exc}"
                )
            return ""

        def _run_in_fresh_loop() -> str:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            # Свежий loop — свежие клиенты: persistent self.*_client привязаны
            # к основному loop, использовать их здесь нельзя (см.
            # response_with_functions). Закрываем до loop.close().
            temp = self._new_clients()
            orig = self._clients
            self._clients = temp
            try:
                return loop.run_until_complete(_go())
            finally:
                try:
                    closes = [c.close() for c in temp.values()]
                    if closes:
                        loop.run_until_complete(
                            asyncio.gather(*closes, return_exceptions=True)
                        )
                finally:
                    self._clients = orig
                    asyncio.set_event_loop(None)
                    loop.close()

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(_run_in_fresh_loop).result(timeout=60)

class LLMProvider(CascadeLLMProvider):
    def __init__(self, config: dict = None, **kwargs):
        cfg = config if isinstance(config, dict) else (kwargs.get("config") or {})
        super().__init__(cfg)
