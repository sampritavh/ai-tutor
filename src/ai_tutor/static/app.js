// Render maths, keep the chat scrolled, and make Enter send.
function renderMath(root) {
  if (!window.katex) return;
  root.querySelectorAll(".math.inline, .math.block").forEach((el) => {
    if (el.dataset.rendered) return;
    try {
      katex.render(el.textContent, el, { displayMode: el.classList.contains("block"), throwOnError: false });
      el.dataset.rendered = "1";
    } catch (e) { /* leave the source visible */ }
  });
}

function scrollChat() {
  window.scrollTo(0, document.body.scrollHeight);
}

document.addEventListener("DOMContentLoaded", () => {
  renderMath(document);
  if (document.body.classList.contains("chat-page")) scrollChat();

  const box = document.querySelector(".composer textarea");
  if (box) {
    box.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        if (box.value.trim()) htmx.trigger(box.form, "submit");
      }
    });
  }
});

function bubble(role, text, extra) {
  const msg = document.createElement("div");
  msg.className = `msg ${role}${extra ? " " + extra : ""}`;
  const b = document.createElement("div");
  b.className = "bubble";
  b.textContent = text; // plain text: never inject what she typed as HTML
  msg.appendChild(b);
  document.getElementById("messages").appendChild(msg);
  return msg;
}

// Show her message in the thread straight away (the reply can take a while).
// htmx has already collected the form data by now, so clearing the box is safe.
let pendingText = "";
document.addEventListener("htmx:beforeRequest", (e) => {
  if (!e.detail.elt.classList.contains("composer")) return;
  const box = e.detail.elt.querySelector("textarea");
  pendingText = box.value;
  bubble("student", pendingText);
  bubble("tutor", "Thinking…", "pending");
  box.value = "";
  scrollChat();
});

document.addEventListener("htmx:afterRequest", (e) => {
  if (!e.detail.elt.classList.contains("composer")) return;
  document.querySelectorAll(".msg.pending").forEach((el) => el.remove());
  const box = e.detail.elt.querySelector("textarea");
  if (!e.detail.successful) {
    bubble("tutor", "Hmm, that didn't go through. Your message is back in the box — please try sending it again.", "error");
    box.value = pendingText; // don't lose what she typed
  }
  setTimeout(() => box.focus(), 0); // after htmx re-enables it
  scrollChat();
});

document.addEventListener("htmx:afterSwap", (e) => {
  renderMath(e.detail.target);
  scrollChat();
});

// ------------------------------------------------------------ worksheets & tests

document.addEventListener("DOMContentLoaded", () => {
  // Show that something is happening while the tutor checks an answer or writes a hint.
  document.querySelectorAll("form[data-busy]").forEach((form) => {
    form.addEventListener("submit", () => {
      form.querySelectorAll("button").forEach((b) => { b.disabled = true; b.dataset.label = b.textContent; });
      const b = form.querySelector("button[type=submit], button");
      if (b) b.textContent = form.dataset.busy;
    });
  });

  // "Are you sure?" on a button or form.
  document.querySelectorAll("[data-confirm]").forEach((el) => {
    const form = el.tagName === "FORM" ? el : el.form;
    form.addEventListener("submit", (e) => {
      if (form.dataset.autoSubmit) return;
      if (!confirm(el.dataset.confirm)) { e.preventDefault(); e.stopImmediatePropagation(); }
    }, { capture: true });
  });

  document.querySelectorAll("[data-print]").forEach((b) => b.addEventListener("click", () => window.print()));

  // Keep test answers in this browser while she works, so a reload doesn't lose them.
  const test = document.getElementById("test-form");
  if (test) {
    const key = `study-buddy-test-${test.dataset.paper}`;
    const saved = JSON.parse(localStorage.getItem(key) || "{}");
    for (const [name, value] of Object.entries(saved)) {
      test.querySelectorAll(`[name="${name}"]`).forEach((el) => {
        if (el.type === "radio") el.checked = el.value === value; else el.value = value;
      });
    }
    test.addEventListener("input", () => {
      const data = {};
      new FormData(test).forEach((v, k) => { data[k] = v; });
      localStorage.setItem(key, JSON.stringify(data));
    });
    test.addEventListener("submit", () => localStorage.removeItem(key));

    // Countdown; hands the test in by itself when time is up.
    const timer = document.querySelector(".timer[data-started]");
    if (timer) {
      const end = new Date(timer.dataset.started + (timer.dataset.started.endsWith("Z") || timer.dataset.started.includes("+") ? "" : "Z")).getTime()
        + Number(timer.dataset.minutes) * 60000;
      const tick = () => {
        const left = Math.max(0, Math.round((end - Date.now()) / 1000));
        timer.textContent = `⏱ ${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`;
        timer.classList.toggle("low", left < 120);
        if (left === 0) { clearInterval(handle); test.dataset.autoSubmit = "1"; test.requestSubmit(); }
      };
      const handle = setInterval(tick, 1000);
      tick();
    }
  }
});

// ------------------------------------------------------------ voice: 🔊 read aloud, 🎤 speak an answer

// Read aloud uses the computer's own voices (no internet), preferring an Indian-English one.
let voice = null;
function pickVoice() {
  const all = speechSynthesis.getVoices().filter((v) => v.localService);
  voice = all.find((v) => v.lang === "en-IN") || all.find((v) => v.lang.startsWith("en-GB"))
    || all.find((v) => v.lang.startsWith("en")) || null;
}
if ("speechSynthesis" in window) {
  pickVoice();
  speechSynthesis.addEventListener("voiceschanged", pickVoice);
}

