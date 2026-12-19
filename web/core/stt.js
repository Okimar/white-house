// Shared speech-to-text dictation hook (used by Composer.js and Assistant.js).
// Supports browser Web Speech API and the backend OpenAI-compatible STT proxy (/api/stt/transcribe).
import { useEffect, useRef, useState } from "../vendor/preact-htm.mjs";
import { api } from "./api.js";
import { notify } from "./notify.js";

export function useDictation({ onText, onError } = {}) {
  const [sttSettings, setSttSettings] = useState({ provider: "off", language: "" });
  const [recording, setRecording] = useState(false);
  const [transcribing, setTranscribing] = useState(false);
  const recorderRef = useRef(null); // MediaRecorder or SpeechRecognition
  const streamRef = useRef(null);   // MediaStream for cleanup
  const chunksRef = useRef([]);
  const onTextRef = useRef(onText);
  const onErrorRef = useRef(onError);
  onTextRef.current = onText;
  onErrorRef.current = onError;

  const stopTracks = () => {
    if (streamRef.current) {
      for (const tr of streamRef.current.getTracks()) tr.stop();
      streamRef.current = null;
    }
  };

  useEffect(() => {
    api.get("/stt/settings").then(setSttSettings).catch(() => {});
    return () => {
      try { recorderRef.current?.stop?.(); } catch {}
      stopTracks();
    };
  }, []);

  const stop = () => {
    if (recording) {
      try { recorderRef.current?.stop?.(); } catch {}
      setRecording(false);
    }
  };

  const toggle = async () => {
    if (transcribing) return;
    if (recording) {
      stop();
      return;
    }
    let cfg = sttSettings;
    try { cfg = await api.get("/stt/settings"); setSttSettings(cfg); } catch {}
    if (!cfg || cfg.provider === "off") {
      notify("Настройте голосовой ввод в Настройках → Подключения → Распознавание речи", "info");
      return;
    }
    if (cfg.provider === "browser") {
      const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
      if (!SR) {
        if (onErrorRef.current) onErrorRef.current("Ваш браузер не поддерживает Web Speech API. Выберите сервис STT в Настройках → Подключения.");
        return;
      }
      const rec = new SR();
      rec.lang = cfg.language || navigator.language || "ru-RU";
      rec.continuous = true;
      rec.interimResults = false;
      rec.onresult = (e) => {
        let finalChunk = "";
        for (let i = e.resultIndex; i < e.results.length; i++) {
          if (e.results[i].isFinal) finalChunk += e.results[i][0].transcript;
        }
        if (finalChunk.trim() && onTextRef.current) onTextRef.current(finalChunk.trim());
      };
      rec.onerror = (e) => {
        setRecording(false);
        if (e.error !== "aborted" && onErrorRef.current) onErrorRef.current(`Ошибка диктовки: ${e.error}`);
      };
      rec.onend = () => { setRecording(false); recorderRef.current = null; };
      recorderRef.current = rec;
      setRecording(true);
      try { rec.start(); } catch (err) { setRecording(false); if (onErrorRef.current) onErrorRef.current(err.message); }
      return;
    }
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
      if (onErrorRef.current) onErrorRef.current("Запись с микрофона недоступна в этом браузере (требуется HTTPS или localhost).");
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      streamRef.current = stream;
      chunksRef.current = [];
      const rec = new MediaRecorder(stream);
      rec.ondataavailable = (ev) => { if (ev.data && ev.data.size > 0) chunksRef.current.push(ev.data); };
      rec.onstop = async () => {
        setRecording(false);
        recorderRef.current = null;
        const mime = rec.mimeType || "audio/webm";
        const ext = mime.includes("ogg") ? "ogg" : mime.includes("mp4") ? "m4a" : mime.includes("wav") ? "wav" : "webm";
        const blob = new Blob(chunksRef.current, { type: mime });
        chunksRef.current = [];
        stopTracks();
        if (!blob.size) return;
        setTranscribing(true);
        try {
          const langQ = cfg.language ? `&language=${encodeURIComponent(cfg.language)}` : "";
          const res = await api.postBinary(`/stt/transcribe?name=recording.${ext}${langQ}`, blob, mime);
          if (res.text && onTextRef.current) onTextRef.current(String(res.text).trim());
          else notify("Речь не распознана", "info");
        } catch (err) {
          if (onErrorRef.current) onErrorRef.current(err.message);
        } finally {
          setTranscribing(false);
        }
      };
      recorderRef.current = rec;
      setRecording(true);
      rec.start();
    } catch (err) {
      stopTracks();
      setRecording(false);
      if (onErrorRef.current) onErrorRef.current(`Нет доступа к микрофону: ${err.message || err}`);
    }
  };

  return { recording, transcribing, toggle, stop, enabled: sttSettings?.provider !== "off" };
}
