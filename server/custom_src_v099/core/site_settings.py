# -*- coding: utf-8 -*-
"""Настройки сайта-админки xiaozhi.

Хранит пользователей админки, зарегистрированные устройства (по MAC),
характер/фразу прощания/источник новостей и переопределения LLM
(API-ключи, порядок моделей, балансировка) в data/site_settings.json.
Файл лежит в data/ (docker-volume), поэтому переживает пересборку образа.
"""
import os
import re
import json
import time
import copy
import hmac
import hashlib
import secrets
import threading
from typing import Any, Dict, List, Optional, Tuple

STATE_FILENAME = "site_settings.json"
_SESSION_TTL = 7 * 24 * 3600
_DEFAULT_BASE_PROMPT = (
    "Ты — дружелюбный голосовой помощник. Отвечай кратко, естественно "
    "и на русском языке."
)

_LLM_PROVIDERS = {
    "gemini": {
        "title": "Gemini",
        "key_field": "gemini_api_key",
        "url_field": "gemini_base_url",
        "default_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
    },
    "groq": {
        "title": "Groq",
        "key_field": "groq_api_key",
        "url_field": "groq_base_url",
        "default_url": "https://api.groq.com/openai/v1",
    },
    "openai": {
        "title": "OpenAI",
        "key_field": "openai_api_key",
        "url_field": "openai_base_url",
        "default_url": "https://api.openai.com/v1",
    },
    "g4f": {
        "title": "g4f (локальный OpenAI-совместимый)",
        "key_field": "g4f_api_key",
        "url_field": "g4f_base_url",
        "default_url": "",
    },
}

_CUSTOM_PROVIDER_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,23}$")
_MAX_CUSTOM_PROVIDERS = 20


def _valid_http_url(value: Any) -> str:
    s = str(value or "").strip()
    if s.lower().startswith(("http://", "https://")) and len(s) <= 300:
        return s
    return ""


def _custom_providers_overlay(overlay: Any) -> dict:
    """Пользовательские провайдеры из overlay.providers (всё, чего нет в _LLM_PROVIDERS)."""
    if not isinstance(overlay, dict):
        return {}
    providers = overlay.get("providers") if isinstance(overlay.get("providers"), dict) else {}
    out = {}
    for prov, over in providers.items():
        if prov in _LLM_PROVIDERS or not isinstance(over, dict):
            continue
        pid = str(prov or "").strip().lower()
        if not _CUSTOM_PROVIDER_ID_RE.fullmatch(pid):
            continue
        url = _valid_http_url(over.get("base_url"))
        if not url:
            continue
        out[pid] = {
            "title": _clean_str(over.get("title"), 80) or pid,
            "base_url": url,
            "api_key": str(over.get("api_key") or "").strip(),
            "project": _clean_str(over.get("project"), 128),
            "timeout_sec": over.get("timeout_sec"),
        }
    return out


MODEL_NAMES = {
    "gemini-3-flash-preview": "Джемини 3 Флэш Превью",
    "gemini-3.5-flash-lite": "Джемини 3.5 Флэш Лайт",
    "gemini-flash-latest": "Джемини Флэш (последняя)",
    "gemini-flash-lite-latest": "Джемини Флэш Лайт (последняя)",
    "groq:openai/gpt-oss-120b": "Грок GPT-OSS 120B",
    "groq:qwen/qwen3.8-27b": "Грок Qwen 3.8 27B",
    "openai:gpt-5.4-mini": "Джи Пи Ти 5.4 Мини",
    "openai:gpt-5.4-nano": "Джи Пи Ти 5.4 Нано",
    "openai:gpt-5.4": "Джи Пи Ти 5.4",
    "g4f:auto": "g4f auto",
}

_lock = threading.RLock()
_state: Optional[dict] = None
_state_mtime: float = 0.0
_base_config: Optional[dict] = None
_sessions: Dict[str, dict] = {}


# ---------------------------------------------------------------------------
# paths / storage
# ---------------------------------------------------------------------------

def get_data_dir() -> str:
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    candidate = os.path.join(root, "data")
    if os.path.isdir(candidate):
        return candidate
    for path in ("/opt/xiaozhi-esp32-server/data", "/root/xiaozhi-esp32-server/data"):
        if os.path.isdir(path):
            return path
    return candidate


def state_path() -> str:
    return os.path.join(get_data_dir(), STATE_FILENAME)


def _empty_state() -> dict:
    return {
        "version": 1,
        "users": {},
        "global": {
            "assistant_name": "",
            "character": "",
            "farewell_phrase": "",
            "news_source": "",
            "voice": "",
            "tts_rate": "",
            "tts_express": "",
            "llm": {},
        },
        "devices": {},
        "seen": {},
    }


