/* Głos w przeglądarce: dyktowanie i odsłuch odpowiedzi AI. Bez dodatkowych usług. */

(function (root) {
  const SpeechRecognition = root.SpeechRecognition || root.webkitSpeechRecognition || null;

  function stripMarkdown(text) {
    return String(text || "")
      .replace(/```[\s\S]*?```/g, " ")
      .replace(/`([^`]+)`/g, "$1")
      .replace(/!\[[^\]]*\]\([^)]*\)/g, " ")
      .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
      .replace(/^#{1,6}\s+/gm, "")
      .replace(/^\s*[-*+]\s+/gm, "")
      .replace(/[*_~]{1,3}/g, "")
      .replace(/\s+/g, " ")
      .trim();
  }

  function kmPhrase(raw) {
    const normalized = String(raw).replace(",", ".");
    const value = Number(normalized);
    if (!Number.isFinite(value)) return `${raw} km`;
    const whole = Math.floor(Math.abs(value));
    const fraction = Math.abs(value) - whole;
    let unit = "kilometrów";
    if (fraction > 0) unit = "kilometra";
    else if (whole === 1) unit = "kilometr";
    else if (whole % 10 >= 2 && whole % 10 <= 4 && (whole % 100 < 12 || whole % 100 > 14)) unit = "kilometry";
    return `${raw} ${unit}`;
  }

  function speakableText(text) {
    let spoken = stripMarkdown(text);
    spoken = spoken.replace(/zł\s*\/\s*m(?:²|2)/gi, "złotych za metr kwadratowy");
    spoken = spoken.replace(/m(?:²|2)(?![0-9A-Za-z])/gi, "metrów kwadratowych");
    spoken = spoken.replace(/(\d+(?:[.,]\d+)?)\s*km\b/gi, (_, amount) => kmPhrase(amount));
    spoken = spoken.replace(/\bMPZP\b/g, "em pe zet pe");
    spoken = spoken.replace(/\bRCN\b/g, "er ce en");
    spoken = spoken.replace(/\bS7\b/g, "es siedem");
    spoken = spoken.replace(/\bGESUT\b/g, "gesut");
    return spoken;
  }

  function recognitionSupported() {
    return typeof SpeechRecognition === "function";
  }

  function synthesisSupported() {
    return Boolean(root.speechSynthesis && root.SpeechSynthesisUtterance);
  }

  function polishVoice() {
    if (!synthesisSupported()) return null;
    const voices = root.speechSynthesis.getVoices() || [];
    return voices.find((voice) => String(voice.lang || "").toLowerCase().startsWith("pl")) || null;
  }

  let activeRecognition = null;
  let activeButton = null;
  let speakingButton = null;

  function setMicState(button, state, message) {
    if (!button) return;
    button.dataset.state = state;
    button.classList.toggle("is-listening", state === "listening");
    button.setAttribute("aria-pressed", state === "listening" ? "true" : "false");
    const label = state === "listening" ? "Zatrzymaj nasłuch" : "Podyktuj pytanie";
    button.setAttribute("aria-label", label);
    button.title = label;
    const status = button.parentElement && button.parentElement.querySelector(".voice-status");
    if (status) {
      status.hidden = !message;
      status.textContent = message || "";
    }
  }

  function stopListening() {
    if (activeRecognition) {
      try { activeRecognition.stop(); } catch { /* nasłuch mógł już się zakończyć */ }
    }
    if (activeButton) setMicState(activeButton, "idle", "");
    activeRecognition = null;
    activeButton = null;
  }

  function attachDictation(field, label) {
    if (!field || field.dataset.voiceBound === "1") return;
    field.dataset.voiceBound = "1";
    const wrap = document.createElement("div");
    wrap.className = "voice-row";
    field.parentNode.insertBefore(wrap, field);
    wrap.appendChild(field);
    if (!recognitionSupported()) return;
    const button = document.createElement("button");
    button.type = "button";
    button.className = "voice-btn voice-mic";
    button.innerHTML = '<svg class="voice-mic-icon" aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><rect x="9" y="3" width="6" height="11" rx="3"></rect><path d="M6 11a6 6 0 0 0 12 0"></path><path d="M12 17v4"></path></svg><span class="voice-btn-label">Podyktuj</span>';
    button.setAttribute("aria-label", label || "Podyktuj pytanie");
    button.setAttribute("aria-pressed", "false");
    const status = document.createElement("p");
    status.className = "voice-status note";
    status.hidden = true;
    wrap.appendChild(button);
    wrap.appendChild(status);

    button.addEventListener("click", () => {
      if (activeButton === button && activeRecognition) {
        stopListening();
        return;
      }
      stopListening();
      stopSpeaking();
      const recognition = new SpeechRecognition();
      recognition.lang = "pl-PL";
      recognition.interimResults = true;
      recognition.continuous = false;
      const base = field.value ? `${field.value.trim()} ` : "";
      activeRecognition = recognition;
      activeButton = button;
      setMicState(button, "listening", "Trwa nasłuch…");
      recognition.onresult = (event) => {
        let interim = "";
        let finalText = "";
        for (let i = event.resultIndex; i < event.results.length; i += 1) {
          const piece = event.results[i][0] ? event.results[i][0].transcript : "";
          if (event.results[i].isFinal) finalText += piece;
          else interim += piece;
        }
        field.value = `${base}${finalText}${interim}`.trim();
        field.dispatchEvent(new Event("input", { bubbles: true }));
      };
      recognition.onerror = (event) => {
        const denied = event && (event.error === "not-allowed" || event.error === "service-not-allowed");
        setMicState(button, "error", denied ? "Brak zgody na mikrofon." : "Mikrofon jest niedostępny w tej przeglądarce.");
        activeRecognition = null;
        activeButton = null;
      };
      recognition.onend = () => {
        if (activeButton === button) setMicState(button, "idle", "");
        if (activeRecognition === recognition) {
          activeRecognition = null;
          activeButton = null;
        }
      };
      try {
        recognition.start();
      } catch {
        setMicState(button, "error", "Mikrofon jest niedostępny w tej przeglądarce.");
        activeRecognition = null;
        activeButton = null;
      }
    });
  }

  function stopSpeaking() {
    if (synthesisSupported()) root.speechSynthesis.cancel();
    if (speakingButton) {
      speakingButton.textContent = "Odsłuchaj odpowiedź";
      speakingButton.setAttribute("aria-label", "Odsłuchaj odpowiedź");
      speakingButton = null;
    }
  }

  function attachListen(container, getText) {
    if (!container || !synthesisSupported()) return;
    let button = container.querySelector(":scope > .voice-listen");
    if (!button) {
      button = document.createElement("button");
      button.type = "button";
      button.className = "voice-btn voice-listen";
      button.textContent = "Odsłuchaj odpowiedź";
      button.setAttribute("aria-label", "Odsłuchaj odpowiedź");
      container.appendChild(button);
      button.addEventListener("click", () => {
        if (speakingButton === button) {
          stopSpeaking();
          return;
        }
        stopListening();
        stopSpeaking();
        const spoken = speakableText(typeof getText === "function" ? getText() : "");
        if (!spoken) return;
        const utterance = new root.SpeechSynthesisUtterance(spoken);
        utterance.lang = "pl-PL";
        const voice = polishVoice();
        if (voice) utterance.voice = voice;
        utterance.onend = () => {
          if (speakingButton === button) stopSpeaking();
        };
        utterance.onerror = () => {
          if (speakingButton === button) stopSpeaking();
        };
        speakingButton = button;
        button.textContent = "Zatrzymaj";
        button.setAttribute("aria-label", "Zatrzymaj odsłuch");
        root.speechSynthesis.speak(utterance);
      });
    }
  }

  const api = {
    stripMarkdown,
    speakableText,
    recognitionSupported,
    synthesisSupported,
    attachDictation,
    attachListen,
    stopListening,
    stopSpeaking,
  };
  root.RadarVoice = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof window !== "undefined" ? window : globalThis);
