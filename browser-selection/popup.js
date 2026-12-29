// This function runs in the active tab only when the user opens the popup.
function chapterFromTab() {
  if (!["http:", "https:"].includes(location.protocol)) return null;
  const page = {title: document.title, origin: location.origin};
  const selected = window.getSelection()?.toString().trim();
  if (selected) return {...page, text: selected, manual: true};

  const skip = "nav,aside,header,footer,form,dialog,button,select,textarea,script,style," +
    "noscript,[hidden],[inert],[aria-hidden=true],[role=navigation],[role=dialog]," +
    "[contenteditable=true],.comments,#comments,.advertisement,.pagination";
  const reader = '[itemprop="articleBody"],.chapter-content,#chapter-content,.chapter-body,' +
    '.reader-content,#reader-content,.reading-content,.entry-content,.post-content';
  const roots = new Map();
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const parent = node.parentElement;
    if (!parent || parent.closest(skip) || !parent.getClientRects().length) continue;
    if (parent.checkVisibility && !parent.checkVisibility({opacityProperty: true, visibilityProperty: true})) continue;
    if (getComputedStyle(parent).visibility !== "visible") continue;
    const block = parent.closest("p,div,li,blockquote,pre,h1,h2,h3,h4,section,article,main");
    if (!block) continue;
    const root = block.closest(reader) || block.closest("article,main,[role=main]") ||
      block.parentElement?.closest("div,section") || block;
    if (!roots.has(root)) roots.set(root, {lines: [], linked: 0});
    const group = roots.get(root);
    if (parent.closest("a")) group.linked += node.data.trim().length;
    const last = group.lines.at(-1);
    if (last && last.block === block && !node.previousSibling?.matches?.("br")) {
      last.text += node.data;
    } else {
      group.lines.push({block, text: node.data});
    }
  }
  let best = null;
  let score = 0;
  for (const [root, group] of roots) {
    const lines = group.lines.map(line => line.text.trim()).filter(Boolean);
    const text = lines.join("\n");
    if (text.length < 80 || group.linked > text.length * 0.3) continue;
    const semantic = root.matches(reader) || root.matches("article,main,[role=main]");
    if (!semantic && lines.filter(line => line.length >= 20).length < 2) continue;
    const weight = root.matches(reader) ? 4 : semantic ? 2 : 1;
    const rank = (text.length - group.linked) * weight;
    if (rank > score) {
      best = {...page, text, manual: false};
      score = rank;
    }
  }
  return best;
}

const statusLine = document.querySelector("#status");
const preview = document.querySelector("#preview");
const copy = document.querySelector("#copy");

async function prepare() {
  try {
    const [tab] = await chrome.tabs.query({active: true, currentWindow: true});
    const [frame] = await chrome.scripting.executeScript({
      target: {tabId: tab.id}, func: chapterFromTab
    });
    if (!frame.result?.text) {
      statusLine.textContent = "No clear chapter found. Select text on the page and reopen this popup.";
      return;
    }
    const {title, origin, text, manual} = frame.result;
    preview.value = text;
    preview.hidden = false;
    const update = () => {
      copy.disabled = !preview.value.trim();
      statusLine.textContent = (manual ? "Your selection" : "Detected text") +
        " · " + preview.value.length + " characters. Edit before copying if needed.";
    };
    preview.oninput = update;
    update();
    copy.onclick = async () => {
      const payload = "NovelDB-selection-1\n" + JSON.stringify({title, origin, text: preview.value.trim()});
      if (payload.length > 2000000) {
        statusLine.textContent = "Too much text. Shorten the preview and try again.";
        return;
      }
      try {
        await navigator.clipboard.writeText(payload);
        statusLine.textContent = "Copied. Click Add from clipboard in NovelDB.";
      } catch {
        statusLine.textContent = "Could not copy. Check clipboard access and try again.";
      }
    };
  } catch {
    statusLine.textContent = "Cannot read this tab. Check extension access and try again.";
  }
}
prepare();
