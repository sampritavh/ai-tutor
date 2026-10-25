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

document.addEventListener("htmx:afterSwap", (e) => {
  renderMath(e.detail.target);
  const box = document.querySelector(".composer textarea");
  if (box) { box.value = ""; box.focus(); }
  scrollChat();
});
