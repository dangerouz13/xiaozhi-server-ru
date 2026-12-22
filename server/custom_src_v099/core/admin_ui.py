# -*- coding: utf-8 -*-
"""HTML/JS админки xiaozhi (раздаётся core/http_server.py по /admin)."""

ADMIN_HTML = """<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Админка xiaozhi</title>
<style>
*{box-sizing:border-box}
body{background:#12151a;color:#e6e8ec;font-family:system-ui,Arial,sans-serif;margin:0;padding:20px}
.wrap{max-width:1040px;margin:0 auto}
h1{font-size:20px;margin:0 0 4px}
h2{font-size:16px;margin:18px 0 8px}
.hint{color:#8a919e;font-size:13px;line-height:1.4}
.hidden{display:none!important}
.top{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:12px}
.tabs{display:flex;flex-wrap:wrap;gap:6px;margin:12px 0}
.tab{background:#1e2229;border:1px solid #2c323d;color:#cfd4dc;border-radius:8px;padding:8px 12px;cursor:pointer}
.tab.active{background:#2b4a7d;border-color:#4f8cff;color:#fff}
.card{background:#1a1e25;border:1px solid #2a303a;border-radius:10px;padding:14px;margin-bottom:14px}
label{display:block;font-size:12px;color:#9aa3b0;margin:8px 0 4px}
input,textarea,select{width:100%;background:#12151a;border:1px solid #2c323d;color:#e6e8ec;border-radius:6px;padding:8px;font:inherit}
textarea{min-height:84px;resize:vertical}
button{background:#2c323d;border:1px solid #3a4250;color:#e6e8ec;border-radius:6px;padding:7px 11px;cursor:pointer;font:inherit}
button:hover{background:#3a4250}
button.primary{background:#2b5fb8;border-color:#4f8cff;color:#fff}
button.primary:hover{background:#3a6fd0}
button.danger{color:#ffb4b4;border-color:#6a3a3a}
.row{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:10px}
.actions{display:flex;gap:8px;margin-top:12px;flex-wrap:wrap}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{text-align:left;padding:8px 6px;border-bottom:1px solid #262c36;vertical-align:top}
th{color:#8a919e;font-weight:500}
.mono{font-family:ui-monospace,Consolas,monospace;font-size:12px}
#msg{position:fixed;right:16px;bottom:16px;background:#22312a;border:1px solid #3c6b4f;color:#b9e6c8;padding:10px 14px;border-radius:8px;max-width:420px;display:none;z-index:99}
#msg.err{background:#3a1f22;border-color:#7a3b3b;color:#ffc9c9}
.login{max-width:380px;margin:60px auto;background:#1a1e25;border:1px solid #2a303a;border-radius:12px;padding:22px}
.badge{display:inline-block;font-size:11px;color:#9aa3b0;border:1px solid #2c323d;border-radius:4px;padding:1px 5px;margin-left:4px}
</style>
</head>
<body>
<div id="msg"></div>

<div id="login" class="login hidden">
  <h1>Вход в админку</h1>
  <p class="hint">Логин и пароль администратора. Первый запуск: admin / admin (смените пароль в разделе «Аккаунт»).</p>
  <label>Логин</label>
  <input id="l_user" autocomplete="username" value="admin">
  <label>Пароль</label>
  <input id="l_pass" type="password" autocomplete="current-password">
  <div class="actions"><button class="primary" onclick="doLogin()">Войти</button></div>
</div>

<div id="app" class="wrap hidden">
  <div class="top">
    <div><h1>Админка xiaozhi</h1><div class="hint">Устройства по MAC, характер, прощание, новости и LLM.</div></div>
    <div><span id="who" class="hint"></span> <button onclick="doLogout()">Выйти</button></div>
  </div>

  <div class="tabs">
    <button class="tab active" data-tab="devices" onclick="showTab('devices')">Устройства</button>
    <button class="tab" data-tab="global" onclick="showTab('global')">По умолчанию</button>
    <button class="tab" data-tab="news" onclick="showTab('news')">Новости</button>
    <button class="tab" data-tab="llm" onclick="showTab('llm')">LLM</button>
    <button class="tab" data-tab="voices" onclick="showTab('voices')">Голоса</button>
    <button class="tab" data-tab="memory" onclick="showTab('memory')">Память</button>
    <button class="tab" data-tab="tasks" onclick="showTab('tasks')">Задачи</button>
    <button class="tab" data-tab="account" onclick="showTab('account')">Аккаунт</button>
  </div>

  <div id="tab-devices">
    <div class="card">
      <h2 id="dev_form_title">Добавить устройство</h2>
      <div class="row">
        <div><label>MAC-адрес *</label><input id="d_mac" placeholder="aa:bb:cc:dd:ee:ff"></div>
        <div><label>Название устройства</label><input id="d_name" placeholder="Кухня / Спальня"></div>
        <div><label>Имя ассистента</label><input id="d_aname" placeholder="Алиса / Джарвис"></div>
      </div>
      <label>Характер и манера общения (пусто = как в «По умолчанию»)</label>
      <textarea id="d_char" placeholder="Добрый, с чувством юмора, говорит коротко..."></textarea>
      <div class="row">
        <div><label>Фраза прощания</label><input id="d_farewell" placeholder="До новых встреч!"></div>
        <div><label>Источник новостей</label><select id="d_news"></select></div>
        <div><label>Модель LLM (переопределение, пусто = глобальная)</label><input id="d_model" list="models_list" placeholder="gemini-flash-latest"></div>
        <div><label>Голос TTS (пусто = как по умолчанию)</label>
          <div style="display:flex;gap:6px">
            <select id="d_voice" style="flex:1"></select>
            <button type="button" onclick="previewVoice('d_voice')" title="Прослушать выбранный голос">▶</button>
          </div>
        </div>
        <div><label>Скорость речи (0.7–1.4, пусто = по умолчанию)</label>
          <input id="d_rate" type="number" min="0.7" max="1.4" step="0.05" placeholder="1.0"></div>
        <div><label>Интонация (пусто = по умолчанию)</label>
          <select id="d_express"></select></div>
      </div>
      <div class="actions">
        <button class="primary" onclick="saveDevice()">Сохранить устройство</button>
        <button onclick="resetDeviceForm()">Очистить форму</button>
        <button class="danger hidden" id="dev_del_btn" onclick="deleteDevice()">Удалить</button>
      </div>
    </div>
    <div class="card">
      <h2>Зарегистрированные устройства</h2>
      <table><thead><tr><th>MAC</th><th>Название</th><th>Характер</th><th>Прощание</th><th>Новости</th><th>Модель</th><th>Голос</th><th>Темп</th><th>Интонация</th><th>Был в сети</th><th></th></tr></thead>
      <tbody id="dev_rows"></tbody></table>
    </div>
    <div class="card">
      <h2>Обнаруженные устройства</h2>
      <p class="hint">Устройства, подключавшиеся к серверу, но ещё не зарегистрированные в админке.</p>
      <table><thead><tr><th>Device-Id</th><th>Client-Id</th><th>Последний коннект</th><th></th></tr></thead>
      <tbody id="seen_rows"></tbody></table>
    </div>
  </div>

  <div id="tab-global" class="hidden">
    <div class="card">
      <h2>Настройки по умолчанию</h2>
      <p class="hint">Применяются ко всем устройствам, у которых не заданы свои значения.</p>
      <div class="row">
        <div><label>Имя ассистента</label><input id="g_aname"></div>
        <div><label>Фраза прощания</label><input id="g_farewell"></div>
        <div><label>Источник новостей</label><select id="g_news"></select></div>
        <div><label>Голос TTS по умолчанию</label>
          <div style="display:flex;gap:6px">
            <select id="g_voice" style="flex:1"></select>
            <button type="button" onclick="previewVoice('g_voice')" title="Прослушать выбранный голос">▶</button>
          </div>
        </div>
        <div><label>Скорость речи по умолчанию (0.7–1.4, пусто = 1.0)</label>
          <input id="g_rate" type="number" min="0.7" max="1.4" step="0.05" placeholder="1.0"></div>
        <div><label>Интонация по умолчанию</label>
          <select id="g_express"></select></div>
      </div>
      <label>Характер и манера общения</label>
      <textarea id="g_char"></textarea>
      <div class="actions"><button class="primary" onclick="saveGlobal()">Сохранить</button></div>
    </div>
  </div>

  <div id="tab-news" class="hidden">
    <div class="card">
      <h2>Источник новостей по умолчанию</h2>
      <div id="news_srcs"></div>
    </div>
    <div class="card">
      <h2>Добавить RSS-источник</h2>
      <div class="row">
        <div><label>Название (1-30 символов)</label><input id="n_name"></div>
        <div><label>URL RSS</label><input id="n_url" placeholder="https://example.com/rss"></div>
        <div><label>Новостей за выпуск (1-20, необязательно)</label><input id="n_count" type="number" min="1" max="20"></div>
      </div>
      <div class="actions"><button class="primary" onclick="addNewsSource()">Добавить</button></div>
    </div>
  </div>

  <div id="tab-llm" class="hidden">
    <div class="card">
      <h2>Модели и балансировка</h2>
      <div class="row">
        <div><label>Основная модель (primary)</label><input id="llm_primary" list="models_list"></div>
        <div><label>Режим выбора моделей</label><select id="llm_balancing">
          <option value="priority">Приоритет и запасная цепочка (sticky)</option>
          <option value="round_robin">Балансировка Round-Robin</option>
        </select></div>
        <div><label>Таймаут основной модели, сек</label><input id="llm_timeout" type="number" min="1" max="60" step="0.5"></div>
      </div>
      <label>Запасная цепочка моделей (по порядку приоритета, одна на строку)</label>
      <textarea id="llm_chain" class="mono"></textarea>
      <p class="hint">Формат: <span class="mono">gemini-flash-latest</span>, <span class="mono">groq:openai/gpt-oss-120b</span>, <span class="mono">openai:gpt-5.4-mini</span>, <span class="mono">g4f:auto</span>. Пустой ключ провайдера — используется ключ из .config.yaml.</p>
      <datalist id="models_list"></datalist>
    </div>
    <div class="card">
      <h2>API-ключи провайдеров</h2>
      <div id="llm_providers"></div>
      <h2 style="margin-top:16px">Пользовательские провайдеры</h2>
      <p class="hint">Любой OpenAI-совместимый API (OpenRouter, DeepSeek, Yandex AI Studio, локальный Ollama/vLLM и т.п.). Модель указывается с префиксом id: <span class="mono">myapi:имя-модели</span>, например <span class="mono">myapi:gpt-4o-mini</span>. Для Yandex Cloud: Base URL <span class="mono">https://ai.api.cloud.yandex.net/v1</span>, Project = Folder ID, модель <span class="mono">yandex:gpt://&lt;folder_id&gt;/yandexgpt-5.1</span>. Для локальных серверов без авторизации ключ можно оставить пустым.</p>
      <div id="llm_custom"></div>
      <div class="row">
        <div><label>ID провайдера (латиница, цифры, _ и -)</label><input id="cp_id" placeholder="myapi"></div>
        <div><label>Название (необязательно)</label><input id="cp_title" placeholder="My API"></div>
        <div><label>Base URL</label><input id="cp_url" placeholder="https://api.example.com/v1"></div>
        <div><label>API-ключ</label><input id="cp_key" type="password" autocomplete="off"></div>
        <div><label>Project / Folder ID (необязательно)</label><input id="cp_project" placeholder="для Yandex Cloud"></div>
        <div><label>Таймаут, сек (необязательно)</label><input id="cp_timeout" type="number" min="1" max="120" step="0.5"></div>
      </div>
      <div class="actions"><button class="primary" onclick="addCustomProvider()">Добавить провайдера</button></div>
      <div class="actions"><button class="primary" onclick="saveLlm()">Сохранить LLM</button></div>
      <p class="hint">Ключи хранятся в data/site_settings.json (не в публичном git), в ответах API показываются только маски.</p>
    </div>
  </div>

  <div id="tab-voices" class="hidden">
    <div class="card">
      <h2>Голоса: кто обращается к устройству</h2>
      <p class="hint">Загрузите запись голоса (WAV, MP3, OGG или FLAC; 2–10 секунд чистой речи). Устройство будет узнавать говорящего по имени и учитывать это в разговоре.</p>
      <div class="row">
        <div><label>Имя голоса *</label><input id="v_name" maxlength="40" placeholder="Иван"></div>
        <div><label>Описание (необязательно)</label><input id="v_desc" maxlength="200" placeholder="хозяин, любит музыку"></div>
        <div><label>Аудиофайл *</label><input id="v_file" type="file" accept="audio/*,.wav,.mp3,.ogg,.flac"></div>
      </div>
      <div class="actions"><button class="primary" onclick="uploadVoice()">Загрузить голос</button></div>
      <div id="v_status" class="hint" style="margin-top:8px"></div>
    </div>
    <div class="card">
      <h2>Зарегистрированные голоса</h2>
      <table><thead><tr><th>Имя</th><th>Описание</th><th></th></tr></thead><tbody id="v_rows"></tbody></table>
    </div>
  </div>

  <div id="tab-memory" class="hidden">
    <div class="card">
      <h2>История общения (память)</h2>
      <p class="hint">Устройство черпает сведения о прошлых разговорах из «памяти». Здесь можно посмотреть, отредактировать или удалить память каждого устройства. Изменения применяются сразу (активные сессии перечитывают память).</p>
      <div class="actions"><button class="danger" onclick="clearAllMemory()">Очистить всю историю</button></div>
    </div>
    <div id="mem_list"></div>
  </div>

  <div id="tab-tasks" class="hidden">
    <div class="card">
      <h2 id="task_form_title">Новая задача</h2>
      <div class="row">
        <div><label>Название *</label><input id="t_title" placeholder="Купить хлеб"></div>
        <div><label>Срок (необязательно)</label><input id="t_due" type="datetime-local"></div>
        <div><label>Напомнить (необязательно)</label><input id="t_remind" type="datetime-local"></div>
        <div><label>Повтор</label><select id="t_repeat">
          <option value="">без повтора</option>
          <option value="daily">каждый день</option>
          <option value="weekdays">по будням</option>
          <option value="weekly">каждую неделю</option>
          <option value="monthly">каждый месяц</option>
        </select></div>
        <div><label>Устройство</label><select id="t_device"><option value="">— любое устройство —</option></select></div>
      </div>
      <p class="hint">Напоминание приходит голосом на устройство. Если устройство в простое (отключено от сервера), оно само опрашивает сервер и озвучивает наступившее напоминание. Повторное напоминание переносится на следующую дату автоматически.</p>
      <div class="actions">
        <button class="primary" onclick="saveTask()">Сохранить задачу</button>
        <button onclick="resetTaskForm()">Очистить форму</button>
        <button class="danger hidden" id="task_del_btn" onclick="deleteTaskById()">Удалить</button>
      </div>
    </div>
    <div class="card">
      <h2>Список задач</h2>
      <table><thead><tr><th>Готово</th><th>Задача</th><th>Срок</th><th>Напомнить</th><th>Повтор</th><th>Устройство</th><th>Источник</th><th></th></tr></thead>
      <tbody id="task_rows"></tbody></table>
      <div class="actions"><button class="danger" onclick="clearDoneTasks()">Удалить выполненные</button></div>
    </div>
    <div class="card">
      <h2>Доступ с устройства</h2>
      <p class="hint">Токен нужен только для посторонних клиентов. Устройство, настроенное в админке или уже подключавшееся к серверу, допускается к <span class="mono">/device/tasks</span> по своему MAC без ручного ввода токена. Токен можно дополнительно указать в веб-странице устройства.</p>
      <div class="row">
        <div><label>Токен</label><input id="t_token" class="mono" readonly></div>
      </div>
      <div class="actions"><button class="danger" onclick="rotateTasksToken()">Сгенерировать новый токен</button></div>
    </div>
  </div>

  <div id="tab-account" class="hidden">
    <div class="card">
      <h2>Смена пароля</h2>
      <div class="row">
        <div><label>Текущий пароль</label><input id="p_old" type="password" autocomplete="current-password"></div>
        <div><label>Новый пароль</label><input id="p_new" type="password" autocomplete="new-password"></div>
      </div>
      <div class="actions"><button class="primary" onclick="changePassword()">Сменить пароль</button></div>
    </div>
  </div>
</div>

<script>
var DATA = null;
var EDIT_MAC = null;
var MODELS = {};
var PREVIEW_AUDIO = null;
var PREVIEW_URL = null;
var PREVIEW_CACHE = {};
var PREVIEW_LOADING = {};

function toast(text, err){
  var el=document.getElementById('msg');
  el.textContent=text; el.className=err?'err':''; el.style.display='block';
  clearTimeout(window._toastT);
  window._toastT=setTimeout(function(){ el.style.display='none'; }, 3500);
}
function esc(s){
  return String(s==null?'':s).replace(/[&<>"']/g, function(c){
    return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];
  });
}
async function api(path, opts){
  opts = opts || {};
  opts.headers = Object.assign({'Content-Type':'application/json'}, opts.headers||{});
  opts.credentials = 'same-origin';
  var r = await fetch(path, opts);
  var data = null;
  try { data = await r.json(); } catch(e) {}
  if(r.status === 401){ showLogin(); throw new Error('Требуется вход'); }
  if(!r.ok || (data && data.ok === false)){
    throw new Error((data && data.error) || ('HTTP ' + r.status));
  }
  return data;
}
function showLogin(){
  document.getElementById('app').classList.add('hidden');
  document.getElementById('login').classList.remove('hidden');
}
function showApp(){
  document.getElementById('login').classList.add('hidden');
  document.getElementById('app').classList.remove('hidden');
}
async function doLogin(){
  try{
    var res = await fetch('/admin/api/login', {
      method:'POST', credentials:'same-origin',
      headers:{'Content-Type':'application/json'},
      body: JSON.stringify({login:l_user.value, password:l_pass.value})
    }).then(function(r){return r.json();});
    if(!res.ok){ toast(res.error || 'Неверный логин или пароль', true); return; }
    l_pass.value='';
    await loadAll();
  }catch(e){ toast(e.message, true); }
}
async function doLogout(){
  try{ await fetch('/admin/api/logout',{method:'POST',credentials:'same-origin'}); }catch(e){}
  showLogin();
}
function showTab(name){
  document.querySelectorAll('.tab').forEach(function(b){ b.classList.toggle('active', b.dataset.tab===name); });
  ['devices','global','news','llm','voices','memory','tasks','account'].forEach(function(t){
    document.getElementById('tab-'+t).classList.toggle('hidden', t!==name);
  });
  if(name==='tasks') loadTasks();
}
function fillNewsSelect(sel, current, allowEmpty){
  sel.innerHTML='';
  if(allowEmpty){ var o=document.createElement('option'); o.value=''; o.textContent='— как по умолчанию —'; sel.appendChild(o); }
  (DATA.sources||[]).forEach(function(s){
    var o=document.createElement('option'); o.value=s.key; o.textContent=s.name + ' (' + s.key + ')'; sel.appendChild(o);
  });
  if(current && !Array.from(sel.options).some(function(o){return o.value===current;})){
    var o=document.createElement('option'); o.value=current; o.textContent=current; sel.appendChild(o);
  }
  sel.value = current || '';
}
function loadModels(){
  MODELS = (DATA.llm && DATA.llm.model_names) || {};
  var dl=document.getElementById('models_list'); dl.innerHTML='';
  Object.keys(MODELS).forEach(function(k){
    var o=document.createElement('option'); o.value=k; o.label=MODELS[k]; dl.appendChild(o);
  });
}
function fillVoiceSelect(sel, current, allowEmpty){
  sel.innerHTML='';
  if(allowEmpty){ var o=document.createElement('option'); o.value=''; o.textContent='— по умолчанию —'; sel.appendChild(o); }
  (DATA.tts_voices||[]).forEach(function(v){
    var o=document.createElement('option'); o.value=v.id; o.textContent=v.title + ' (' + v.id + ')'; sel.appendChild(o);
  });
  if(current && !Array.from(sel.options).some(function(o){return o.value===current;})){
    var o=document.createElement('option'); o.value=current; o.textContent=current; sel.appendChild(o);
  }
  sel.value = current || '';
}
function fillExpressSelect(sel, current, allowEmpty){
  sel.innerHTML='';
  if(allowEmpty){ var o=document.createElement('option'); o.value=''; o.textContent='— по умолчанию —'; sel.appendChild(o); }
  var opts = DATA.tts_express_options || [{'id':'0.5','title':'Спокойная'},{'id':'1.0','title':'Обычная'},{'id':'1.5','title':'Выразительная'}];
  opts.forEach(function(x){
    var o=document.createElement('option'); o.value=x.id; o.textContent=x.title; sel.appendChild(o);
  });
  if(current && !Array.from(sel.options).some(function(o){return o.value===current;})){
    var o=document.createElement('option'); o.value=current; o.textContent=current; sel.appendChild(o);
  }
  sel.value = current || '';
}
function expressTitle(v){
  if(!v) return '—';
  var opts = DATA.tts_express_options || [];
  var hit = opts.find(function(x){return x.id===v;});
  return hit ? hit.title : v;
}
function fetchPreviewBlob(voice, rate, express){
  rate = rate || '';
  express = express || '';
  var key=(voice||'')+'|'+rate+'|'+express;
  if(PREVIEW_CACHE[key]) return Promise.resolve(PREVIEW_CACHE[key]);
  if(!PREVIEW_LOADING[key]){
    PREVIEW_LOADING[key]=fetch('/admin/api/tts/preview',{method:'POST',credentials:'same-origin',
      headers:{'Content-Type':'application/json'},body:JSON.stringify({voice:voice||'', rate:rate, expressiveness:express})})
      .then(function(r){
        if(r.status===401){ showLogin(); throw new Error('Требуется вход'); }
        if(!r.ok){
          return r.json().catch(function(){return {};}).then(function(j){
            throw new Error((j&&j.error)||('HTTP '+r.status));
          });
        }
        return r.blob();
      })
      .then(function(blob){ PREVIEW_CACHE[key]=blob; delete PREVIEW_LOADING[key]; return blob; })
      .catch(function(e){ delete PREVIEW_LOADING[key]; throw e; });
  }
  return PREVIEW_LOADING[key];
}
function preloadVoicePreviews(){
  var voices=[''];
  (DATA.tts_voices||[]).forEach(function(v){ if(voices.indexOf(v.id)<0) voices.push(v.id); });
  voices.forEach(function(v){
    var key=(v||'')+'||';
    if(!PREVIEW_CACHE[key] && !PREVIEW_LOADING[key]){
      fetchPreviewBlob(v,'','').catch(function(){});
    }
  });
}
async function previewVoice(selId){
  var sel=document.getElementById(selId);
  var voice=sel.value||'';
  var prefix = (selId==='d_voice') ? 'd' : 'g';
  var rateEl=document.getElementById(prefix+'_rate');
  var expEl=document.getElementById(prefix+'_express');
  var rate=rateEl ? rateEl.value : '';
  var express=expEl ? expEl.value : '';
  var key=voice+'|'+rate+'|'+express;
  try{
    if(PREVIEW_AUDIO){ try{ PREVIEW_AUDIO.pause(); }catch(e){} PREVIEW_AUDIO=null; }
    var blob=PREVIEW_CACHE[key];
    if(!blob){
      toast('Готовлю пример голоса…');
      blob=await fetchPreviewBlob(voice, rate, express);
    }
    if(PREVIEW_URL){ try{ URL.revokeObjectURL(PREVIEW_URL); }catch(e){} PREVIEW_URL=null; }
    PREVIEW_URL=URL.createObjectURL(blob);
    PREVIEW_AUDIO=new Audio(PREVIEW_URL);
    await PREVIEW_AUDIO.play();
  }catch(e){ toast(e.message, true); }
}
function fmtTime(ts){
  if(!ts) return '—';
  try{ return new Date(ts*1000).toLocaleString('ru-RU'); }catch(e){ return String(ts); }
}
function renderDevices(){
  var tb=document.getElementById('dev_rows'); tb.innerHTML='';
  (DATA.devices||[]).forEach(function(d){
    var tr=document.createElement('tr');
    var short = d.character ? d.character.slice(0,60) + (d.character.length>60?'…':'') : 'по умолчанию';
    tr.innerHTML = '<td class="mono">'+esc(d.mac)+'</td><td>'+esc(d.name||'—')+'</td><td>'+esc(short)+'</td><td>'+esc(d.farewell_phrase||'—')+'</td><td>'+esc(d.news_source||'—')+'</td><td class="mono">'+esc(d.model_override||'—')+'</td><td>'+esc(d.voice||'—')+'</td><td>'+esc(d.tts_rate||'—')+'</td><td>'+esc(expressTitle(d.tts_express))+'</td><td>'+esc(fmtTime(d.last_seen))+'</td>'+
      '<td><button onclick="editDevice(\\''+esc(d.mac)+'\\')">Изм.</button></td>';
    tb.appendChild(tr);
  });
  var sb=document.getElementById('seen_rows'); sb.innerHTML='';
  var seen = (DATA.seen||[]).filter(function(s){ return !(DATA.devices||[]).some(function(d){return d.mac===s.device_id;}); });
  if(!seen.length){
    sb.innerHTML='<tr><td colspan="4" class="hint">Пока нет обнаруженных устройств</td></tr>';
  }
  seen.forEach(function(s){
    var tr=document.createElement('tr');
    tr.innerHTML='<td class="mono">'+esc(s.device_id)+'</td><td class="mono">'+esc(s.client_id||'—')+'</td><td>'+esc(fmtTime(s.last_seen))+'</td><td><button onclick="prefillMac(\\''+esc(s.mac||s.device_id)+'\\')">Зарегистрировать</button></td>';
    sb.appendChild(tr);
  });
}
function editDevice(mac){
  var d=(DATA.devices||[]).find(function(x){return x.mac===mac;});
  if(!d) return;
  EDIT_MAC=mac;
  document.getElementById('dev_form_title').textContent='Устройство '+mac;
  d_mac.value=d.mac; d_name.value=d.name||''; d_aname.value=d.assistant_name||'';
  d_char.value=d.character||''; d_farewell.value=d.farewell_phrase||'';
  fillNewsSelect(d_news, d.news_source||'', true);
  d_model.value=d.model_override||'';
  fillVoiceSelect(d_voice, d.voice||'', true);
  d_rate.value=d.tts_rate||'';
  fillExpressSelect(d_express, d.tts_express||'', true);
  document.getElementById('dev_del_btn').classList.remove('hidden');
  window.scrollTo({top:0,behavior:'smooth'});
}
function prefillMac(mac){
  resetDeviceForm();
  d_mac.value=mac || '';
  document.getElementById('dev_form_title').textContent='Регистрация '+d_mac.value;
  window.scrollTo({top:0,behavior:'smooth'});
}
function resetDeviceForm(){
  EDIT_MAC=null;
  document.getElementById('dev_form_title').textContent='Добавить устройство';
  d_mac.value=''; d_name.value=''; d_aname.value=''; d_char.value=''; d_farewell.value=''; d_model.value='';
  d_rate.value=''; fillExpressSelect(d_express, '', true);
  fillNewsSelect(d_news, '', true);
  fillVoiceSelect(d_voice, '', true);
  document.getElementById('dev_del_btn').classList.add('hidden');
}
async function saveDevice(){
  try{
    var body={action:'save', mac:d_mac.value, name:d_name.value, assistant_name:d_aname.value,
      character:d_char.value, farewell_phrase:d_farewell.value, news_source:d_news.value,
      model_override:d_model.value, voice:d_voice.value,
      tts_rate:d_rate.value, tts_express:d_express.value};
    await api('/admin/api/device',{method:'POST', body:JSON.stringify(body)});
    toast('Устройство сохранено');
    resetDeviceForm(); await loadAll();
  }catch(e){ toast(e.message, true); }
}
async function deleteDevice(){
  if(!EDIT_MAC || !confirm('Удалить устройство '+EDIT_MAC+'?')) return;
  try{
    await api('/admin/api/device',{method:'POST', body:JSON.stringify({action:'delete', mac:EDIT_MAC})});
    toast('Устройство удалено'); resetDeviceForm(); await loadAll();
  }catch(e){ toast(e.message, true); }
}
function renderGlobal(){
  var g=DATA.global||{};
  g_aname.value=g.assistant_name||''; g_char.value=g.character||''; g_farewell.value=g.farewell_phrase||'';
  fillNewsSelect(g_news, g.news_source||'', true);
  fillVoiceSelect(g_voice, g.voice||'', true);
  g_rate.value=g.tts_rate||'';
  fillExpressSelect(g_express, g.tts_express||'', true);
}
async function saveGlobal(){
  try{
    await api('/admin/api/settings',{method:'POST', body:JSON.stringify({
      assistant_name:g_aname.value, character:g_char.value,
      farewell_phrase:g_farewell.value, news_source:g_news.value, voice:g_voice.value,
      tts_rate:g_rate.value, tts_express:g_express.value
    })});
    toast('Настройки по умолчанию сохранены'); await loadAll();
  }catch(e){ toast(e.message, true); }
}
function renderNews(){
  var box=document.getElementById('news_srcs'); box.innerHTML='';
  var news=DATA.news||{}; var sources=news.sources||[];
  sources.forEach(function(s){
    var row=document.createElement('div');
    row.style.cssText='display:flex;align-items:center;gap:10px;padding:8px 0;border-bottom:1px solid #262c36';
    var radio='<input type="radio" style="width:auto" name="newsdef" '+((s.key===news.default)?'checked':'')+' onchange="setNewsDefault(\\''+esc(s.key)+'\\')">';
    row.innerHTML=radio+'<b>'+esc(s.name)+'</b><span class="hint mono">'+esc(s.url)+'</span>'+
      (s.builtin?'<span class="badge">встроенный</span>':'<span class="badge">свой'+(s.count?(' x'+s.count):'')+'</span>')+
      (!s.builtin?'<button class="danger" onclick="delNewsSource(\\''+esc(s.key)+'\\')">Удалить</button>':'');
    box.appendChild(row);
  });
}
async function newsPost(body){
  try{
    await api('/admin/api/news',{method:'POST', body:JSON.stringify(body)});
    toast('Источники новостей обновлены'); await loadAll();
  }catch(e){ toast(e.message, true); }
}
function setNewsDefault(key){ newsPost({default:key}); }
function delNewsSource(key){ if(confirm('Удалить источник «'+key+'»?')) newsPost({del:key}); }
function addNewsSource(){
  var body={add:{name:n_name.value, url:n_url.value}};
  if(n_count.value) body.add.count=parseInt(n_count.value,10);
  newsPost(body);
  n_name.value=''; n_url.value=''; n_count.value='';
}
var CUSTOM_PROVS = [];
function renderCustomBoxes(){
  var box=document.getElementById('llm_custom'); box.innerHTML='';
  CUSTOM_PROVS.forEach(function(p, idx){
    var div=document.createElement('div');
    div.style.cssText='padding:10px 0;border-bottom:1px solid #262c36';
    var ph = p.has_key ? ('сохранён ' + p.key_mask + ' — оставьте пустым, чтобы не менять') : 'ключ не задан';
    div.innerHTML='<h2>'+esc(p.title||p.id)+' <span class="badge">'+esc(p.id)+':модель</span></h2>'+
      '<div class="row"><div><label>Название</label><input id="cn_'+idx+'" value="'+esc(p.title||'')+'"></div>'+
      '<div><label>API-ключ</label><input id="ck_'+idx+'" type="password" autocomplete="off" placeholder="'+esc(ph)+'"></div>'+
      '<div><label>Base URL</label><input id="cu_'+idx+'" value="'+esc(p.base_url||'')+'"></div>'+
      '<div><label>Project / Folder ID</label><input id="cproj_'+idx+'" value="'+esc(p.project||'')+'"></div>'+
      '<div><label>Таймаут, сек</label><input id="ct_'+idx+'" type="number" min="1" max="120" step="0.5" value="'+esc(p.timeout_sec||'')+'"></div></div>'+
      '<div class="actions"><button class="opt" onclick="delCustomProvider('+idx+')">Удалить провайдера</button></div>';
    box.appendChild(div);
  });
}
function addCustomProvider(){
  var id=(cp_id.value||'').trim().toLowerCase();
  var url=(cp_url.value||'').trim();
  if(!/^[a-z][a-z0-9_-]{1,23}$/.test(id)){ toast('ID провайдера: 2-24 символа, латиница в нижнем регистре, цифры, _ и -', true); return; }
  if(CUSTOM_PROVS.some(function(p){return p.id===id;})){ toast('Провайдер с таким ID уже есть', true); return; }
  if(!/^https?:\\/\\//i.test(url)){ toast('Base URL должен начинаться с http:// или https://', true); return; }
  CUSTOM_PROVS.push({id:id, title:(cp_title.value||'').trim(), base_url:url, project:(cp_project.value||'').trim(), has_key:!!cp_key.value, key_mask:'', timeout_sec:cp_timeout.value});
  // ключ из формы сохраняем в скрытом поле, чтобы не потерять до нажатия «Сохранить LLM»
  CUSTOM_PROVS[CUSTOM_PROVS.length-1]._new_key=cp_key.value||'';
  cp_id.value=''; cp_title.value=''; cp_url.value=''; cp_key.value=''; cp_project.value=''; cp_timeout.value='';
  renderCustomBoxes();
  var el=document.getElementById('ck_'+(CUSTOM_PROVS.length-1));
  if(el) el.value=CUSTOM_PROVS[CUSTOM_PROVS.length-1]._new_key;
}
function delCustomProvider(idx){
  CUSTOM_PROVS.splice(idx,1);
  renderCustomBoxes();
}
function renderLlm(){
  var l=DATA.llm||{};
  llm_primary.value=l.primary_model||'';
  llm_balancing.value=l.balancing||'priority';
  llm_timeout.value=l.timeout_sec||8;
  llm_chain.value=(l.fallback_chain||[]).join('\\n');
  var box=document.getElementById('llm_providers'); box.innerHTML='';
  CUSTOM_PROVS=[];
  Object.keys(l.providers||{}).forEach(function(prov){
    var p=l.providers[prov];
    if(p.custom===true){
      CUSTOM_PROVS.push({id:prov, title:p.title||prov, base_url:p.base_url||'', project:p.project||'', has_key:!!p.has_key, key_mask:p.key_mask||'', timeout_sec:p.timeout_sec||'', _new_key:''});
      return;
    }
    var div=document.createElement('div');
    div.style.cssText='padding:10px 0;border-bottom:1px solid #262c36';
    var ph = p.has_key ? ('сохранён ' + p.key_mask + ' — оставьте пустым, чтобы не менять') : 'ключ не задан';
    div.innerHTML='<h2>'+esc(p.title)+' <span class="badge">'+(p.key_source==='site'?'из админки':(p.key_source==='config'?'из .config.yaml':'нет ключа'))+'</span></h2>'+
      '<div class="row"><div><label>API-ключ</label><input id="k_'+prov+'" type="password" autocomplete="off" placeholder="'+esc(ph)+'"></div>'+
      '<div><label>Base URL</label><input id="u_'+prov+'" value="'+esc(p.base_url||'')+'"></div></div>';
    box.appendChild(div);
  });
  renderCustomBoxes();
}
async function saveLlm(){
  var providers={};
  Object.keys((DATA.llm||{}).providers||{}).forEach(function(prov){
    var p=(DATA.llm.providers||{})[prov]||{};
    if(p.custom===true) return;
    var keyEl=document.getElementById('k_'+prov); var urlEl=document.getElementById('u_'+prov);
    providers[prov]={api_key:keyEl?keyEl.value:'', base_url:urlEl?urlEl.value:''};
  });
  CUSTOM_PROVS.forEach(function(p, idx){
    var kEl=document.getElementById('ck_'+idx); var uEl=document.getElementById('cu_'+idx);
    var nEl=document.getElementById('cn_'+idx); var tEl=document.getElementById('ct_'+idx);
    var prEl=document.getElementById('cproj_'+idx);
    providers[p.id]={api_key:((kEl&&kEl.value.trim())?kEl.value:(p._new_key||'')), base_url:uEl?uEl.value:(p.base_url||''),
      project:prEl?prEl.value.trim():(p.project||''),
      title:nEl?nEl.value:(p.title||''), timeout_sec:tEl?tEl.value:'', custom:true};
  });
  try{
    await api('/admin/api/llm',{method:'POST', body:JSON.stringify({
      primary_model:llm_primary.value, fallback_chain:llm_chain.value,
      balancing:llm_balancing.value, timeout_sec:llm_timeout.value, providers:providers
    })});
    toast('Настройки LLM сохранены (применяются к новым сессиям)');
    await loadAll();
  }catch(e){ toast(e.message, true); }
}
async function changePassword(){
  try{
    await api('/admin/api/password',{method:'POST', body:JSON.stringify({old_password:p_old.value, new_password:p_new.value})});
    p_old.value=''; p_new.value=''; toast('Пароль изменён');
  }catch(e){ toast(e.message, true); }
}
var MEM = [];
var VOICES = [];
var TASKS = [];
var TASK_DEVICES = [];
var TASK_EDIT_ID = null;

function fmtLocalInput(ts){
  if(!ts) return '';
  var d = new Date(ts*1000);
  function p(n){ return (n<10?'0':'')+n; }
  return d.getFullYear()+'-'+p(d.getMonth()+1)+'-'+p(d.getDate())+'T'+p(d.getHours())+':'+p(d.getMinutes());
}
function toTsFromInput(v){
  if(!v) return null;
  var ms = new Date(v).getTime();
  if(isNaN(ms)) return null;
  return Math.floor(ms/1000);
}
function fillTaskDevices(current){
  var sel = document.getElementById('t_device');
  if(!sel) return;
  sel.innerHTML = '<option value="">— любое устройство —</option>';
  TASK_DEVICES.forEach(function(d){
    var o = document.createElement('option');
    o.value = d.mac || '';
    o.textContent = (d.name ? d.name + ' (' + d.mac + ')' : d.mac);
    sel.appendChild(o);
  });
  if(current && !Array.from(sel.options).some(function(o){ return o.value===current; })){
    var o2 = document.createElement('option');
    o2.value = current; o2.textContent = current; sel.appendChild(o2);
  }
  sel.value = current || '';
}
async function loadTasks(){
  try{
    var d = await api('/admin/api/tasks');
    TASKS = (d && d.tasks) || [];
    TASK_DEVICES = (d && d.devices) || [];
    var tok = document.getElementById('t_token');
    if(tok) tok.value = (d && d.device_token) || '';
    var sel = document.getElementById('t_device');
    fillTaskDevices(sel ? sel.value : '');
    renderTasks();
  }catch(e){ toast(e.message, true); }
}
function taskDeviceLabel(mac){
  if(!mac) return 'любое';
  var hit = TASK_DEVICES.find(function(d){ return d.mac===mac; });
  return hit && hit.name ? (hit.name + ' (' + mac + ')') : mac;
}
function renderTasks(){
  var tbody = document.getElementById('task_rows');
  if(!tbody) return;
  tbody.innerHTML = '';
  if(!TASKS.length){
    tbody.innerHTML = '<tr><td colspan="8" class="hint">Задач пока нет.</td></tr>';
    return;
  }
  var repLabels = {daily:'каждый день', weekdays:'по будням', weekly:'каждую неделю', monthly:'каждый месяц'};
  TASKS.forEach(function(t){
    var tr = document.createElement('tr');
    if(t.done) tr.style.opacity = '0.55';
    var src = t.source==='voice' ? 'голос' : (t.source==='device' ? 'устройство' : 'веб');
    var due = t.due ? fmtTime(t.due) : '—';
    var rem = t.remind_at ? fmtTime(t.remind_at) : '—';
    if(t.remind_at && t.announced_at) rem += ' <span class="badge">объявлено</span>';
    var rep = repLabels[t.repeat] || '—';
    tr.innerHTML =
      '<td><input type="checkbox" style="width:auto" '+(t.done?'checked':'')+
      ' onchange="toggleTask(\\''+esc(t.id)+'\\', this.checked)"></td>'+
      '<td>'+esc(t.title)+'</td><td>'+esc(due)+'</td><td>'+rem+'</td>'+
      '<td>'+esc(rep)+'</td>'+
      '<td>'+esc(taskDeviceLabel(t.device_mac))+'</td><td>'+esc(src)+'</td>'+
      '<td><button onclick="editTask(\\''+esc(t.id)+'\\')">Изм.</button> '+
      '<button class="danger" onclick="deleteTaskRow(\\''+esc(t.id)+'\\')">Удалить</button></td>';
    tbody.appendChild(tr);
  });
}
function editTask(id){
  var t = TASKS.find(function(x){ return x.id===id; });
  if(!t) return;
  TASK_EDIT_ID = id;
  document.getElementById('task_form_title').textContent = 'Редактировать задачу';
  document.getElementById('t_title').value = t.title || '';
  document.getElementById('t_due').value = fmtLocalInput(t.due);
  document.getElementById('t_remind').value = fmtLocalInput(t.remind_at);
  var rsel = document.getElementById('t_repeat');
  if(rsel) rsel.value = t.repeat || '';
  fillTaskDevices(t.device_mac || '');
  document.getElementById('task_del_btn').classList.remove('hidden');
  window.scrollTo({top:0, behavior:'smooth'});
}
function resetTaskForm(){
  TASK_EDIT_ID = null;
  document.getElementById('task_form_title').textContent = 'Новая задача';
  document.getElementById('t_title').value = '';
  document.getElementById('t_due').value = '';
  document.getElementById('t_remind').value = '';
  var rsel = document.getElementById('t_repeat');
  if(rsel) rsel.value = '';
  fillTaskDevices('');
  document.getElementById('task_del_btn').classList.add('hidden');
}
async function saveTask(){
  var title = (document.getElementById('t_title').value || '').trim();
  if(!title){ toast('Укажите название задачи', true); return; }
  var body = {
    action: TASK_EDIT_ID ? 'update' : 'add',
    title: title,
    due: document.getElementById('t_due').value ? toTsFromInput(document.getElementById('t_due').value) : null,
    remind_at: document.getElementById('t_remind').value ? toTsFromInput(document.getElementById('t_remind').value) : null,
    repeat: document.getElementById('t_repeat') ? document.getElementById('t_repeat').value : '',
    device_mac: document.getElementById('t_device').value || ''
  };
  if(TASK_EDIT_ID) body.id = TASK_EDIT_ID;
  try{
    await api('/admin/api/tasks',{method:'POST', body:JSON.stringify(body)});
    toast('Задача сохранена');
    resetTaskForm();
    await loadTasks();
  }catch(e){ toast(e.message, true); }
}
async function toggleTask(id, done){
  try{
    await api('/admin/api/tasks',{method:'POST', body:JSON.stringify({action:'done', id:id, done:done})});
    await loadTasks();
  }catch(e){ toast(e.message, true); }
}
async function deleteTaskRow(id){
  var t = TASKS.find(function(x){ return x.id===id; });
  if(!confirm('Удалить задачу «' + (t ? t.title : id) + '»?')) return;
  try{
    await api('/admin/api/tasks',{method:'POST', body:JSON.stringify({action:'delete', id:id})});
    toast('Задача удалена');
    if(TASK_EDIT_ID===id) resetTaskForm();
    await loadTasks();
  }catch(e){ toast(e.message, true); }
}
async function deleteTaskById(){
  if(TASK_EDIT_ID) await deleteTaskRow(TASK_EDIT_ID);
}
async function clearDoneTasks(){
  if(!confirm('Удалить все выполненные задачи?')) return;
  try{
    var res = await api('/admin/api/tasks',{method:'POST', body:JSON.stringify({action:'clear_done'})});
    toast((res && res.message) || 'Выполненные задачи удалены');
    await loadTasks();
  }catch(e){ toast(e.message, true); }
}
async function rotateTasksToken(){
  if(!confirm('Сгенерировать новый токен? На устройстве нужно будет указать новый токен.')) return;
  try{
    var res = await api('/admin/api/tasks',{method:'POST', body:JSON.stringify({action:'rotate_token'})});
    document.getElementById('t_token').value = (res && res.device_token) || '';
    toast('Токен обновлён');
  }catch(e){ toast(e.message, true); }
}

async function loadMemory(){
  try{
    var d = await api('/admin/api/memory');
    MEM = (d && d.entries) || [];
    renderMemory();
  }catch(e){ toast(e.message, true); }
}
function renderMemory(){
  var box=document.getElementById('mem_list');
  if(!box) return;
  box.innerHTML='';
  if(!MEM.length){
    box.innerHTML='<div class="card hint">История общения пуста.</div>';
    return;
  }
  MEM.forEach(function(m, i){
    var card=document.createElement('div'); card.className='card';
    var title = esc(m.device_name || m.role_id) + ' <span class="badge mono">' + esc(m.role_id) + '</span>';
    if(!m.is_json){ title += ' <span class="badge">текст</span>'; }
    card.innerHTML = '<h2>' + title + '</h2>' +
      '<textarea id="mem_' + i + '" class="mono" style="min-height:200px" spellcheck="false">' + esc(m.content) + '</textarea>' +
      '<div class="actions">' +
      '<button class="primary" onclick="saveMemory(' + i + ')">Сохранить</button>' +
      '<button class="danger" onclick="deleteMemory(' + i + ')">Удалить</button>' +
      '</div>';
    box.appendChild(card);
  });
}
async function saveMemory(i){
  var m = MEM[i]; if(!m) return;
  var ta = document.getElementById('mem_' + i);
  var content = ta ? ta.value : '';
  try{
    await api('/admin/api/memory',{method:'POST', body:JSON.stringify({action:'save', role_id:m.role_id, content:content})});
    toast('Память сохранена');
    await loadMemory();
  }catch(e){ toast(e.message, true); }
}
async function deleteMemory(i){
  var m = MEM[i]; if(!m) return;
  if(!confirm('Удалить память устройства «' + (m.device_name || m.role_id) + '»?')) return;
  try{
    await api('/admin/api/memory',{method:'POST', body:JSON.stringify({action:'delete', role_id:m.role_id})});
    toast('Память удалена');
    await loadMemory();
  }catch(e){ toast(e.message, true); }
}
async function clearAllMemory(){
  if(!confirm('Очистить всю историю общения на всех устройствах? Это действие нельзя отменить.')) return;
  try{
    var res = await api('/admin/api/memory',{method:'POST', body:JSON.stringify({action:'clear'})});
    toast((res && res.message) || 'История очищена');
    await loadMemory();
  }catch(e){ toast(e.message, true); }
}

async function loadVoices(){
  try{
    var d = await api('/admin/api/voices');
    VOICES = (d && d.voices) || [];
    var st = document.getElementById('v_status');
    if(st){
      if(d && d.available === false){
        st.textContent = 'Сервис распознавания голоса недоступен: ' + (d.error || 'нет связи с local-asr');
      } else {
        st.textContent = 'Голосов зарегистрировано: ' + VOICES.length;
      }
    }
    renderVoices();
  }catch(e){ toast(e.message, true); }
}
function renderVoices(){
  var tbody=document.getElementById('v_rows');
  if(!tbody) return;
  tbody.innerHTML='';
  if(!VOICES.length){
    tbody.innerHTML='<tr><td colspan="3" class="hint">Голоса ещё не зарегистрированы.</td></tr>';
    return;
  }
  VOICES.forEach(function(v, i){
    var tr=document.createElement('tr');
    tr.innerHTML = '<td>' + esc(v.name) + '</td><td>' + esc(v.description || '—') + '</td>' +
      '<td><button class="danger" onclick="deleteVoice(' + i + ')">Удалить</button></td>';
    tbody.appendChild(tr);
  });
}
async function uploadVoice(){
  var fileInput = document.getElementById('v_file');
  var f = fileInput && fileInput.files && fileInput.files[0];
  if(!f){ toast('Выберите аудиофайл', true); return; }
  var fd = new FormData();
  fd.append('name', v_name.value);
  fd.append('description', v_desc.value);
  fd.append('file', f, f.name);
  try{
    var r = await fetch('/admin/api/voices',{method:'POST', credentials:'same-origin', body:fd});
    var data = null;
    try{ data = await r.json(); }catch(e){}
    if(r.status === 401){ showLogin(); throw new Error('Требуется вход'); }
    if(!r.ok || !data || data.ok === false){
      throw new Error((data && data.error) || ('HTTP ' + r.status));
    }
    toast(data.message || 'Голос добавлен');
    v_name.value=''; v_desc.value=''; fileInput.value='';
    await loadVoices();
  }catch(e){ toast(e.message, true); }
}
async function deleteVoice(i){
  var v = VOICES[i]; if(!v) return;
  if(!confirm('Удалить голос «' + v.name + '»?')) return;
  try{
    await api('/admin/api/voices/delete',{method:'POST', body:JSON.stringify({name:v.name})});
    toast('Голос удалён');
    await loadVoices();
  }catch(e){ toast(e.message, true); }
}

async function loadAll(){
  try{
    var me = await api('/admin/api/me');
    if(!me.user){ showLogin(); return; }
    document.getElementById('who').textContent=me.user;
    DATA = await api('/admin/api/settings');
    loadModels();
    fillNewsSelect(d_news, '', true);
    resetDeviceForm();
    renderDevices();
    renderGlobal();
    renderNews();
    renderLlm();
    showApp();
    preloadVoicePreviews();
    loadMemory();
    loadVoices();
    loadTasks();
  }catch(e){ if(e.message!=='Требуется вход') toast(e.message,true); }
}
document.getElementById('l_pass').addEventListener('keydown', function(ev){ if(ev.key==='Enter') doLogin(); });
loadAll();
</script>
</body></html>"""