def _normalize_state(raw: Any) -> dict:
    st = _empty_state()
    if not isinstance(raw, dict):
        return st
    for key in ("users", "devices", "seen"):
        if isinstance(raw.get(key), dict):
            st[key] = raw[key]
    g = raw.get("global")
    if isinstance(g, dict):
        for key in (
            "assistant_name", "character", "farewell_phrase", "news_source",
            "voice", "tts_rate", "tts_express",
        ):
            if isinstance(g.get(key), str):
                st["global"][key] = g[key]
        llm = g.get("llm")
        if isinstance(llm, dict):
            st["global"]["llm"] = llm
    return st


def _load_state(force: bool = False) -> dict:
    global _state, _state_mtime
    with _lock:
        path = state_path()
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            mtime = 0.0
        if _state is None or force or mtime != _state_mtime:
            try:
                with open(path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                _state = _normalize_state(raw)
            except Exception:
                if _state is None:
                    _state = _empty_state()
            _state_mtime = mtime
        return _state


def _save_state(state: Optional[dict] = None) -> None:
    global _state, _state_mtime
    with _lock:
        if state is not None:
            _state = state
        path = state_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_state, f, ensure_ascii=False, indent=2)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
        try:
            _state_mtime = os.path.getmtime(path)
        except OSError:
            _state_mtime = 0.0


# ---------------------------------------------------------------------------
# users / auth
# ---------------------------------------------------------------------------

def _hash_password(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(salt), 150000
    ).hex()


def _make_user(password: str, role: str = "admin") -> dict:
    salt = secrets.token_hex(16)
    return {"salt": salt, "hash": _hash_password(password, salt), "role": role}


def _bootstrap_admin(state: dict) -> None:
    if state.get("users"):
        return
    cfg = _base_config or {}
    wa = cfg.get("web_admin") if isinstance(cfg.get("web_admin"), dict) else {}
    login_name = str(wa.get("login") or os.getenv("XZ_ADMIN_LOGIN") or "admin").strip() or "admin"
    password = str(
        wa.get("password") or os.getenv("XZ_ADMIN_PASSWORD") or "admin"
    )
    state["users"][login_name] = _make_user(password)


def init_site_settings(config: dict) -> None:
    """Вызывается HTTP-сервером на старте: сохраняет базовый конфиг и
    создаёт первого админа, если пользователей ещё нет."""
    global _base_config
    with _lock:
        _base_config = config if isinstance(config, dict) else {}
        st = _load_state(force=True)
        if not st.get("users"):
            _bootstrap_admin(st)
            _save_state(st)


def _ensure_initialized() -> dict:
    st = _load_state()
    if not st.get("users"):
        with _lock:
            st = _load_state()
            if not st.get("users"):
                _bootstrap_admin(st)
                _save_state(st)
    return st


def verify_login(username: str, password: str) -> Optional[str]:
    st = _ensure_initialized()
    login_name = str(username or "").strip()
    rec = st.get("users", {}).get(login_name)
    if not rec or not isinstance(rec, dict):
        return None
    try:
        calc = _hash_password(str(password or ""), str(rec.get("salt") or ""))
    except Exception:
        return None
    if not hmac.compare_digest(calc, str(rec.get("hash") or "")):
        return None
    token = secrets.token_urlsafe(32)
    now = time.time()
    # чистка протухших сессий
    for t in [k for k, v in _sessions.items() if v.get("expiry", 0) < now]:
        _sessions.pop(t, None)
    _sessions[token] = {"user": login_name, "expiry": now + _SESSION_TTL}
    return token


def check_token(token: Optional[str]) -> Optional[str]:
    if not token:
        return None
    rec = _sessions.get(token)
    if not rec:
        return None
    if rec.get("expiry", 0) < time.time():
        _sessions.pop(token, None)
        return None
    return str(rec.get("user") or "") or None


def logout_token(token: Optional[str]) -> None:
    if token:
        _sessions.pop(token, None)


def change_password(username: str, old_password: str, new_password: str) -> Tuple[bool, str]:
    if len(str(new_password or "")) < 4:
        return False, "новый пароль должен быть не короче 4 символов"
    if not verify_login(username, old_password):
        return False, "неверный текущий пароль"
    st = _ensure_initialized()
    with _lock:
        st["users"][username] = _make_user(str(new_password))
        _save_state(st)
    return True, "пароль изменён"


