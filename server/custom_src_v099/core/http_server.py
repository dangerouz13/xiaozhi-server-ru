import asyncio
import json
import time
import aiohttp
from aiohttp import web
from config.logger import setup_logging
from core.api.ota_handler import OTAHandler
from core.api.vision_handler import VisionHandler
from core.admin_ui import ADMIN_HTML
from core import (
    memory_admin,
    site_settings,
    tasks_runtime,
    tasks_store,
    tts_cache,
    voiceprint_admin,
)

TAG = __name__

NEWS_ADMIN_HTML = """<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Источники новостей</title>
<style>
body{background:#14161a;color:#e6e6e6;font-family:system-ui,Arial,sans-serif;margin:0;padding:24px}
.wrap{max-width:640px;margin:0 auto}
h1{font-size:20px}
.hint{color:#8a919e;font-size:13px}
.src{display:flex;align-items:center;gap:10px;padding:10px 12px;margin:6px 0;background:#1e2126;border:1px solid #2c313a;border-radius:8px}
.src input{accent-color:#4f8cff}
.name{font-weight:600;white-space:nowrap}
.url{color:#8a919e;font-size:12px;word-break:break-all;flex:1}
.tag{font-size:11px;color:#8a919e;border:1px solid #2c313a;border-radius:4px;padding:1px 5px;white-space:nowrap}
button{background:#2c313a;border:1px solid #3a4150;color:#e6e6e6;border-radius:6px;padding:6px 10px;cursor:pointer}
button:hover{background:#3a4150}
.del{color:#e07a7a}
form{background:#1e2126;border:1px solid #2c313a;border-radius:8px;padding:12px;margin-top:16px;display:grid;gap:8px}
input{background:#14161a;border:1px solid #2c313a;color:#e6e6e6;border-radius:6px;padding:8px}
#status{margin-top:12px;min-height:20px;font-size:14px;color:#9fd49f}
#status.err{color:#e07a7a}
</style>
</head>
<body><div class="wrap">
<h1>Источники новостей</h1>
<p class="hint">Радио-кнопка — источник по умолчанию (используется, когда источник не назван в запросе).
Изменения применяются сразу и сохраняются в data/news_sources.json — переживают пересборку образа.</p>
<div id="list"></div>
<form id="addform">
<div>Добавить свой RSS-источник</div>
<input id="f_name" type="text" placeholder="Название (1-30 символов)" maxlength="30" required>
<input id="f_url" type="url" placeholder="https://example.com/rss" required>
<input id="f_count" type="number" min="1" max="20" placeholder="Count 1-20 (необязательно)">
<button type="submit">Добавить</button>
</form>
<div id="status"></div>
</div>
<script>
var KEY = new URLSearchParams(location.search).get('key') || localStorage.getItem('newsAdminKey') || '';
function status(msg, err){ var s=document.getElementById('status'); s.textContent=msg; s.className=err?'err':''; }
function refresh(){
  fetch('/news/sources').then(function(r){return r.json();}).then(function(data){
    var list=document.getElementById('list'); list.innerHTML='';
    data.sources.forEach(function(s){
      var row=document.createElement('div'); row.className='src';
      var radio=document.createElement('input'); radio.type='radio'; radio.name='def'; radio.value=s.key;
      radio.checked=(s.key===data.default);
      radio.onchange=function(){ post({default:s.key}); };
      row.appendChild(radio);
      var n=document.createElement('span'); n.className='name'; n.textContent=s.name; row.appendChild(n);
      var u=document.createElement('span'); u.className='url'; u.textContent=s.url; row.appendChild(u);
      var tag=document.createElement('span'); tag.className='tag';
      tag.textContent=s.builtin?'встроенный':('свой'+(s.count?(' x'+s.count):''));
      row.appendChild(tag);
      if(!s.builtin){
        var b=document.createElement('button'); b.className='del'; b.textContent='Удалить';
        b.onclick=function(){ if(confirm('Удалить источник \\u00ab'+s.name+'\\u00bb?')) post({del:s.key}); };
        row.appendChild(b);
      }
      list.appendChild(row);
    });
    if(data.items_per_page){ status('Сейчас читается по '+data.items_per_page+' новостей за выпуск.'); }
  }).catch(function(e){ status('Ошибка загрузки: '+e.message, true); });
}
function api(path, opts){
  opts.headers=Object.assign({'X-Key':KEY}, opts.headers||{});
  return fetch(path, opts).then(function(r){
    if(r.status===401){
      var k=prompt('Нужен ключ администратора (news.admin_key в .config.yaml)');
      if(k){ KEY=k.trim(); localStorage.setItem('newsAdminKey',KEY); return api(path,opts); }
      throw new Error('Ключ не введён');
    }
    return r;
  });
}
function post(body){
  api('/news/sources',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})
    .then(function(r){return r.json();})
    .then(function(data){ if(!data.ok) throw new Error(data.error||'ошибка'); status('Готово: изменения применены и сохранены'); refresh(); })
    .catch(function(e){ status('Ошибка: '+e.message, true); });
}
document.getElementById('addform').onsubmit=function(ev){
  ev.preventDefault();
  var body={add:{name:f_name.value,url:f_url.value}};
  if(f_count.value){ body.add.count=parseInt(f_count.value,10); }
  post(body); f_name.value=''; f_url.value=''; f_count.value='';
};
refresh();
</script>
</body></html>"""


