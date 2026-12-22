# -*- coding: utf-8 -*-
"""Администрирование памяти устройства (data/.memory.yaml).

Провайдер памяти mem_local_short хранит для каждого role_id (MAC устройства)
JSON-строку «памяти». Модуль даёт просмотр, правку, удаление записи и полную
очистку. После любой правки обновляется маркер .memory_admin_ts — активные
сессии перечитывают файл и не перезаписывают правки старой памятью.
"""
import json
import os
import threading
import time
from typing import Any, Dict, List, Tuple

import yaml

from core import site_settings

_lock = threading.RLock()
MEMORY_FILENAME = ".memory.yaml"
MARKER_FILENAME = ".memory_admin_ts"


def memory_path() -> str:
    return os.path.join(site_settings.get_data_dir(), MEMORY_FILENAME)


def marker_path() -> str:
    return os.path.join(site_settings.get_data_dir(), MARKER_FILENAME)


def _touch_marker() -> None:
    try:
        path = marker_path()
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(str(time.time()))
        os.utime(path, None)
    except Exception:
        pass


def _load_raw() -> Dict[str, Any]:
    path = memory_path()
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _save_raw(data: Dict[str, Any]) -> None:
    path = memory_path()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        yaml.safe_dump(
            data,
            fh,
            allow_unicode=True,
            sort_keys=False,
            default_flow_style=False,
        )
    os.replace(tmp, path)
    _touch_marker()


def _pretty(content: Any) -> Tuple[str, bool]:
    """Вернуть (текст для редактирования, is_json)."""
    if isinstance(content, str):
        text = content.strip()
        if not text:
            return "", False
        try:
            obj = json.loads(text)
        except Exception:
            return text, False
        try:
            return json.dumps(obj, ensure_ascii=False, indent=2), True
        except Exception:
            return text, False
    if isinstance(content, (dict, list)):
        try:
            return json.dumps(content, ensure_ascii=False, indent=2), True
        except Exception:
            return str(content), False
    return str(content or ""), False


def _device_label(role_id: str) -> str:
    try:
        dev = site_settings.find_device(role_id)
    except Exception:
        dev = None
    if isinstance(dev, dict):
        name = str(dev.get("name") or "").strip()
        if name:
            return name
    return ""


def list_entries() -> List[Dict[str, Any]]:
    with _lock:
        data = _load_raw()
        out: List[Dict[str, Any]] = []
        for role_id in sorted(data.keys()):
            raw = data.get(role_id)
            pretty, is_json = _pretty(raw)
            rid = str(role_id)
            out.append(
                {
                    "role_id": rid,
                    "device_name": _device_label(rid),
                    "content": pretty,
                    "is_json": is_json,
                    "chars": len(pretty),
                }
            )
        out.sort(key=lambda item: (item["device_name"] or item["role_id"]).lower())
        return out


def save_entry(role_id: Any, content: Any) -> Tuple[bool, str]:
    rid = str(role_id or "").strip()
    if not rid:
        return False, "не указан role_id (MAC устройства)"
    text = str(content if content is not None else "").strip()
    if text and text[0] in "{[":
        try:
            obj = json.loads(text)
        except Exception as exc:
            return False, f"некорректный JSON: {exc}"
        text = json.dumps(obj, ensure_ascii=False)
    with _lock:
        data = _load_raw()
        if text:
            data[rid] = text
        else:
            data.pop(rid, None)
        _save_raw(data)
    return True, "память сохранена"


def delete_entry(role_id: Any) -> bool:
    rid = str(role_id or "").strip()
    if not rid:
        return False
    with _lock:
        data = _load_raw()
        if rid not in data:
            return False
        data.pop(rid, None)
        _save_raw(data)
    return True


def clear_all() -> int:
    with _lock:
        data = _load_raw()
        count = len(data)
        _save_raw({})
    return count