def list_users() -> List[dict]:
    st = _ensure_initialized()
    return [{"login": k, "role": v.get("role", "admin")} for k, v in st.get("users", {}).items()]


# ---------------------------------------------------------------------------
# devices / effective settings
# ---------------------------------------------------------------------------

def normalize_mac(value: Any) -> Optional[str]:
    s = str(value or "").strip().lower().replace("-", ":").replace("_", ":")
    s = re.sub(r"\s+", "", s)
    if re.fullmatch(r"[0-9a-f]{12}", s):
        return ":".join(s[i : i + 2] for i in range(0, 12, 2))
    if re.fullmatch(r"([0-9a-f]{2}:){5}[0-9a-f]{2}", s):
        return s
    return None


def normalize_any_key(value: Any) -> str:
    """Ключ устройства: MAC в каноническом виде или произвольный id (UUID)."""
    raw = str(value or "").strip().lower()
    mac = normalize_mac(raw)
    return mac if mac else raw


def _clean_str(value: Any, limit: int) -> str:
    return str(value or "").strip()[:limit]


# Голоса Silero v5_5_ru (tera-tts). Пустой voice = голос из .config.yaml/движка.
TTS_VOICES = (
    ("aidar", "Айдар (мужской)"),
    ("baya", "Бая (женский)"),
    ("kseniya", "Ксения (женский, по умолчанию)"),
    ("xenia", "Ксения xenia (женский)"),
    ("eugene", "Евгений (мужской)"),
)
TTS_VOICE_IDS = frozenset(v for v, _ in TTS_VOICES)


def _clean_voice(value: Any) -> Tuple[bool, str]:
    voice = _clean_str(value, 40).lower()
    if voice and voice not in TTS_VOICE_IDS:
        return False, f"неизвестный голос: {voice}"
    return True, voice


# Скорость речи и интонация Silero v5 (SSML prosody).
TTS_RATE_MIN, TTS_RATE_MAX = 0.7, 1.4
TTS_EXPRESS_OPTIONS = (
    ("0.5", "Спокойная"),
    ("1.0", "Обычная"),
    ("1.5", "Выразительная"),
)
TTS_EXPRESS_IDS = frozenset(v for v, _ in TTS_EXPRESS_OPTIONS)


def _clean_tts_rate(value: Any) -> Tuple[bool, str]:
    raw = _clean_str(value, 10).replace(",", ".")
    if not raw:
        return True, ""
    try:
        rate = float(raw)
    except ValueError:
        return False, "скорость речи должна быть числом от 0.7 до 1.4"
    if not (TTS_RATE_MIN <= rate <= TTS_RATE_MAX):
        return False, (
            f"скорость речи должна быть от {TTS_RATE_MIN} до {TTS_RATE_MAX}"
        )
    return True, f"{rate:.2f}"


def _clean_tts_express(value: Any) -> Tuple[bool, str]:
    raw = _clean_str(value, 10).replace(",", ".")
    if not raw:
        return True, ""
    try:
        val = float(raw)
    except ValueError:
        return False, "неизвестная интонация"
    key = f"{val:.1f}"
    if key not in TTS_EXPRESS_IDS:
        return False, "неизвестная интонация"
    return True, key


def _tts_rate_float(value: Any, default: float = 1.0) -> float:
    try:
        v = float(str(value or "").replace(",", "."))
    except (TypeError, ValueError):
        v = default
    if v != v:
        v = default
    return round(max(TTS_RATE_MIN, min(TTS_RATE_MAX, v)), 2)


def _tts_express_float(value: Any, default: float = 1.0) -> float:
    raw = str(value or "").strip().replace(",", ".")
    if raw not in TTS_EXPRESS_IDS:
        return default
    return float(raw)


_DEVICE_FIELDS = (
    ("name", 80),
    ("assistant_name", 80),
    ("character", 4000),
    ("farewell_phrase", 300),
    ("news_source", 40),
    ("model_override", 120),
    ("voice", 40),
    ("tts_rate", 10),
    ("tts_express", 10),
)


