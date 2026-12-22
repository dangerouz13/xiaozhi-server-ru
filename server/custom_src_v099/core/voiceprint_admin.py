# -*- coding: utf-8 -*-
"""Управление голосами (voiceprint) через локальный сервис local-asr.

local-asr (FastAPI на хосте, :8091) распознаёт речь (Vosk) и определяет
говорящего (Resemblyzer). Здесь — прокси для админки и получение списка
голосов для подстановки имён/описаний в промпт диалога.
"""
import json
import re
import time
import urllib.parse
from typing import Any, Dict, List, Tuple

import aiohttp

_DEFAULT_BASE = "http://host.docker.internal:8091"
_NAME_RE = re.compile(r"^[A-Za-zА-Яа-яЁё0-9][A-Za-zА-Яа-яЁё0-9 _-]{0,39}$")

# base_url -> (timestamp, [{"name":..., "description":...}, ...])
_cache: Dict[str, Tuple[float, List[Dict[str, str]]]] = {}
_CACHE_TTL = 20.0


def base_url_from_url(asr_url: Any) -> str:
    """Базовый URL local-asr из ASR.LocalASR.url (http://host:8091/transcribe)."""
    url = str(asr_url or "").strip()
    if url.startswith(("http://", "https://")):
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme and parsed.netloc:
            return f"{parsed.scheme}://{parsed.netloc}"
    return _DEFAULT_BASE


def clean_name(value: Any) -> Tuple[bool, str]:
    name = " ".join(str(value or "").strip().split())
    if not _NAME_RE.fullmatch(name):
        return False, "имя голоса: 1-40 символов (буквы, цифры, пробел, _ и -)"
    return True, name


def clean_description(value: Any) -> str:
    return " ".join(str(value or "").strip().split())[:200]


def invalidate(base_url: str) -> None:
    _cache.pop(base_url, None)


def _norm_voices(data: Any) -> List[Dict[str, str]]:
    voices = data.get("voices") if isinstance(data, dict) else data
    if not isinstance(voices, list):
        return []
    out: List[Dict[str, str]] = []
    for item in voices:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        out.append(
            {"name": name, "description": str(item.get("description") or "").strip()}
        )
    out.sort(key=lambda v: v["name"].lower())
    return out


async def _request_json(
    base_url: str, method: str, path: str, timeout: float = 10.0, **kwargs: Any
) -> Tuple[bool, Dict[str, Any]]:
    url = base_url.rstrip("/") + path
    client_timeout = aiohttp.ClientTimeout(total=timeout)
    async with aiohttp.ClientSession(timeout=client_timeout) as session:
        async with session.request(method, url, **kwargs) as resp:
            text = await resp.text()
            try:
                data = json.loads(text)
            except Exception:
                data = {"error": text[:200]}
            if resp.status >= 400:
                detail = data.get("detail") if isinstance(data, dict) else None
                if isinstance(detail, list):
                    detail = "; ".join(str(d.get("msg", d)) for d in detail)
                err = detail or (data.get("error") if isinstance(data, dict) else None)
                return False, {"error": str(err or f"HTTP {resp.status}")}
            return True, data if isinstance(data, dict) else {"data": data}


async def list_voices(base_url: str) -> Tuple[bool, Any]:
    try:
        ok, data = await _request_json(base_url, "GET", "/voices", timeout=8.0)
        if not ok:
            return False, data.get("error", "local-asr недоступен")
        voices = _norm_voices(data)
        _cache[base_url] = (time.time(), voices)
        return True, voices
    except Exception as exc:
        return False, f"local-asr недоступен: {exc!r}"


async def add_voice(
    base_url: str,
    name: str,
    description: str,
    data: bytes,
    filename: str = "voice.wav",
    content_type: str = "application/octet-stream",
) -> Tuple[bool, Any]:
    form = aiohttp.FormData()
    form.add_field("name", name)
    form.add_field("description", description or "")
    form.add_field(
        "file",
        data,
        filename=filename or "voice.wav",
        content_type=content_type or "application/octet-stream",
    )
    try:
        ok, resp = await _request_json(
            base_url, "POST", "/voices", timeout=180.0, data=form
        )
        if not ok:
            return False, resp.get("error", "не удалось добавить голос")
        invalidate(base_url)
        return True, resp
    except Exception as exc:
        return False, f"local-asr недоступен: {exc!r}"


async def delete_voice(base_url: str, name: str) -> Tuple[bool, Any]:
    try:
        ok, resp = await _request_json(
            base_url, "POST", "/voices/delete", timeout=15.0, json={"name": name}
        )
        if not ok:
            return False, resp.get("error", "не удалось удалить голос")
        invalidate(base_url)
        return True, resp
    except Exception as exc:
        return False, f"local-asr недоступен: {exc!r}"


def get_speakers_sync(base_url: str) -> List[str]:
    """Список голосов для dialogue: 'id,name,description' (кэш с TTL)."""
    now = time.time()
    cached = _cache.get(base_url)
    if cached and now - cached[0] < _CACHE_TTL:
        voices = cached[1]
    else:
        try:
            import requests

            resp = requests.get(base_url.rstrip("/") + "/voices", timeout=2)
            if resp.status_code != 200:
                return []
            voices = _norm_voices(resp.json())
            _cache[base_url] = (now, voices)
        except Exception:
            return []
    out: List[str] = []
    for voice in voices:
        name = voice.get("name") or ""
        if not name:
            continue
        desc = voice.get("description") or ""
        out.append(f"{name},{name},{desc}")
    return out