function spokenText(el) {
  const c = el.cloneNode(true);
  c.querySelectorAll("button, .meta, .katex-html, annotation").forEach((n) => n.remove());
  return c.textContent.replace(/[_]{2,}/g, " blank ").replace(/[*#>`|]/g, " ")
    // emoji make some voices say their names ("sparkles"), so drop them
    .replace(/\p{Extended_Pictographic}️?/gu, " ").replace(/\s+/g, " ").trim();
}

let speakingBtn = null;
function speak(el, btn) {
  const wasMine = speakingBtn === btn;
  speechSynthesis.cancel();
  if (speakingBtn) speakingBtn.classList.remove("on");
  speakingBtn = null;
  if (wasMine) return; // second tap stops it
  const u = new SpeechSynthesisUtterance(spokenText(el));
  if (voice) u.voice = voice;
  u.lang = voice ? voice.lang : "en-IN";
  u.rate = 0.92;
  u.onend = u.onerror = () => { btn.classList.remove("on"); if (speakingBtn === btn) speakingBtn = null; };
  btn.classList.add("on");
  speakingBtn = btn;
  speechSynthesis.speak(u);
}

function addSpeakButtons(root) {
  if (!("speechSynthesis" in window)) return;
  root.querySelectorAll(".msg.tutor:not(.pending) .bubble, [data-speak]").forEach((el) => {
    if (el.querySelector(":scope > .speak")) return;
    const b = document.createElement("button");
    b.type = "button";
    b.className = "speak";
    b.title = "Read it to me";
    b.setAttribute("aria-label", "Read it to me");
    b.textContent = "🔊";
    b.addEventListener("click", () => speak(el, b));
    el.appendChild(b);
  });
}

// 🎤: record in the browser, turn it into words on the Mac, put them in the box for her to check.
const canRecord = !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia && window.MediaRecorder);
let recording = null;

function micNote(btn, text) {
  let n = btn.nextElementSibling;
  if (!n || !n.classList.contains("mic-note")) {
    n = document.createElement("span");
    n.className = "mic-note";
    n.setAttribute("role", "status");
    btn.insertAdjacentElement("afterend", n);
  }
  n.textContent = text;
}

async function toggleMic(input, btn) {
  if (recording) { recording.stop(); return; }
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch {
    micNote(btn, "The microphone isn't switched on. Ask Mum or Dad to allow it.");
    btn.classList.add("error");
    return;
  }
  const type = ["audio/webm;codecs=opus", "audio/mp4", "audio/webm"].find((t) => MediaRecorder.isTypeSupported(t)) || "";
  const rec = new MediaRecorder(stream, type ? { mimeType: type } : {});
  const parts = [];
  rec.ondataavailable = (e) => { if (e.data.size) parts.push(e.data); };
  const limit = setTimeout(() => rec.state === "recording" && rec.stop(), 60000);
  rec.onstop = async () => {
    clearTimeout(limit);
    stream.getTracks().forEach((t) => t.stop());
    recording = null;
    btn.classList.remove("rec");
    btn.classList.add("busy");
    btn.textContent = "…";
    btn.disabled = true;
    micNote(btn, "Writing down what you said…");
    try {
      const form = new FormData();
      form.append("audio", new Blob(parts, { type: rec.mimeType || type }), "speech");
      const r = await fetch("/speech", { method: "POST", body: form });
      const data = await r.json();
      if (!r.ok) throw new Error(data.error || "Sorry, that didn't work.");
      if (data.text) {
        const sep = input.value && !/\s$/.test(input.value) ? " " : "";
        input.value = (input.value + sep + data.text).slice(0, Number(input.maxLength) > 0 ? input.maxLength : 2000);
        input.dispatchEvent(new Event("input", { bubbles: true }));
        micNote(btn, "");
      } else {
        micNote(btn, "I didn't hear anything. Try again, a bit louder?");
      }
      btn.classList.remove("error");
    } catch (err) {
      micNote(btn, err.message);
      btn.classList.add("error");
    } finally {
      btn.classList.remove("busy");
      btn.textContent = "🎤";
      btn.disabled = false;
      input.focus();
    }
  };
  recording = rec;
  rec.start();
  btn.classList.add("rec");
  btn.classList.remove("error");
  btn.textContent = "⏹";
  btn.title = "Tap when you've finished talking";
  micNote(btn, "Listening… tap ⏹ when you've finished.");
}

function addMicButtons(root) {
  if (!canRecord) return;
  root.querySelectorAll("[data-voice]").forEach((input) => {
    if (input.dataset.voiceReady) return;
    input.dataset.voiceReady = "1";
    const b = document.createElement("button");
    b.type = "button";
    b.className = "mic";
    b.title = "Tap and talk";
    b.setAttribute("aria-label", "Say it instead of typing");
    b.textContent = "🎤";
    b.addEventListener("click", () => toggleMic(input, b));
    input.insertAdjacentElement("afterend", b);
  });
}

document.addEventListener("DOMContentLoaded", () => { addSpeakButtons(document); addMicButtons(document); });
document.addEventListener("htmx:afterSettle", () => addSpeakButtons(document));