def save_device(payload: dict) -> Tuple[bool, Any]:
    mac = normalize_mac(payload.get("mac"))
    if not mac:
        return False, "укажите MAC-адрес вида aa:bb:cc:dd:ee:ff"
    st = _ensure_initialized()
    with _lock:
        dev = dict(st["devices"].get(mac) or {})
        dev["mac"] = mac
        dev.setdefault("created", int(time.time()))
        for field, limit in _DEVICE_FIELDS:
            if field not in payload:
                continue
            if field == "voice":
                ok, val = _clean_voice(payload.get(field))
                if not ok:
                    return False, val
                dev[field] = val
            elif field == "tts_rate":
                ok, val = _clean_tts_rate(payload.get(field))
                if not ok:
                    return False, val
                dev[field] = val
            elif field == "tts_express":
                ok, val = _clean_tts_express(payload.get(field))
                if not ok:
                    return False, val
                dev[field] = val
            else:
                dev[field] = _clean_str(payload.get(field), limit)
        old = st["devices"].get(mac) or {}
        for field, _ in _DEVICE_FIELDS:
            dev.setdefault(field, "")
        dev["created"] = old.get("created", dev.get("created"))
        if old.get("last_seen"):
            dev["last_seen"] = old["last_seen"]
        st["devices"][mac] = dev
        _save_state(st)
        return True, _public_device(dev)


def delete_device(mac_value: Any) -> bool:
    mac = normalize_mac(mac_value) or str(mac_value or "").strip().lower()
    st = _ensure_initialized()
    with _lock:
        existed = st["devices"].pop(mac, None) is not None
        if existed:
            _save_state(st)
        return existed


def _public_device(dev: dict) -> dict:
    out = {"mac": dev.get("mac") or ""}
    for field, _ in _DEVICE_FIELDS:
        out[field] = str(dev.get(field) or "")
    out["created"] = dev.get("created")
    out["last_seen"] = dev.get("last_seen")
    return out


def record_seen(device_id: Any, client_id: Any = None) -> str:
    mac = normalize_mac(device_id) or normalize_any_key(device_id)
    client_key = normalize_any_key(client_id) if client_id else ""
    now = int(time.time())
    st = _ensure_initialized()
    with _lock:
        changed = False
        seen = st.setdefault("seen", {})
        if mac:
            rec = seen.get(mac) or {}
            # обновляем не чаще раза в минуту, чтобы не писать файл на каждый коннект
            if not rec or now - int(rec.get("last_seen") or 0) >= 60:
                seen[mac] = {"device_id": mac, "client_id": client_key, "last_seen": now}
                changed = True
        if mac in st["devices"]:
            dev = st["devices"][mac]
            if not dev.get("last_seen") or now - int(dev.get("last_seen") or 0) >= 60:
                dev["last_seen"] = now
                if client_key:
                    dev["client_id"] = client_key
                changed = True
        if changed:
            _save_state(st)
    return mac


def is_known_device(device_id: Any) -> bool:
    """Устройство известно серверу: настроено в админке или уже выходило на связь."""
    key = normalize_mac(device_id) or normalize_any_key(device_id)
    if not key:
        return False
    st = _ensure_initialized()
    if key in (st.get("devices") or {}):
        return True
    return key in (st.get("seen") or {})


def find_device(device_id: Any, client_id: Any = None) -> Optional[dict]:
    st = _ensure_initialized()
    devices = st.get("devices", {})
    dkey = normalize_mac(device_id) or normalize_any_key(device_id)
    if dkey and dkey in devices:
        return devices[dkey]
    ckey = normalize_any_key(client_id) if client_id else ""
    if ckey and ckey in devices:
        return devices[ckey]
    if ckey:
        for dev in devices.values():
            if str(dev.get("client_id") or "").lower() == ckey:
                return dev
    return None


def effective_for_device(device_id: Any, client_id: Any = None) -> dict:
    st = _ensure_initialized()
    g = st.get("global") or {}
    dev = find_device(device_id, client_id) or {}
    out = {}
    for field in ("assistant_name", "character", "farewell_phrase", "news_source"):
        val = str(dev.get(field) or "").strip() or str(g.get(field) or "").strip()
        out[field] = val
    out["model_override"] = str(dev.get("model_override") or "").strip()
    out["voice"] = (
        str(dev.get("voice") or "").strip().lower()
        or str(g.get("voice") or "").strip().lower()
    )
    out["tts_rate"] = (
        str(dev.get("tts_rate") or "").strip()
        or str(g.get("tts_rate") or "").strip()
    )
    out["tts_express"] = (
        str(dev.get("tts_express") or "").strip()
        or str(g.get("tts_express") or "").strip()
    )
    out["device_mac"] = dev.get("mac") if dev else None
    out["llm"] = _effective_llm_cfg(out["model_override"] or None)
    out["llm_overlay_present"] = bool(
        (st.get("global", {}).get("llm") or {}) or out["model_override"]
    )
    return out


# ---------------------------------------------------------------------------
# LLM settings
# ---------------------------------------------------------------------------

