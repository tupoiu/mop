// Markdown for assistant text. marked parses, DOMPurify sanitises.
// Model output is untrusted: nothing reaches innerHTML unsanitised.

import { marked } from "./vendor/marked.esm.js";
import DOMPurify from "./vendor/purify.es.js";

function escapeHtml(text) {
  return text.replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
}

marked.use({
  gfm: true,
  breaks: true,
  renderer: {
    // An image becomes a link. See FORBID_TAGS below.
    image({ href, text }) {
      return `<a href="${escapeHtml(href)}">${escapeHtml(text || href)}</a>`;
    },
  },
});

// Links open in a new tab and cannot reach the opener.
DOMPurify.addHook("afterSanitizeAttributes", (node) => {
  if (node.tagName === "A" && node.hasAttribute("href")) {
    node.setAttribute("target", "_blank");
    node.setAttribute("rel", "noopener noreferrer");
  }
});

// No tag that loads a remote resource on its own. A model that has read a
// hostile web page could otherwise leak the chat through an image URL.
const SANITIZE = {
  USE_PROFILES: { html: true },
  FORBID_TAGS: [
    "img", "picture", "source", "video", "audio", "track",
    "style", "form", "input", "button", "textarea", "select", "iframe",
  ],
  FORBID_ATTR: ["style", "background", "poster"],
};

export function renderMarkdown(el, text) {
  el.innerHTML = DOMPurify.sanitize(marked.parse(text), SANITIZE);
  for (const pre of el.querySelectorAll("pre")) addCopyButton(pre);
}

function addCopyButton(pre) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "copy-code";
  button.textContent = "Copy";
  button.addEventListener("click", async () => {
    const code = pre.querySelector("code");
    try {
      await navigator.clipboard.writeText((code || pre).textContent);
      button.textContent = "Copied";
    } catch {
      button.textContent = "Copy failed";
    }
    setTimeout(() => (button.textContent = "Copy"), 1500);
  });
  pre.appendChild(button);
}