class SimpleHttpServer:
    def __init__(self, config: dict):
        self.config = config
        self.logger = setup_logging()
        self.ota_handler = OTAHandler(config)
        self.vision_handler = VisionHandler(config)
        news_config = config.get("news") if isinstance(config.get("news"), dict) else {}
        self._news_admin_key = str(news_config.get("admin_key") or "").strip()
        try:
            site_settings.init_site_settings(config)
        except Exception as exc:
            self.logger.bind(tag=TAG).warning(f"site_settings init failed: {exc!r}")

    def _get_websocket_url(self, local_ip: str, port: int) -> str:
        server_config = self.config["server"]
        websocket_config = server_config.get("websocket")
        if websocket_config and "你" not in websocket_config:
            return websocket_config
        return f"ws://{local_ip}:{port}/xiaozhi/v1/"

    async def start(self):
        try:
            server_config = self.config["server"]
            read_config_from_api = self.config.get("read_config_from_api", False)
            host = server_config.get("ip", "0.0.0.0")
            port = int(server_config.get("http_port", 8003))

            if port:
                app = web.Application(client_max_size=32 * 1024 * 1024)

                if read_config_from_api:
                    from core.api.shared_mcp_handler import SharedMcpHandler

                    app.router.add_get('/internal/shared-mcp/catalog', SharedMcpHandler(self.config).get,
                                       allow_head=False)
                else:
                    app.add_routes(
                        [
                            web.get("/xiaozhi/ota/", self.ota_handler.handle_get),
                            web.post("/xiaozhi/ota/", self.ota_handler.handle_post),
                            web.options("/xiaozhi/ota/", self.ota_handler.handle_options),
                            web.get(
                                "/xiaozhi/ota/download/{filename}",
                                self.ota_handler.handle_download,
                            ),
                            web.options(
                                "/xiaozhi/ota/download/{filename}",
                                self.ota_handler.handle_options,
                            ),
                        ]
                    )
                app.add_routes(
                    [
                        web.get("/mcp/vision/explain", self.vision_handler.handle_get),
                        web.post(
                            "/mcp/vision/explain", self.vision_handler.handle_post
                        ),
                        web.options(
                            "/mcp/vision/explain", self.vision_handler.handle_options
                        ),
                    ]
                )
                app.add_routes(
                    [
                        web.get("/news/source", self.handle_news_source_page),
                        web.get("/news/sources", self.handle_news_sources_get),
                        web.post("/news/sources", self.handle_news_sources_post),
                        web.get("/music/categories", self.handle_music_categories),
                        web.get("/music/tracks", self.handle_music_tracks),
                        web.post("/music/wave/start", self.handle_music_wave_start),
                        web.post("/music/wave/like", self.handle_music_wave_like),
                        web.post("/music/wave/dislike", self.handle_music_wave_dislike),
                        web.post("/music/play", self.handle_music_play),
                        web.post("/music/play_query", self.handle_music_play_query),
                        web.post("/music/play_likes", self.handle_music_play_likes),
                        web.post("/music/next", self.handle_music_next),
                        web.post("/music/stop", self.handle_music_stop),
                        web.get("/music/stream/{token}", self.handle_music_stream),
                        web.get("/music/cover", self.handle_music_cover),
                    ]
                )
                app.add_routes(
                    [
                        web.get("/admin", self.handle_admin_page),
                        web.get("/admin/", self.handle_admin_page),
                        web.post("/admin/api/login", self.handle_admin_login),
                        web.post("/admin/api/logout", self.handle_admin_logout),
                        web.get("/admin/api/me", self.handle_admin_me),
                        web.post("/admin/api/password", self.handle_admin_password),
                        web.get("/admin/api/settings", self.handle_admin_settings_get),
                        web.post("/admin/api/settings", self.handle_admin_settings_post),
                        web.post("/admin/api/device", self.handle_admin_device_post),
                        web.post("/admin/api/tts/preview", self.handle_admin_tts_preview),
                        web.post("/admin/api/llm", self.handle_admin_llm_post),
                        web.post("/admin/api/news", self.handle_admin_news_post),
                        web.get("/admin/api/memory", self.handle_admin_memory_get),
                        web.post("/admin/api/memory", self.handle_admin_memory_post),
                        web.get("/admin/api/voices", self.handle_admin_voices_get),
                        web.post("/admin/api/voices", self.handle_admin_voices_upload),
                        web.post(
                            "/admin/api/voices/delete",
                            self.handle_admin_voices_delete,
                        ),
                        web.get("/admin/api/tasks", self.handle_admin_tasks_get),
                        web.post("/admin/api/tasks", self.handle_admin_tasks_post),
                    ]
                )
                app.add_routes(
                    [
                        web.get("/device/tasks", self.handle_device_tasks_get),
                        web.post("/device/tasks", self.handle_device_tasks_post),
                        web.options("/device/tasks", self.handle_device_tasks_options),
                    ]
                )
                if not self._news_admin_key:
                    try:
                        from core.skills.news import read_news_config

                        self._news_admin_key = str(
                            read_news_config().get("admin_key") or ""
                        ).strip()
                    except Exception:
                        pass
                if not self._news_admin_key:
                    self.logger.bind(tag=TAG).warning(
                        "Новости: admin-страница открыта без ключа — "
                        "задайте news.admin_key в data/.config.yaml"
                    )

                runner = web.AppRunner(app)
                await runner.setup()
                site = web.TCPSite(runner, host, port)
                await site.start()
                try:
                    self._tts_prewarm_task = asyncio.create_task(
                        tts_cache.prewarm_previews(self._tera_tts_url())
                    )
                except Exception:
                    pass
                try:
                    tasks_runtime.start_reminder_scheduler()
                except Exception as exc:
                    self.logger.bind(tag=TAG).warning(
                        f"tasks scheduler start failed: {exc!r}"
                    )

                while True:
                    await asyncio.sleep(3600)
        except Exception as exc:
            self.logger.bind(tag=TAG).error(f"HTTP服务器启动失败: {exc}")
            import traceback

            self.logger.bind(tag=TAG).error(f"错误堆栈: {traceback.format_exc()}")
            raise

    # --- Админка сайта: пользователи, устройства, LLM, новости ------------

    _ADMIN_COOKIE = "xz_admin"

    def _admin_user(self, request):
        token = request.cookies.get(self._ADMIN_COOKIE) or request.headers.get(
            "X-Admin-Token"
        )
        return site_settings.check_token(token)

    def _admin_unauthorized(self):
        return web.json_response(
            {"ok": False, "error": "unauthorized"},
            status=401,
            headers={"Cache-Control": "no-store"},
        )

    async def handle_admin_page(self, request):
        return web.Response(
            text=ADMIN_HTML,
            content_type="text/html",
            charset="utf-8",
            headers={"Cache-Control": "no-store"},
        )

    async def handle_admin_login(self, request):
        try:
            payload = await request.json()
        except Exception:
            return web.json_response(
                {"ok": False, "error": "ожидается JSON-тело"}, status=400
            )
        username = str((payload or {}).get("login") or "").strip()
        password = str((payload or {}).get("password") or "")
        token = site_settings.verify_login(username, password)
        if not token:
            return web.json_response(
                {"ok": False, "error": "неверный логин или пароль"}, status=401
            )
        resp = web.json_response({"ok": True, "user": username})
        resp.set_cookie(
            self._ADMIN_COOKIE,
            token,
            path="/admin",
            httponly=True,
            samesite="Lax",
            max_age=7 * 24 * 3600,
        )
        return resp

    async def handle_admin_logout(self, request):
        token = request.cookies.get(self._ADMIN_COOKIE) or request.headers.get(
            "X-Admin-Token"
        )
        site_settings.logout_token(token)
        resp = web.json_response({"ok": True})
        resp.del_cookie(self._ADMIN_COOKIE, path="/admin")
        return resp

    async def handle_admin_me(self, request):
        user = self._admin_user(request)
        return web.json_response(
            {"ok": True, "user": user}, headers={"Cache-Control": "no-store"}
        )

    async def handle_admin_password(self, request):
        user = self._admin_user(request)
        if not user:
            return self._admin_unauthorized()
        try:
            payload = await request.json()
        except Exception:
            return web.json_response(
                {"ok": False, "error": "ожидается JSON-тело"}, status=400
            )
        ok, msg = site_settings.change_password(
            user,
            str((payload or {}).get("old_password") or ""),
            str((payload or {}).get("new_password") or ""),
        )
        if not ok:
            return web.json_response({"ok": False, "error": msg}, status=400)
        return web.json_response({"ok": True, "message": msg})

    async def handle_admin_settings_get(self, request):
        if not self._admin_user(request):
            return self._admin_unauthorized()
        try:
            return web.json_response(
                {"ok": True, **site_settings.get_settings_view()},
                headers={"Cache-Control": "no-store"},
            )
        except Exception as exc:
            self.logger.bind(tag=TAG).error(f"admin settings get: {exc!r}")
            return web.json_response(
                {"ok": False, "error": "не удалось прочитать настройки"}, status=500
            )

    async def handle_admin_settings_post(self, request):
        if not self._admin_user(request):
            return self._admin_unauthorized()
        try:
            payload = await request.json()
        except Exception:
            return web.json_response(
                {"ok": False, "error": "ожидается JSON-тело"}, status=400
            )
        ok, msg = site_settings.save_global_settings(payload)
        if not ok:
            return web.json_response({"ok": False, "error": msg}, status=400)
        return web.json_response({"ok": True, "message": msg})

    def _tera_tts_url(self) -> str:
        return tts_cache.resolve_tera_tts_url(self.config)

    async def handle_admin_tts_preview(self, request):
        if not self._admin_user(request):
            return self._admin_unauthorized()
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        payload = payload if isinstance(payload, dict) else {}
        voice = str(payload.get("voice") or "").strip().lower()
        if voice not in site_settings.TTS_VOICE_IDS:
            voice = tts_cache.DEFAULT_VOICE
        text = str(
            payload.get("text") or tts_cache.DEFAULT_PREVIEW_TEXT
        ).strip()[:200] or tts_cache.DEFAULT_PREVIEW_TEXT
        try:
            rate = float(payload.get("rate") or tts_cache.DEFAULT_RATE)
        except (TypeError, ValueError):
            rate = tts_cache.DEFAULT_RATE
        try:
            express = float(
                payload.get("expressiveness") or tts_cache.DEFAULT_EXPRESS
            )
        except (TypeError, ValueError):
            express = tts_cache.DEFAULT_EXPRESS
        rate = max(0.65, min(1.55, rate))
        express = max(0.0, min(2.0, express))
        url = self._tera_tts_url()
        try:
            cache_path = tts_cache.preview_cache_path(voice, text, rate, express)
            if not tts_cache.is_cache_ready(cache_path):
                await tts_cache.ensure_preview_cached(
                    voice, text, url, rate=rate, expressiveness=express
                )
            with open(cache_path, "rb") as fh:
                data = fh.read()
            if not data:
                raise RuntimeError("пустой файл кэша примера голоса")
            return web.Response(
                body=data,
                content_type="audio/mpeg",
                headers={"Cache-Control": "no-store"},
            )
        except Exception as exc:
            self.logger.bind(tag=TAG).warning(f"tts preview error: {exc!r}")
            return web.json_response(
                {"ok": False, "error": "не удалось получить пример голоса"},
                status=502,
                headers={"Cache-Control": "no-store"},
            )

    async def handle_admin_device_post(self, request):
        if not self._admin_user(request):
            return self._admin_unauthorized()
        try:
            payload = await request.json()
        except Exception:
            return web.json_response(
                {"ok": False, "error": "ожидается JSON-тело"}, status=400
            )
        if not isinstance(payload, dict):
            return web.json_response(
                {"ok": False, "error": "ожидается JSON-объект"}, status=400
            )
        action = str(payload.get("action") or "save")
        if action == "delete":
            existed = site_settings.delete_device(payload.get("mac"))
            if not existed:
                return web.json_response(
                    {"ok": False, "error": "устройство не найдено"}, status=404
                )
            return web.json_response({"ok": True})
        if action == "save":
            ok, res = site_settings.save_device(payload)
            if not ok:
                return web.json_response({"ok": False, "error": res}, status=400)
            return web.json_response({"ok": True, "device": res})
        return web.json_response(
            {"ok": False, "error": "неизвестное действие"}, status=400
        )

    async def handle_admin_llm_post(self, request):
        if not self._admin_user(request):
            return self._admin_unauthorized()
        try:
            payload = await request.json()
        except Exception:
            return web.json_response(
                {"ok": False, "error": "ожидается JSON-тело"}, status=400
            )
        ok, msg = site_settings.save_llm_settings(payload)
        if not ok:
            return web.json_response({"ok": False, "error": msg}, status=400)
        return web.json_response({"ok": True, "message": msg})

    async def handle_admin_news_post(self, request):
        if not self._admin_user(request):
            return self._admin_unauthorized()
        from core.skills.news import (
            add_source,
            is_builtin_source,
            remove_source,
            save_overlay,
            set_default_source,
        )

        try:
            payload = await request.json()
        except Exception:
            return web.json_response(
                {"ok": False, "error": "ожидается JSON-тело"}, status=400
            )
        if not isinstance(payload, dict):
            return web.json_response(
                {"ok": False, "error": "ожидается JSON-объект"}, status=400
            )
        actions = [name for name in ("default", "add", "del") if name in payload]
        if len(actions) != 1:
            return web.json_response(
                {"ok": False, "error": "нужно ровно одно поле: default, add или del"},
                status=400,
            )
        try:
            action = actions[0]
            if action == "default":
                if not set_default_source(payload["default"]):
                    return web.json_response(
                        {"ok": False, "error": "источник не найден"}, status=400
                    )
            elif action == "add":
                entry = payload["add"]
                if not isinstance(entry, dict):
                    return web.json_response(
                        {"ok": False, "error": "add: объект {name, url, count?}"},
                        status=400,
                    )
                add_source(entry.get("name"), entry.get("url"), entry.get("count"))
            else:
                if is_builtin_source(payload.get("del")):
                    return web.json_response(
                        {"ok": False, "error": "встроенный источник удалить нельзя"},
                        status=400,
                    )
                if not remove_source(payload.get("del")):
                    return web.json_response(
                        {"ok": False, "error": "источник не найден"}, status=404
                    )
            save_overlay()
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:
            self.logger.bind(tag=TAG).error(f"admin news: {exc!r}")
            return web.json_response(
                {"ok": False, "error": "не удалось сохранить источник"}, status=500
            )
        return web.json_response({"ok": True})

    # --- Память (история общения) и голоса (voiceprint) ---------------------

    async def handle_admin_memory_get(self, request):
        if not self._admin_user(request):
            return self._admin_unauthorized()
        try:
            entries = memory_admin.list_entries()
        except Exception as exc:
            self.logger.bind(tag=TAG).error(f"admin memory get: {exc!r}")
            return web.json_response(
                {"ok": False, "error": "не удалось прочитать память"}, status=500
            )
        return web.json_response(
            {"ok": True, "entries": entries}, headers={"Cache-Control": "no-store"}
        )

    async def handle_admin_memory_post(self, request):
        if not self._admin_user(request):
            return self._admin_unauthorized()
        try:
            payload = await request.json()
        except Exception:
            return web.json_response(
                {"ok": False, "error": "ожидается JSON-тело"}, status=400
            )
        if not isinstance(payload, dict):
            return web.json_response(
                {"ok": False, "error": "ожидается JSON-объект"}, status=400
            )
        action = str(payload.get("action") or "save")
        try:
            if action == "save":
                ok, msg = memory_admin.save_entry(
                    payload.get("role_id"), payload.get("content")
                )
                if not ok:
                    return web.json_response(
                        {"ok": False, "error": msg}, status=400
                    )
                return web.json_response({"ok": True, "message": msg})
            if action == "delete":
                if not memory_admin.delete_entry(payload.get("role_id")):
                    return web.json_response(
                        {"ok": False, "error": "запись не найдена"}, status=404
                    )
                return web.json_response({"ok": True, "message": "удалено"})
            if action == "clear":
                count = memory_admin.clear_all()
                return web.json_response(
                    {"ok": True, "message": f"очищено записей: {count}"}
                )
        except Exception as exc:
            self.logger.bind(tag=TAG).error(f"admin memory post: {exc!r}")
            return web.json_response(
                {"ok": False, "error": "не удалось сохранить память"}, status=500
            )
        return web.json_response(
            {"ok": False, "error": "неизвестное действие"}, status=400
        )

    def _local_asr_base_url(self) -> str:
        try:
            sel_asr = (self.config.get("selected_module") or {}).get("ASR") or "LocalASR"
            asr_cfg = ((self.config.get("ASR") or {}).get(sel_asr) or {})
            return voiceprint_admin.base_url_from_url(asr_cfg.get("url"))
        except Exception:
            return voiceprint_admin.base_url_from_url(None)

    async def handle_admin_voices_get(self, request):
        if not self._admin_user(request):
            return self._admin_unauthorized()
        base = self._local_asr_base_url()
        ok, res = await voiceprint_admin.list_voices(base)
        if not ok:
            return web.json_response(
                {
                    "ok": True,
                    "voices": [],
                    "available": False,
                    "error": str(res),
                },
                headers={"Cache-Control": "no-store"},
            )
        return web.json_response(
            {"ok": True, "voices": res, "available": True},
            headers={"Cache-Control": "no-store"},
        )

    async def handle_admin_voices_upload(self, request):
        if not self._admin_user(request):
            return self._admin_unauthorized()
        fields = {}
        file_bytes = None
        filename = "voice.wav"
        content_type = "application/octet-stream"
        try:
            reader = await request.multipart()
        except Exception:
            return web.json_response(
                {"ok": False, "error": "ожидается multipart/form-data"}, status=400
            )
        while True:
            part = await reader.next()
            if part is None:
                break
            if part.name == "file":
                filename = part.filename or filename
                content_type = part.headers.get("Content-Type") or content_type
                buf = bytearray()
                while True:
                    chunk = await part.read_chunk(64 * 1024)
                    if not chunk:
                        break
                    buf.extend(chunk)
                    if len(buf) > 25 * 1024 * 1024:
                        return web.json_response(
                            {"ok": False, "error": "файл больше 25 МБ"}, status=400
                        )
                file_bytes = bytes(buf)
            else:
                try:
                    fields[part.name] = await part.text()
                except Exception:
                    fields[part.name] = ""
        ok, name = voiceprint_admin.clean_name(fields.get("name"))
        if not ok:
            return web.json_response({"ok": False, "error": name}, status=400)
        description = voiceprint_admin.clean_description(fields.get("description"))
        if not file_bytes:
            return web.json_response(
                {"ok": False, "error": "не выбран аудиофайл"}, status=400
            )
        ok, res = await voiceprint_admin.add_voice(
            self._local_asr_base_url(),
            name,
            description,
            file_bytes,
            filename=filename,
            content_type=content_type,
        )
        if not ok:
            return web.json_response(
                {"ok": False, "error": str(res)}, status=400
            )
        return web.json_response(
            {"ok": True, "message": f"голос «{name}» добавлен", "voice": res}
        )

    async def handle_admin_voices_delete(self, request):
        if not self._admin_user(request):
            return self._admin_unauthorized()
        try:
            payload = await request.json()
        except Exception:
            return web.json_response(
                {"ok": False, "error": "ожидается JSON-тело"}, status=400
            )
        ok, name = voiceprint_admin.clean_name(
            (payload or {}).get("name") if isinstance(payload, dict) else ""
        )
        if not ok:
            return web.json_response({"ok": False, "error": name}, status=400)
        ok, res = await voiceprint_admin.delete_voice(
            self._local_asr_base_url(), name
        )
        if not ok:
            return web.json_response({"ok": False, "error": str(res)}, status=404)
        return web.json_response({"ok": True, "message": f"голос «{name}» удалён"})

    # --- Задачи и напоминания (админка + API устройства) --------------------

    @staticmethod
    def _tasks_parse_ts(value, field="time"):
        if value is None or value == "":
            return None
        ts = tasks_store.parse_ts(value)
        if ts is None:
            raise ValueError(f"неверное время в поле {field}")
        return ts

    def _device_mac_from_request(self, request, payload=None):
        raw = ""
        if isinstance(payload, dict):
            raw = payload.get("device_mac") or ""
        if not raw:
            raw = (
                request.headers.get("X-Device-MAC")
                or request.headers.get("X-Device-Id")
                or request.query.get("device_mac")
                or ""
            )
        return tasks_store.normalize_device_key(raw)

    def _device_tasks_allowed(self, request, device_key):
        token = (
            request.headers.get("X-Tasks-Token")
            or request.query.get("token")
            or ""
        )
        if token and tasks_store.verify_device_token(token, device_key):
            return True
        # Устройство, уже известное серверу (настроено в админке или
        # подключалось по WS), допускается без ручного ввода токена.
        if not device_key:
            return False
        try:
            from core import site_settings

            return bool(site_settings.is_known_device(device_key))
        except Exception:
            return False

    async def handle_admin_tasks_get(self, request):
        if not self._admin_user(request):
            return self._admin_unauthorized()
        try:
            view = site_settings.get_settings_view()
            devices = [
                {"mac": d.get("mac"), "name": d.get("name") or ""}
                for d in (view.get("devices") or [])
                if d.get("mac")
            ]
        except Exception:
            devices = []
        return web.json_response(
            {
                "ok": True,
                "tasks": tasks_store.list_tasks(),
                "devices": devices,
                "device_token": tasks_store.get_default_token(),
                "now": int(time.time()),
            },
            headers={"Cache-Control": "no-store"},
        )

    async def handle_admin_tasks_post(self, request):
        if not self._admin_user(request):
            return self._admin_unauthorized()
        try:
            payload = await request.json()
        except Exception:
            return web.json_response(
                {"ok": False, "error": "ожидается JSON-тело"}, status=400
            )
        if not isinstance(payload, dict):
            return web.json_response(
                {"ok": False, "error": "ожидается JSON-объект"}, status=400
            )
        action = str(payload.get("action") or "add").lower()
        try:
            if action == "add":
                title = str(payload.get("title") or "").strip()
                if not title:
                    return web.json_response(
                        {"ok": False, "error": "укажите название задачи"}, status=400
                    )
                due = self._tasks_parse_ts(payload.get("due"), "due")
                remind = self._tasks_parse_ts(payload.get("remind_at"), "remind_at")
                task = tasks_store.add_task(
                    title,
                    due=due,
                    remind_at=remind,
                    device_mac=payload.get("device_mac"),
                    source="web",
                    repeat=payload.get("repeat"),
                )
                if not task:
                    return web.json_response(
                        {"ok": False, "error": "не удалось добавить задачу"},
                        status=400,
                    )
                return web.json_response(
                    {"ok": True, "task": task, "message": "задача добавлена"}
                )
            if action == "update":
                fields = {}
                if "title" in payload:
                    fields["title"] = payload.get("title")
                if "due" in payload:
                    fields["due"] = self._tasks_parse_ts(payload.get("due"), "due")
                if "remind_at" in payload:
                    fields["remind_at"] = self._tasks_parse_ts(
                        payload.get("remind_at"), "remind_at"
                    )
                if "device_mac" in payload:
                    fields["device_mac"] = payload.get("device_mac")
                if "done" in payload:
                    fields["done"] = bool(payload.get("done"))
                if "calendar_event_id" in payload:
                    fields["calendar_event_id"] = payload.get("calendar_event_id")
                if "repeat" in payload:
                    fields["repeat"] = payload.get("repeat")
                task = tasks_store.update_task(payload.get("id"), **fields)
                if not task:
                    return web.json_response(
                        {"ok": False, "error": "задача не найдена"}, status=404
                    )
                return web.json_response(
                    {"ok": True, "task": task, "message": "задача сохранена"}
                )
            if action == "done":
                task = tasks_store.update_task(
                    payload.get("id"), done=bool(payload.get("done", True))
                )
                if not task:
                    return web.json_response(
                        {"ok": False, "error": "задача не найдена"}, status=404
                    )
                return web.json_response({"ok": True, "task": task})
            if action == "delete":
                if not tasks_store.delete_task(payload.get("id")):
                    return web.json_response(
                        {"ok": False, "error": "задача не найдена"}, status=404
                    )
                return web.json_response({"ok": True, "message": "удалено"})
            if action == "clear_done":
                count = tasks_store.delete_done()
                return web.json_response(
                    {"ok": True, "message": f"удалено выполненных: {count}"}
                )
            if action == "rotate_token":
                token = tasks_store.rotate_default_token()
                return web.json_response(
                    {"ok": True, "device_token": token, "message": "токен обновлён"}
                )
        except ValueError as exc:
            return web.json_response(
                {"ok": False, "error": str(exc)}, status=400
            )
        except Exception as exc:
            self.logger.bind(tag=TAG).error(f"admin tasks post: {exc!r}")
            return web.json_response(
                {"ok": False, "error": "не удалось сохранить задачу"}, status=500
            )
        return web.json_response(
            {"ok": False, "error": "неизвестное действие"}, status=400
        )

    async def handle_device_tasks_options(self, request):
        resp = web.json_response({"ok": True})
        resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Access-Control-Allow-Headers"] = (
            "Content-Type, X-Tasks-Token, X-Device-MAC, X-Device-Id"
        )
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        return resp

    async def handle_device_tasks_get(self, request):
        device_key = self._device_mac_from_request(request)
        if not self._device_tasks_allowed(request, device_key):
            return web.json_response(
                {"ok": False, "error": "unauthorized"},
                status=401,
                headers={"Cache-Control": "no-store"},
            )
        include_done = str(request.query.get("include_done") or "").lower() in (
            "1",
            "true",
            "yes",
        )
        tasks = tasks_store.list_tasks(
            include_done=include_done, device_mac=device_key or None
        )
        return web.json_response(
            {"ok": True, "tasks": tasks, "now": int(time.time())},
            headers={"Cache-Control": "no-store"},
        )

    async def handle_device_tasks_post(self, request):
        try:
            payload = await request.json()
        except Exception:
            return web.json_response(
                {"ok": False, "error": "ожидается JSON-тело"}, status=400
            )
        if not isinstance(payload, dict):
            return web.json_response(
                {"ok": False, "error": "ожидается JSON-объект"}, status=400
            )
        device_key = self._device_mac_from_request(request, payload)
        if not self._device_tasks_allowed(request, device_key):
            return web.json_response(
                {"ok": False, "error": "unauthorized"},
                status=401,
                headers={"Cache-Control": "no-store"},
            )
        action = str(
            payload.get("action") or ("add" if payload.get("title") else "")
        ).lower()
        try:
            if action == "add":
                title = str(payload.get("title") or "").strip()
                if not title:
                    return web.json_response(
                        {"ok": False, "error": "укажите название задачи"}, status=400
                    )
                due = self._tasks_parse_ts(payload.get("due"), "due")
                remind = self._tasks_parse_ts(payload.get("remind_at"), "remind_at")
                task = tasks_store.add_task(
                    title,
                    due=due,
                    remind_at=remind,
                    device_mac=device_key,
                    source="device",
                    repeat=payload.get("repeat"),
                )
                if not task:
                    return web.json_response(
                        {"ok": False, "error": "не удалось добавить задачу"},
                        status=400,
                    )
                return web.json_response({"ok": True, "task": task})
            if action == "update":
                fields = {}
                if "title" in payload:
                    fields["title"] = payload.get("title")
                if "due" in payload:
                    fields["due"] = self._tasks_parse_ts(payload.get("due"), "due")
                if "remind_at" in payload:
                    fields["remind_at"] = self._tasks_parse_ts(
                        payload.get("remind_at"), "remind_at"
                    )
                if "done" in payload:
                    fields["done"] = bool(payload.get("done"))
                if "repeat" in payload:
                    fields["repeat"] = payload.get("repeat")
                task = tasks_store.update_task(payload.get("id"), **fields)
                if not task:
                    return web.json_response(
                        {"ok": False, "error": "задача не найдена"}, status=404
                    )
                return web.json_response({"ok": True, "task": task})
            if action == "done":
                task = tasks_store.update_task(
                    payload.get("id"), done=bool(payload.get("done", True))
                )
                if not task:
                    return web.json_response(
                        {"ok": False, "error": "задача не найдена"}, status=404
                    )
                return web.json_response({"ok": True, "task": task})
            if action == "delete":
                if not tasks_store.delete_task(payload.get("id")):
                    return web.json_response(
                        {"ok": False, "error": "задача не найдена"}, status=404
                    )
                return web.json_response({"ok": True, "message": "удалено"})
        except ValueError as exc:
            return web.json_response(
                {"ok": False, "error": str(exc)}, status=400
            )
        except Exception as exc:
            self.logger.bind(tag=TAG).error(f"device tasks post: {exc!r}")
            return web.json_response(
                {"ok": False, "error": "не удалось сохранить задачу"}, status=500
            )
        return web.json_response(
            {"ok": False, "error": "неизвестное действие"}, status=400
        )

    # --- Админка источников новостей (скилл core/skills/news.py) -----------

    def _news_request_allowed(self, request) -> bool:
        if not self._news_admin_key:
            return True
        key = request.headers.get("X-Key") or request.query.get("key") or ""
        return key == self._news_admin_key

    async def handle_news_source_page(self, request):
        return web.Response(
            text=NEWS_ADMIN_HTML, content_type="text/html", charset="utf-8"
        )

    async def handle_news_sources_get(self, request):
        from core.skills.news import (
            get_effective_default,
            get_live_items_per_page,
            list_sources,
        )

        payload = {"default": get_effective_default(), "sources": list_sources()}
        items_per_page = get_live_items_per_page()
        if items_per_page is not None:
            payload["items_per_page"] = items_per_page
        return web.json_response(payload)

    async def handle_news_sources_post(self, request):
        from core.skills.news import (
            add_source,
            get_effective_default,
            is_builtin_source,
            list_sources,
            remove_source,
            save_overlay,
            set_default_source,
        )

        if not self._news_request_allowed(request):
            return web.json_response(
                {"ok": False, "error": "неверный ключ (заголовок X-Key или ?key=)"},
                status=401,
            )
        try:
            payload = await request.json()
        except Exception:
            return web.json_response(
                {"ok": False, "error": "ожидается JSON-тело"}, status=400
            )
        if not isinstance(payload, dict):
            return web.json_response(
                {"ok": False, "error": "ожидается JSON-объект"}, status=400
            )
        actions = [name for name in ("default", "add", "del") if name in payload]
        if len(actions) != 1:
            return web.json_response(
                {"ok": False, "error": "нужно ровно одно поле: default, add или del"},
                status=400,
            )
        action = actions[0]
        try:
            if action == "default":
                if not set_default_source(payload["default"]):
                    return web.json_response(
                        {"ok": False, "error": "источник не найден"}, status=400
                    )
            elif action == "add":
                entry = payload["add"]
                if not isinstance(entry, dict):
                    return web.json_response(
                        {"ok": False, "error": "add: объект {name, url, count?}"},
                        status=400,
                    )
                add_source(entry.get("name"), entry.get("url"), entry.get("count"))
            else:
                if is_builtin_source(payload.get("del")):
                    return web.json_response(
                        {"ok": False, "error": "встроенный источник удалить нельзя"},
                        status=400,
                    )
                if not remove_source(payload.get("del")):
                    return web.json_response(
                        {"ok": False, "error": "источник не найден"}, status=400
                    )
            save_overlay()
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:
            self.logger.bind(tag=TAG).error(f"news admin: ошибка записи overlay: {exc!r}")
            return web.json_response(
                {"ok": False, "error": "не удалось сохранить data/news_sources.json"},
                status=500,
            )
        return web.json_response(
            {
                "ok": True,
                "action": action,
                "default": get_effective_default(),
                "sources": list_sources(),
            }
        )

    # --- каталог меню «Музыка» (X-Key = Client-Id устройства) ----------------

    def _music_request_allowed(self, request) -> bool:
        from core.skills.music_catalog import is_client_key_allowed

        key = request.headers.get("X-Key") or ""
        return is_client_key_allowed(key)

    async def handle_music_categories(self, request):
        from core.skills.music_catalog import catalog_sections

        if not self._music_request_allowed(request):
            return web.json_response(
                {"ok": False, "error": "unauthorized"}, status=401,
                headers={"Cache-Control": "no-store"},
            )
        return web.json_response(
            {"ok": True, "sections": catalog_sections()},
            headers={"Cache-Control": "no-store"},
        )

    async def handle_music_tracks(self, request):
        from core.skills.music_catalog import (
            get_section_page,
            is_valid_section,
        )

        if not self._music_request_allowed(request):
            return web.json_response(
                {"ok": False, "error": "unauthorized"}, status=401,
                headers={"Cache-Control": "no-store"},
            )
        section = str(request.query.get("section") or "").strip().lower()
        if not is_valid_section(section):
            return web.json_response(
                {"ok": False, "error": "bad section"}, status=400,
                headers={"Cache-Control": "no-store"},
            )
        offset = request.query.get("offset", "0")
        limit = request.query.get("limit", "16")
        try:
            data = await get_section_page(section, offset=offset, limit=limit)
        except Exception as exc:
            self.logger.bind(tag=TAG).warning(f"music tracks failed: {repr(exc)}")
            return web.json_response(
                {"ok": False, "error": "catalog error"}, status=502,
                headers={"Cache-Control": "no-store"},
            )
        payload = {"ok": True}
        payload.update(data)
        return web.json_response(payload, headers={"Cache-Control": "no-store"})

    # --- локальное воспроизведение «Волна»/«Музыка» (core/skills/local_music.py)

    async def _music_json_body(self, request) -> dict:
        try:
            payload = await request.json()
        except Exception:
            return {}
        return payload if isinstance(payload, dict) else {}

    def _music_unauthorized(self):
        return web.json_response(
            {"ok": False, "error": "unauthorized"}, status=401,
            headers={"Cache-Control": "no-store"},
        )

    def _music_service(self):
        from core.skills.local_music import local_music

        return local_music

    async def _music_run(self, coro):
        try:
            result = await coro
        except Exception as exc:
            self.logger.bind(tag=TAG).warning(f"local music failed: {repr(exc)}")
            result = {"ok": False, "error": "internal error"}
        return web.json_response(result, headers={"Cache-Control": "no-store"})

    async def handle_music_wave_start(self, request):
        if not self._music_request_allowed(request):
            return self._music_unauthorized()
        return await self._music_run(self._music_service().start_wave())

    async def handle_music_wave_like(self, request):
        if not self._music_request_allowed(request):
            return self._music_unauthorized()
        return await self._music_run(self._music_service().like())

    async def handle_music_wave_dislike(self, request):
        if not self._music_request_allowed(request):
            return self._music_unauthorized()
        payload = await self._music_json_body(request)
        return await self._music_run(
            self._music_service().dislike(payload.get("played_sec"))
        )

    async def handle_music_play(self, request):
        if not self._music_request_allowed(request):
            return self._music_unauthorized()
        payload = await self._music_json_body(request)
        section = str(payload.get("section") or "").strip().lower()
        track_id = str(payload.get("track_id") or "").strip()
        return await self._music_run(
            self._music_service().play_section(section, track_id)
        )

    async def handle_music_play_query(self, request):
        if not self._music_request_allowed(request):
            return self._music_unauthorized()
        payload = await self._music_json_body(request)
        query = str(payload.get("query") or "").strip()
        return await self._music_run(self._music_service().play_query(query))

    async def handle_music_play_likes(self, request):
        if not self._music_request_allowed(request):
            return self._music_unauthorized()
        return await self._music_run(self._music_service().play_likes())

    async def handle_music_next(self, request):
        if not self._music_request_allowed(request):
            return self._music_unauthorized()
        payload = await self._music_json_body(request)
        reason = str(payload.get("reason") or "eof")
        return await self._music_run(
            self._music_service().next_track(reason, payload.get("played_sec"))
        )

    async def handle_music_stop(self, request):
        if not self._music_request_allowed(request):
            return self._music_unauthorized()
        payload = await self._music_json_body(request)
        return await self._music_run(
            self._music_service().stop(payload.get("played_sec"))
        )

    async def handle_music_cover(self, request):
        """Прокси обложки: сервер ищет artwork в iTunes/Deezer и отдаёт JPEG
        устройствам по plain HTTP. Формат тела: JSON-строка метаданных
        {"ok":true,"album":"..."} + '\\n' + JPEG-байты.
        """
        if not self._music_request_allowed(request):
            return self._music_unauthorized()
        title = str(request.query.get("title") or "").strip()
        if not title:
            return web.json_response(
                {"ok": False, "error": "bad title"}, status=400,
                headers={"Cache-Control": "no-store"},
            )
        found = await self._music_run_raw(
            self._music_service().cover_for_title(title)
        )
        if not found:
            return web.json_response(
                {"ok": False, "error": "cover not found"}, status=404,
                headers={"Cache-Control": "no-store"},
            )
        album, jpeg = found
        meta = json.dumps(
            {"ok": True, "album": album or ""}, ensure_ascii=False
        ).encode("utf-8")
        return web.Response(
            body=meta + b"\n" + bytes(jpeg or b""),
            headers={
                "Content-Type": "application/octet-stream",
                "Content-Length": str(len(meta) + 1 + len(jpeg or b"")),
                "Cache-Control": "no-store",
            },
        )

    async def _music_run_raw(self, coro):
        try:
            return await coro
        except Exception as exc:
            self.logger.bind(tag=TAG).warning(f"local music failed: {repr(exc)}")
            return None

    async def handle_music_stream(self, request):
        """Прокси MP3-потока Яндекс Музыки для локального RadioPlayer.

        Авторизация — одноразовый токен в пути (его выдал /music/play|next).
        Устройству не нужны HTTPS/редиректы Яндекса: только HTTP к серверу.
        """
        import aiohttp

        token = request.match_info.get("token") or ""
        upstream = self._music_service().resolve_stream(token)
        if not upstream:
            return web.json_response(
                {"ok": False, "error": "not found"}, status=404,
                headers={"Cache-Control": "no-store"},
            )
        # Range-резюм: RadioPlayer после обрыва Wi-Fi докачивает oneshot-трек
        # с места обрыва (Range: bytes=N-), а не начинает его заново.
        start = 0
        range_hdr = (request.headers.get("Range") or "").strip()
        if range_hdr.lower().startswith("bytes="):
            spec = range_hdr[6:].split(",", 1)[0].strip()
            if spec.endswith("-"):
                try:
                    start = max(0, int(spec[:-1]))
                except ValueError:
                    start = 0
            elif "-" in spec:
                first = spec.split("-", 1)[0].strip()
                try:
                    start = max(0, int(first))
                except ValueError:
                    start = 0
        timeout = aiohttp.ClientTimeout(connect=15, sock_read=30)
        resp = None
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                up_headers = {"Accept-Encoding": "identity"}
                if start > 0:
                    up_headers["Range"] = f"bytes={start}-"
                async with session.get(
                    upstream, allow_redirects=True, headers=up_headers,
                ) as up:
                    if up.status == 416:
                        hdrs = {
                            "Cache-Control": "no-store",
                            "Accept-Ranges": "bytes",
                        }
                        cr = up.headers.get("Content-Range")
                        if cr:
                            hdrs["Content-Range"] = cr
                        return web.Response(status=416, headers=hdrs)
                    if up.status not in (200, 206):
                        self.logger.bind(tag=TAG).warning(
                            f"music stream upstream HTTP {up.status}"
                        )
                        return web.json_response(
                            {"ok": False, "error": "upstream error"}, status=502,
                            headers={"Cache-Control": "no-store"},
                        )
                    try:
                        up_len = up.headers.get("Content-Length")
                        up_len_i = int(up_len) if up_len is not None else None
                    except ValueError:
                        up_len_i = None
                    headers = {
                        "Content-Type": "audio/mpeg",
                        "Cache-Control": "no-store",
                        "Accept-Ranges": "bytes",
                    }
                    status = 200
                    skip = 0
                    if start > 0:
                        status = 206
                        if up.status == 206:
                            up_cr = up.headers.get("Content-Range")
                            if up_cr:
                                headers["Content-Range"] = up_cr
                            if up_len_i is not None:
                                headers["Content-Length"] = str(up_len_i)
                        else:
                            # Апстрим проигнорировал Range (200): пропускаем
                            # байты вручную, чтобы не отдать трек с начала.
                            if up_len_i is not None:
                                if start >= up_len_i:
                                    return web.Response(
                                        status=416,
                                        headers={
                                            "Cache-Control": "no-store",
                                            "Accept-Ranges": "bytes",
                                            "Content-Range": f"bytes */{up_len_i}",
                                        },
                                    )
                                headers["Content-Range"] = (
                                    f"bytes {start}-{up_len_i - 1}/{up_len_i}"
                                )
                                headers["Content-Length"] = str(up_len_i - start)
                            else:
                                headers["Content-Range"] = f"bytes {start}-*/*"
                            skip = start
                    elif up_len_i is not None:
                        headers["Content-Length"] = str(up_len_i)
                    resp = web.StreamResponse(status=status, headers=headers)
                    await resp.prepare(request)
                    if skip > 0:
                        remaining = skip
                        async for chunk in up.content.iter_chunked(8192):
                            if remaining > 0:
                                if len(chunk) <= remaining:
                                    remaining -= len(chunk)
                                    continue
                                chunk = chunk[remaining:]
                                remaining = 0
                            await resp.write(chunk)
                    else:
                        async for chunk in up.content.iter_chunked(8192):
                            await resp.write(chunk)
                    await resp.write_eof()
                    return resp
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.logger.bind(tag=TAG).debug(f"music stream closed: {repr(exc)}")
            if resp is not None:
                return resp
            return web.json_response(
                {"ok": False, "error": "stream error"}, status=502,
                headers={"Cache-Control": "no-store"},
            )