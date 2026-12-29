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
        const roots = document.querySelectorAll(
            "article.novel-reader, .novel-reader-wrap article, .novel-reader, #novel_content, " +
            ".novel-content, .novel_content, .chapter-content, .episode-content");
        const excluded = 'button,iframe,ins,nav,header,aside,footer,details,form,' +
            '[class*="banner"],[class*="comment"],[class*="series-card"]';
        // A detached clone loses CSS visibility and can include hidden placeholder text.
        let fallback = [];
        for (const root of roots) {
            if (root.closest(excluded)) continue;
            const parts = [];
            const blocks = "p,div,section,article,blockquote";
            const nodes = [root, ...root.querySelectorAll(blocks + ",img")];
            for (const node of nodes) {
                if (node.closest(excluded) || !visible(node)) continue;
                if (node.tagName !== "IMG" && node.querySelector(blocks + "," + excluded)) continue;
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
                const value = node.innerText.normalize("NFC").replace(
                    /[\u200B-\u200F\u202A-\u202F\u2060-\u2069\uFEFF\u00AD]/g, ""
                ).replace(/[\u2028\u2029]/g, "\n").replace(/\u00a0/g, " ").trim();
                if (value && !value.includes("\uB313\uAE00\uC744 \uBD88\uB7EC\uC624\uB294 \uC911") &&
                    !value.startsWith("\uC774 \uC791\uD488\uC740 \uAD6C\uAE00\uC5D0\uC11C")) parts.push({text: value});
            }
            if (readable(parts)) return parts;
            if (!fallback.length || parts.some(part => part.text)) fallback = parts;
        }
        return fallback;
    };
    const measure = parts => {
        const text = parts.map(part => part.text || "").join("\n");
        let syllables = 0, finals = 0;
        for (const character of text) {
            const code = character.charCodeAt(0) - 0xac00;
            if (code >= 0 && code < 11172) {
                syllables++;
                if (code % 28) finals++;
            }
        }
        return {syllables, finals};
    };
    const readable = parts => {
        const {syllables, finals} = measure(parts);
        // Match _bkr_valid_prose and scrambled_hangul, including the minimum sample size.
        return syllables >= 50 && (syllables < 200 || finals / syllables <= .8);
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
    const visible = node => node && node.getClientRects().length &&
        node.checkVisibility({checkOpacity: true, checkVisibilityCSS: true});
    const sliderImage = async root => {
        const image = [...root.querySelectorAll("img,canvas")].find(node => {
            const box = node.getBoundingClientRect();
            return visible(node) && box.width >= 200 && box.height >= 100 &&
                (node.tagName === "CANVAS" || node.naturalWidth > 0);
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
        const unreadableGraceMs = 30000;
        let unreadableSince = null;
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
                document.querySelector('main[role="status"]');
            const image = root?.querySelector("[data-bk-puzzle-tap] img, #im");
            const prompt = root?.querySelector("[data-bk-puzzle-q], #q");
            const question = visible(prompt) && prompt.textContent.trim();
            const symbols = visible(image) && image.naturalWidth > 0 &&
                image.src?.startsWith("data:image/") && question;
            const handle = root?.querySelector('button[aria-label^="\uC870\uAC01 \uBC00\uAE30"]');
            const slider = visible(handle) && !handle.disabled && !symbols ? await sliderImage(root) : null;
            // A leftover control or a previous submission is not evidence of a current picture.
            if (!symbols && !slider) lastSubmission = 0;
            // Count only continuous unreadable prose. Verification can replace the entire reader.
            if (symbols || slider || !parts.some(part => part.text)) {
                unreadableSince = null;
            } else {
                unreadableSince ??= Date.now();
            }
            if (symbols && image.src !== seen) {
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
            } else if (slider && !lastSubmission) {
                const answer = await rpc({op: "solve", id: task.id, kind: "slider", image: slider});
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
            } else if (unreadableSince !== null && Date.now() - unreadableSince >= unreadableGraceMs) {
                await rpc({op: "error", id: task.id, reason: "scrambled", ...measure(parts)});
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
