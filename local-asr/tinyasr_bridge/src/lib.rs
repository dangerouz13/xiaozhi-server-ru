//! Минимальная C-обёртка над tinyasr для вызова из Python через ctypes.
//!
//! Модель загружается один раз (`tinyasr_bridge_load`) и живёт в статическом
//! слоте; распознавание (`tinyasr_bridge_transcribe`) потокобезопасно — вызовы
//! сериализуются мьютексом, внутри создаётся временный Transcription.

use std::ffi::{c_char, CStr};
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::slice;
use std::sync::Mutex;

use tinyasr::{Models, Transcription};

static MODEL: Mutex<Option<Models>> = Mutex::new(None);

unsafe fn cstr<'a>(p: *const c_char) -> &'a str {
    if p.is_null() {
        ""
    } else {
        unsafe { CStr::from_ptr(p) }.to_str().unwrap_or("")
    }
}

fn set_err(err: *mut c_char, err_len: usize, msg: &str) {
    if err.is_null() || err_len == 0 {
        return;
    }
    let bytes = msg.as_bytes();
    let mut n = bytes.len().min(err_len - 1);
    while n > 0 && !msg.is_char_boundary(n) {
        n -= 1;
    }
    unsafe {
        std::ptr::copy_nonoverlapping(bytes.as_ptr(), err as *mut u8, n);
        *err.add(n) = 0;
    }
}

/// Загрузить модели: asr (.tzf, распакованный) и vad (silero_vad.onnx).
/// Возвращает 0 при успехе, -1 при ошибке (текст ошибки в err).
#[no_mangle]
pub extern "C" fn tinyasr_bridge_load(
    asr: *const c_char,
    vad: *const c_char,
    threads: u32,
    err: *mut c_char,
    err_len: usize,
) -> i32 {
    let result = catch_unwind(|| {
        let (asr, vad) = unsafe { (cstr(asr), cstr(vad)) };
        if asr.is_empty() || vad.is_empty() {
            return Err("не заданы пути к моделям tinyasr".to_string());
        }
        let mut models = Models::load_file(asr, vad).map_err(|e| e.to_string())?;
        if threads > 1 {
            models.set_threads(threads as usize);
        }
        *MODEL.lock().unwrap() = Some(models);
        Ok(())
    });
    match result {
        Ok(Ok(())) => 0,
        Ok(Err(e)) => {
            set_err(err, err_len, &e);
            -1
        }
        Err(_) => {
            set_err(err, err_len, "panic в tinyasr при загрузке модели");
            -1
        }
    }
}

/// Распознать моно PCM 16 кГц float32 [-1, 1].
/// lang — один язык ("ru"); beam=0 — по умолчанию (4); hotwords — фразы через
/// запятую для context biasing (или пусто/NULL).
/// Возвращает 0 при успехе (текст в out), -1 при ошибке (err), -2 если не
/// хватило буфера out.
#[no_mangle]
pub extern "C" fn tinyasr_bridge_transcribe(
    pcm: *const f32,
    n: usize,
    lang: *const c_char,
    beam: u32,
    hotwords: *const c_char,
    out: *mut c_char,
    out_len: usize,
    err: *mut c_char,
    err_len: usize,
) -> i32 {
    let result = catch_unwind(AssertUnwindSafe(|| {
        if pcm.is_null() || n == 0 {
            return Ok(String::new());
        }
        let samples = unsafe { slice::from_raw_parts(pcm, n) };
        let lang = unsafe { cstr(lang) };
        if lang.is_empty() {
            return Err("не задан язык распознавания".to_string());
        }
        let hot = unsafe { cstr(hotwords) };
        let phrases: Vec<&str> = hot
            .split(',')
            .map(|s| s.trim())
            .filter(|s| !s.is_empty())
            .collect();
        let guard = MODEL.lock().unwrap();
        let models = guard.as_ref().ok_or_else(|| "модель tinyasr не загружена".to_string())?;
        let beam = if beam == 0 { tinyasr::DEFAULT_BEAM } else { beam as usize };
        let mut tr = Transcription::new(models, lang, beam).map_err(|e| e.to_string())?;
        if !phrases.is_empty() {
            tr.set_context_phrases(&phrases, 0.0);
        }
        tr.push(samples);
        tr.finish();
        let mut text = String::new();
        for piece in &mut tr {
            for w in piece {
                if !text.is_empty() && !w.join {
                    text.push(' ');
                }
                text.push_str(&w.text);
            }
        }
        Ok(text.trim().to_string())
    }));
    match result {
        Ok(Ok(text)) => {
            if out.is_null() || out_len <= text.len() {
                set_err(err, err_len, "буфер результата слишком мал");
                return -2;
            }
            unsafe {
                std::ptr::copy_nonoverlapping(text.as_ptr(), out as *mut u8, text.len());
                *out.add(text.len()) = 0;
            }
            0
        }
        Ok(Err(e)) => {
            set_err(err, err_len, &e);
            -1
        }
        Err(_) => {
            set_err(err, err_len, "panic в tinyasr при распознавании");
            -1
        }
    }
}