def _load_base_config() -> dict:
    if isinstance(_base_config, dict) and _base_config:
        return _base_config
    # fallback: читаем data/.config.yaml (если connection применил настройки
    # раньше, чем HTTP-сервер сохранил base_config)
    for cfg_path in (
        os.path.join(get_data_dir(), ".config.yaml"),
        "/opt/xiaozhi-esp32-server/data/.config.yaml",
    ):
        if not os.path.exists(cfg_path):
            continue
        try:
            import yaml

            with open(cfg_path, "r", encoding="utf-8") as f:
                return yaml.safe_load(f) or {}
        except Exception:
            continue
    return {}


def _base_llm_cfg() -> dict:
    cfg = _load_base_config()
    section = cfg.get("LLM") if isinstance(cfg.get("LLM"), dict) else {}
    selected = (cfg.get("selected_module") or {}).get("LLM")
    if selected and isinstance(section.get(selected), dict):
        return copy.deepcopy(section[selected])
    for name in ("CascadeOpenAI", "OpenAILLM"):
        if isinstance(section.get(name), dict):
            return copy.deepcopy(section[name])
    for val in section.values():
        if isinstance(val, dict):
            return copy.deepcopy(val)
    return {}


def _pick_base(base: dict, name: str) -> str:
    val = base.get(name)
    return str(val).strip() if val else ""


def _effective_llm_cfg(model_override: Optional[str] = None) -> dict:
    base = _base_llm_cfg()
    st = _ensure_initialized()
    overlay = st.get("global", {}).get("llm") or {}
    cfg = copy.deepcopy(base)
    if not isinstance(cfg, dict):
        cfg = {}

    primary = str(overlay.get("primary_model") or "").strip() or str(base.get("primary_model") or "")
    if model_override:
        primary = str(model_override).strip()
    if primary:
        cfg["primary_model"] = primary

    chain = overlay.get("fallback_chain")
    if isinstance(chain, list) and chain:
        cleaned = [str(x).strip() for x in chain if str(x).strip()]
        if cleaned:
            cfg["fallback_chain"] = cleaned
    elif "fallback_chain" not in cfg:
        cfg["fallback_chain"] = []

    balancing = str(overlay.get("balancing") or cfg.get("balancing") or "priority").strip().lower()
    if balancing not in ("priority", "round_robin"):
        balancing = "priority"
    cfg["balancing"] = balancing

    if overlay.get("timeout_sec") not in (None, ""):
        try:
            val = float(overlay["timeout_sec"])
            if 1.0 <= val <= 60.0:
                cfg["primary_timeout_sec"] = val
        except (TypeError, ValueError):
            pass

    providers = overlay.get("providers") if isinstance(overlay.get("providers"), dict) else {}
    for prov, meta in _LLM_PROVIDERS.items():
        over = providers.get(prov) if isinstance(providers.get(prov), dict) else {}
        key = str(over.get("api_key") or "").strip()
        if key:
            cfg[meta["key_field"]] = key
        # мусор/незаполненный URL (например, текст подписи) игнорируем
        url = _valid_http_url(over.get("base_url"))
        if url:
            cfg[meta["url_field"]] = url
    custom = {}
    for pid, meta in _custom_providers_overlay(overlay).items():
        entry = {"base_url": meta["base_url"], "api_key": meta["api_key"]}
        if meta.get("project"):
            entry["project"] = meta["project"]
        t = meta.get("timeout_sec")
        if t not in (None, ""):
            try:
                tv = float(t)
                if 1.0 <= tv <= 120.0:
                    entry["timeout_sec"] = tv
            except (TypeError, ValueError):
                pass
        custom[pid] = entry
    if custom:
        cfg["custom_providers"] = custom
    else:
        cfg.pop("custom_providers", None)
    return cfg


def _mask_secret(value: str) -> str:
    s = str(value or "")
    if not s:
        return ""
    if len(s) <= 8:
        return "•" * len(s)
    return s[:4] + "…" + s[-4:]


