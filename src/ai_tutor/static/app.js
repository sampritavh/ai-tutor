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
