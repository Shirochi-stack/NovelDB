const statusLine = document.querySelector("#status");
document.querySelector("#copy").onclick = async () => {
  try {
    const [tab] = await chrome.tabs.query({active: true, currentWindow: true});
    const [frame] = await chrome.scripting.executeScript({
      target: {tabId: tab.id},
      func: () => {
        if (!["http:", "https:"].includes(location.protocol)) return null;
        const selection = window.getSelection();
        if (!selection || selection.isCollapsed) return null;
        return {title: document.title, text: selection.toString().trim(), origin: location.origin};
      }
    });
    if (!frame.result?.text) {
      statusLine.textContent = "Select chapter text on the page first.";
      return;
    }
    await navigator.clipboard.writeText("NovelDB-selection-1\n" + JSON.stringify(frame.result));
    statusLine.textContent = "Copied. Click Add from clipboard in NovelDB.";
  } catch {
    statusLine.textContent = "Cannot copy from this tab. Check extension access and try again.";
  }
};