def get_llm_view() -> dict:
    base = _base_llm_cfg()
    st = _ensure_initialized()
    overlay = st.get("global", {}).get("llm") or {}
    providers_out = {}
    for prov, meta in _LLM_PROVIDERS.items():
        over = (overlay.get("providers") or {}).get(prov) or {}
        base_key = _pick_base(base, meta["key_field"]) or os.getenv(meta["key_field"].upper(), "")
        overlay_key = str(over.get("api_key") or "").strip()
        eff_key = overlay_key or base_key
        overlay_url = _valid_http_url(over.get("base_url"))
        providers_out[prov] = {
            "title": meta["title"],
            "key_field": meta["key_field"],
            "url_field": meta["url_field"],
            "base_url": overlay_url or _pick_base(base, meta["url_field"]) or meta["default_url"],
            "has_key": bool(eff_key),
            "key_mask": _mask_secret(eff_key),
            "key_source": "site" if overlay_key else ("config" if base_key else "none"),
            "custom": False,
        }
    model_names = dict(MODEL_NAMES)
    for pid, meta in _custom_providers_overlay(overlay).items():
        eff_key = meta["api_key"]
        providers_out[pid] = {
            "title": meta["title"],
            "key_field": "",
            "url_field": "",
            "base_url": meta["base_url"],
            "has_key": bool(eff_key),
            "key_mask": _mask_secret(eff_key),
            "key_source": "site" if eff_key else "none",
            "custom": True,
            "project": meta.get("project") or "",
            "timeout_sec": meta.get("timeout_sec") or "",
        }
        # Подсказки моделей для datalist в админке (device override/primary).
        if pid == "yandex":
            folder = meta.get("project") or ""
            if folder:
                model_names[f"yandex:gpt://{folder}/aliceai-llm"] = "Yandex Alice"
                model_names[f"yandex:gpt://{folder}/yandexgpt-5.1"] = "YandexGPT 5.1"
    eff = _effective_llm_cfg()
    chain = eff.get("fallback_chain") if isinstance(eff.get("fallback_chain"), list) else []
    return {
        "primary_model": str(eff.get("primary_model") or ""),
        "fallback_chain": [str(x) for x in chain],
        "balancing": str(eff.get("balancing") or "priority"),
        "timeout_sec": float(eff.get("primary_timeout_sec") or 8.0),
        "providers": providers_out,
        "model_names": model_names,
    }


def save_llm_settings(payload: dict) -> Tuple[bool, str]:
    if not isinstance(payload, dict):
        return False, "ожидается JSON-объект"
    primary = _clean_str(payload.get("primary_model"), 120)
    if not primary:
        return False, "укажите основную модель (primary_model)"
    chain_raw = payload.get("fallback_chain")
    if isinstance(chain_raw, str):
        chain = [x.strip() for x in chain_raw.splitlines()]
    elif isinstance(chain_raw, list):
        chain = [str(x).strip() for x in chain_raw]
    else:
        chain = []
    chain = [x for x in chain if x][:30]
    balancing = str(payload.get("balancing") or "priority").strip().lower()
    if balancing not in ("priority", "round_robin"):
        balancing = "priority"
    try:
        timeout_sec = float(payload.get("timeout_sec", 8.0))
    except (TypeError, ValueError):
        return False, "таймаут должен быть числом"
    timeout_sec = max(1.0, min(60.0, timeout_sec))

    st = _ensure_initialized()
    with _lock:
        old = ((st.get("global", {}).get("llm") or {}).get("providers") or {})
        providers = {}
        incoming = payload.get("providers") if isinstance(payload.get("providers"), dict) else {}
        for prov in _LLM_PROVIDERS:
            inc = incoming.get(prov) if isinstance(incoming.get(prov), dict) else {}
            prev = old.get(prov) if isinstance(old.get(prov), dict) else {}
            api_key = str(inc.get("api_key") or "").strip()
            if not api_key:
                api_key = str(prev.get("api_key") or "")
            if inc.get("clear_key") is True:
                api_key = ""
            base_url = _valid_http_url(inc.get("base_url"))
            if not base_url:
                base_url = _valid_http_url(prev.get("base_url"))
            providers[prov] = {"api_key": api_key, "base_url": base_url}
        custom_added = 0
        for prov, inc in incoming.items():
            if prov in _LLM_PROVIDERS or not isinstance(inc, dict):
                continue
            pid = str(prov or "").strip().lower()
            if not _CUSTOM_PROVIDER_ID_RE.fullmatch(pid):
                return False, (
                    f"некорректный id провайдера «{prov}»: "
                    "2-24 символа, латиница в нижнем регистре, цифры, _ и -"
                )
            if custom_added >= _MAX_CUSTOM_PROVIDERS:
                return False, f"слишком много пользовательских провайдеров (макс. {_MAX_CUSTOM_PROVIDERS})"
            base_url = _valid_http_url(inc.get("base_url"))
            if not base_url:
                return False, f"для провайдера «{pid}» укажите Base URL (http:// или https://)"
            prev = old.get(pid) if isinstance(old.get(pid), dict) else {}
            api_key = str(inc.get("api_key") or "").strip()
            if not api_key:
                api_key = str(prev.get("api_key") or "")
            if inc.get("clear_key") is True:
                api_key = ""
            timeout_val: Any = ""
            raw_t = inc.get("timeout_sec")
            if raw_t not in (None, ""):
                try:
                    tv = float(raw_t)
                    timeout_val = max(1.0, min(120.0, tv))
                except (TypeError, ValueError):
                    timeout_val = ""
            if "project" in inc:
                project = _clean_str(inc.get("project"), 128)
            else:
                project = _clean_str(prev.get("project"), 128)
            entry = {
                "title": _clean_str(inc.get("title"), 80) or pid,
                "api_key": api_key,
                "base_url": base_url,
                "timeout_sec": timeout_val,
                "custom": True,
            }
            if project:
                entry["project"] = project
            providers[pid] = entry
            custom_added += 1
        st.setdefault("global", {})["llm"] = {
            "primary_model": primary,
            "fallback_chain": chain,
            "balancing": balancing,
            "timeout_sec": timeout_sec,
            "providers": providers,
        }
        _save_state(st)
    return True, "настройки LLM сохранены"


