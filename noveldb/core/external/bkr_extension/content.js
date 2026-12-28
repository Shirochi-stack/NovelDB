(() => {
    const domain = "\u0062\u006f\u006f\u006b\u006b\u006f\u0072.com";
    if ((location.hostname !== domain && !location.hostname.endsWith("." + domain)) ||
        !/\/\d+-ep-[\w-]+\/?$/.test(location.pathname)) return;

    const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
    const rpc = async message => {
        try { return await chrome.runtime.sendMessage(message) || {}; }
        catch { return {}; }
    };
    const current = () => {
        const root = document.querySelector(
            "article.novel-reader, .novel-reader-wrap article, .novel-reader, #novel_content, " +
            ".novel-content, .novel_content, .chapter-content, .episode-content");
        if (!root) return [];
        const copy = root.cloneNode(true);
        copy.querySelectorAll(
            'script,style,noscript,button,iframe,ins,nav,header,aside,footer,details,section,form,' +
            '[hidden],[class*="banner"],[class*="comment"],[class*="series-card"]'
        ).forEach(node => node.remove());
        copy.querySelectorAll("br").forEach(node => node.replaceWith("\n"));
        const parts = [];
        for (const node of copy.querySelectorAll("p,img")) {
            if (node.tagName === "IMG") {
                const source = node.getAttribute("data-src") || node.getAttribute("src");
                if (source) {
                    try {
                        const url = new URL(source, location.href);
                        if (/^https?:$/.test(url.protocol)) parts.push({url: url.href});
                    } catch { /* Ignore a broken image reference. */ }
                }
                continue;
            }
            const value = node.textContent.replace(
                /[\u200B-\u200F\u202A-\u202F\u2060-\u2069\uFEFF\u00AD]/g, ""
            ).replace(/[\u2028\u2029]/g, "\n").replace(/\u00a0/g, " ").trim();
            if (value && !value.includes("\uB313\uAE00\uC744 \uBD88\uB7EC\uC624\uB294 \uC911") &&
                !value.startsWith("\uC774 \uC791\uD488\uC740 \uAD6C\uAE00\uC5D0\uC11C")) parts.push({text: value});
        }
        return parts;
    };
    const readable = parts => {
        const text = parts.map(part => part.text || "").join("\n");
        let syllables = 0, finals = 0;
        for (const character of text) {
            const code = character.charCodeAt(0) - 0xac00;
            if (code >= 0 && code < 11172) {
                syllables++;
                if (code % 28) finals++;
            }
        }
        return syllables >= 50 && finals / syllables <= .8;
    };
    const refresh = root => {
        const button = root.querySelector("#nw") || [...root.querySelectorAll("button")].find(
            item => /\uC0C8 \uADF8\uB9BC|New picture/i.test(item.textContent || ""));
        if (!button || button.disabled) return false;
        button.click();
        return true;
    };
    const submitSymbols = (root, answer) => {
        if (answer.kind === "grid") {
            const cells = [...root.querySelectorAll('button[aria-label^="\uCE78"], .c')];
            const rows = Math.round(answer.height / (answer.width / 3));
            if (cells.length !== rows * 3) return false;
            for (const [x, y] of answer.points) {
                const index = Math.min(rows - 1, Math.floor(y * rows / answer.height)) * 3 +
                    Math.min(2, Math.floor(x * 3 / answer.width));
                cells[index].click();
            }
            const confirm = root.querySelector("#ok") || [...root.querySelectorAll("button")].find(
                button => /\uD655\uC778/.test(button.textContent || ""));
            if (!confirm || confirm.disabled) return false;
            confirm.click();
            return true;
        }
        const tap = root.querySelector("[data-bk-puzzle-tap], #bx");
        if (!tap) return false;
        const box = tap.getBoundingClientRect();
        if (!box.width || !box.height) return false;
        for (const [x, y] of answer.points) {
            const clientX = box.left + x * box.width / answer.width;
            const clientY = box.top + y * box.height / answer.height;
            for (const type of ["pointerdown", "pointerup", "click"])
                tap.dispatchEvent(new PointerEvent(type, {bubbles: true, cancelable: true,
                    pointerType: "mouse", clientX, clientY}));
        }
        return true;
    };
    const submitSlider = (root, answer) => {
        const handle = root.querySelector('button[aria-label^="\uC870\uAC01 \uBC00\uAE30"]');
        if (!handle || !Number.isFinite(answer.move)) return false;
        let remaining = Math.round(answer.move);
        for (let count = 0; count < 120 && remaining; count++) {
            const fine = Math.abs(remaining) < 4;
            const right = remaining > 0;
            const key = right ? "ArrowRight" : "ArrowLeft";
            handle.dispatchEvent(new KeyboardEvent("keydown", {key, code: key, shiftKey: fine,
                bubbles: true, cancelable: true}));
            remaining -= (right ? 1 : -1) * (fine ? 1 : 4);
        }
        if (remaining) return false;
        handle.dispatchEvent(new KeyboardEvent("keydown", {key: "Enter", code: "Enter",
            bubbles: true, cancelable: true}));
        return true;
    };
    const sliderImage = async root => {
        const image = [...root.querySelectorAll("img,canvas")].find(node => {
            const box = node.getBoundingClientRect();
            return box.width >= 200 && box.height >= 100;
        });
        if (!image) return null;
        if (image.tagName === "CANVAS") return image.toDataURL("image/png");
        if (image.src.startsWith("data:image/")) return image.src;
        try {
            await image.decode();
            const canvas = document.createElement("canvas");
            canvas.width = image.naturalWidth;
            canvas.height = image.naturalHeight;
            canvas.getContext("2d").drawImage(image, 0, 0);
            return canvas.toDataURL("image/png");
        } catch { return null; }
    };

    const waitForNext = async id => {
        while (true) {
            const next = await rpc({op: "next", id});
            if (next.id && next.id !== id && next.url) {
                location.assign(next.url);
                return;
            }
            await pause(500);
        }
    };
    let activeTaskId = "";
    const run = async () => {
        let task = {};
        for (let i = 0; i < 30 && !task.id; i++) {
            task = await rpc({op: "hello", url: location.href});
            if (!task.id) await pause(300);
        }
        if (!task.id) return;
        activeTaskId = task.id;
        if (task.done) return waitForNext(task.id);
        const deadline = Date.now() + 90000;
        let seen = "", refreshes = 0, submissions = 0, lastSubmission = 0;
        while (Date.now() < deadline) {
            const parts = current();
            if (readable(parts)) {
                await rpc({op: "result", id: task.id, parts});
                return waitForNext(task.id);
            }
            const text = (document.body?.innerText || "").replace(/\s+/g, " ");
            if (/too many verifications in a short time|\uC9E7\uC740 \uC2DC\uAC04\uC5D0 \uD655\uC778\uC774 \uB108\uBB34 \uB9CE\uC774 \uBC18\uBCF5/i.test(text)) {
                await rpc({op: "error", id: task.id, reason: "limited"});
                return waitForNext(task.id);
            }
            const root = document.querySelector("[data-bk-puzzle]") ||
                document.querySelector('main[role="status"]') || document.body;
            const image = root.querySelector("[data-bk-puzzle-tap] img, #im");
            const question = root.querySelector("[data-bk-puzzle-q], #q")?.textContent || "";
            if (image?.src.startsWith("data:image/") && question && image.src !== seen) {
                seen = image.src;
                const answer = await rpc({op: "solve", id: task.id, kind: "symbols",
                    question, image: image.src});
                if (answer.points?.length && submitSymbols(root, answer)) {
                    submissions++;
                    lastSubmission = Date.now();
                    await rpc({op: "status", id: task.id, value: "submitted"});
                } else if (refreshes < 3 && refresh(root)) {
                    refreshes++;
                    await rpc({op: "status", id: task.id, value: "refreshed"});
                } else {
                    await rpc({op: "error", id: task.id, reason: "puzzle"});
                    return waitForNext(task.id);
                }
            } else if (root.querySelector('button[aria-label^="\uC870\uAC01 \uBC00\uAE30"]') &&
                !lastSubmission) {
                const data = await sliderImage(root);
                const answer = data && await rpc({op: "solve", id: task.id, kind: "slider", image: data});
                if (answer && submitSlider(root, answer)) {
                    submissions++;
                    lastSubmission = Date.now();
                    await rpc({op: "status", id: task.id, value: "submitted"});
                } else {
                    await rpc({op: "error", id: task.id, reason: "puzzle"});
                    return waitForNext(task.id);
                }
            } else if (lastSubmission && Date.now() - lastSubmission > 12000) {
                if (submissions >= 3 || refreshes >= 3 || !refresh(root)) {
                    await rpc({op: "error", id: task.id, reason: "puzzle"});
                    return waitForNext(task.id);
                }
                refreshes++;
                lastSubmission = 0;
                await rpc({op: "status", id: task.id, value: "refreshed"});
            } else if (parts.some(part => part.text) && !image && !lastSubmission &&
                Date.now() > deadline - 85000) {
                await rpc({op: "error", id: task.id, reason: "scrambled"});
                return waitForNext(task.id);
            }
            await pause(350);
        }
        await rpc({op: "error", id: task.id, reason: "timeout"});
        return waitForNext(task.id);
    };
    run().catch(() => {
        if (activeTaskId) rpc({op: "error", id: activeTaskId, reason: "script"});
    });
})();
