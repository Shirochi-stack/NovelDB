const endpoint = "http://127.0.0.1:__PORT__/rpc/__TOKEN__";

chrome.runtime.onMessage.addListener((message, sender, respond) => {
    if (!sender.tab || !sender.url?.startsWith("https://")) {
        respond({});
        return false;
    }
    fetch(endpoint, {method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({...message, source: sender.url})})
        .then(reply => reply.json()).then(respond).catch(() => respond({}));
    return true;
});