# ---------------------------------------------------------------------------
# global settings / news
# ---------------------------------------------------------------------------

def save_global_settings(payload: dict) -> Tuple[bool, str]:
    if not isinstance(payload, dict):
        return False, "ожидается JSON-объект"
    st = _ensure_initialized()
    with _lock:
        g = st.setdefault("global", {})
        for field, limit in (
            ("assistant_name", 80),
            ("character", 4000),
            ("farewell_phrase", 300),
            ("news_source", 40),
        ):
            if field in payload:
                g[field] = _clean_str(payload.get(field), limit)
        if "voice" in payload:
            ok, val = _clean_voice(payload.get("voice"))
            if not ok:
                return False, val
            g["voice"] = val
        if "tts_rate" in payload:
            ok, val = _clean_tts_rate(payload.get("tts_rate"))
            if not ok:
                return False, val
            g["tts_rate"] = val
        if "tts_express" in payload:
            ok, val = _clean_tts_express(payload.get("tts_express"))
            if not ok:
                return False, val
            g["tts_express"] = val
        _save_state(st)
    return True, "настройки сохранены"


def get_settings_view() -> dict:
    st = _ensure_initialized()
    g = st.get("global") or {}
    devices = sorted(
        (_public_device(d) for d in st.get("devices", {}).values()),
        key=lambda d: d.get("mac") or "",
    )
    seen = sorted(
        (
            {
                "device_id": k,
                "mac": normalize_mac(k),
                "client_id": v.get("client_id") or "",
                "last_seen": v.get("last_seen"),
            }
            for k, v in (st.get("seen") or {}).items()
            if isinstance(v, dict)
        ),
        key=lambda d: d.get("last_seen") or 0,
        reverse=True,
    )
    try:
        from core.skills.news import get_effective_default, list_sources

        news = {"default": get_effective_default(), "sources": list_sources()}
        sources_dropdown = [
            {"key": s.get("key"), "name": s.get("name")}
            for s in news["sources"]
        ]
    except Exception:
        news = {"default": "", "sources": []}
        sources_dropdown = []
    return {
        "global": {
            "assistant_name": str(g.get("assistant_name") or ""),
            "character": str(g.get("character") or ""),
            "farewell_phrase": str(g.get("farewell_phrase") or ""),
            "news_source": str(g.get("news_source") or ""),
            "voice": str(g.get("voice") or ""),
            "tts_rate": str(g.get("tts_rate") or ""),
            "tts_express": str(g.get("tts_express") or ""),
        },
        "tts_voices": [
            {"id": v, "title": t} for v, t in TTS_VOICES
        ],
        "tts_express_options": [
            {"id": v, "title": t} for v, t in TTS_EXPRESS_OPTIONS
        ],
        "tts_rate_min": TTS_RATE_MIN,
        "tts_rate_max": TTS_RATE_MAX,
        "devices": devices,
        "seen": seen,
        "llm": get_llm_view(),
        "news": news,
        "sources": sources_dropdown,
        "users": list_users(),
    }


# ---------------------------------------------------------------------------
# apply to ConnectionHandler
# ---------------------------------------------------------------------------

