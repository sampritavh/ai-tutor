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