def apply_to_connection(conn) -> dict:
    """Применяет глобальные + per-MAC настройки к соединению до инициализации
    компонентов. Безопасно: любая ошибка логируется и не рвёт коннект."""
    headers = getattr(conn, "headers", None) or {}
    device_id = headers.get("device-id") or getattr(conn, "device_id", None)
    client_id = headers.get("client-id") or device_id
    record_seen(device_id, client_id)
    eff = effective_for_device(device_id, client_id)

    # 1) Характер / имя ассистента -> системный промпт
    base_prompt = conn.config.get("prompt") or _DEFAULT_BASE_PROMPT
    addons = []
    if eff.get("assistant_name"):
        addons.append(
            f"Тебя зовут {eff['assistant_name']}. Представляйся этим именем."
        )
    if eff.get("character"):
        addons.append(f"Характер и манера общения: {eff['character']}")
    if addons:
        # Характер/имя из админки заменяют дефолтную личность из config.yaml
        # (китайский «小智»): иначе модель (особенно Alice/Yandex) цепляется
        # за неё и отвечает по-китайски «я小智». Основа — нейтральный
        # русский помощник + характер из настроек.
        conn.config["prompt"] = _DEFAULT_BASE_PROMPT + "\n\n" + "\n".join(addons)
    elif not str(base_prompt).strip():
        conn.config["prompt"] = _DEFAULT_BASE_PROMPT

    # Язык ответов для prompt_manager.build_enhanced_prompt (agent-base-prompt
    # подставляет {{language}} из TTS-секции; без этого там «中文»).
    tts_voice = ""
    tts_rate = _tts_rate_float(eff.get("tts_rate"), 1.0)
    tts_express = _tts_express_float(eff.get("tts_express"), 1.0)
    try:
        sel_tts = (conn.config.get("selected_module") or {}).get("TTS")
        tts_cfg = (conn.config.get("TTS") or {}).get(sel_tts) if sel_tts else None
        if isinstance(tts_cfg, dict):
            tts_cfg["language"] = "русский"
            tts_cfg["tts_rate"] = tts_rate
            tts_cfg["tts_express"] = tts_express
            voice = str(eff.get("voice") or "").strip().lower()
            if voice in TTS_VOICE_IDS:
                tts_cfg["private_voice"] = voice
                tts_voice = voice
            else:
                tts_voice = str(tts_cfg.get("speaker") or "").strip().lower()
    except Exception:
        pass
    if tts_voice not in TTS_VOICE_IDS:
        tts_voice = "kseniya"
    conn.farewell_voice = tts_voice
    conn.farewell_rate = tts_rate
    conn.farewell_express = tts_express

    # 2) Фраза прощания: instruct LLM при закрытии по тишине + детект закрытия
    phrase = eff.get("farewell_phrase") or ""
    if phrase:
        conn.config["end_prompt"] = {
            "enable": True,
            "prompt": (
                "Попрощайся коротко, тепло и естественно по-русски, "
                f"сказав именно эту фразу: «{phrase}»."
            ),
        }
        conn.farewell_phrase = phrase
        try:
            from core import tts_cache

            tts_cache.schedule_farewell_pregen(
                phrase, tts_voice, conn.config,
                rate=tts_rate, expressiveness=tts_express,
            )
        except Exception:
            pass
    else:
        conn.farewell_phrase = None

    # 3) Источник новостей устройства
    news_src = (eff.get("news_source") or "").strip().lower()
    if news_src:
        try:
            from core.skills.news import get_sources

            if news_src in get_sources():
                conn.news_source_override = news_src
                if not isinstance(conn.config.get("news"), dict):
                    conn.config["news"] = {}
                conn.config["news"]["default_source"] = news_src
        except Exception:
            pass

    # 4) LLM: ключи/приоритет/балансировка (только если есть overlay настроек)
    if eff.get("llm_overlay_present"):
        selected = (conn.config.get("selected_module") or {}).get("LLM")
        if selected and isinstance(conn.config.get("LLM"), dict):
            cfg = eff.get("llm") or {}
            conn.config["LLM"][selected] = cfg
            try:
                from core.utils import llm as llm_utils

                llm_type = cfg.get("type") or selected
                conn.llm = llm_utils.create_instance(llm_type, cfg)
            except Exception as exc:
                try:
                    conn.logger.bind(tag=__name__).warning(
                        f"site_settings: LLM reinit failed: {exc!r}"
                    )
                except Exception:
                    pass

    conn.site_settings_applied = {
        "device_mac": eff.get("device_mac"),
        "assistant_name": eff.get("assistant_name"),
        "has_character": bool(eff.get("character")),
        "farewell_phrase": bool(eff.get("farewell_phrase")),
        "news_source": eff.get("news_source"),
        "model_override": eff.get("model_override"),
        "voice": eff.get("voice"),
        "tts_rate": tts_rate,
        "tts_express": tts_express,
    }
    try:
        conn.logger.bind(tag=__name__).info(
            f"site_settings applied: {conn.site_settings_applied}"
        )
    except Exception:
        pass
    return eff
