/* Private picture check shared by the two mobile sign-in drivers. */
(() => {
    if (window.__npiaPictureReady) return;
    window.__npiaPictureReady = true;

    if (window !== window.top) {
        window.addEventListener('message', event => {
            const message = event.data;
            if (event.source !== window.parent || message?.npia !== 'picture-command') return;
            let done = false;
            try {
                if (message.kind === 'tap') {
                    const x = Number(message.x), y = Number(message.y);
                    const target = document.elementFromPoint(x, y);
                    if (target) {
                        for (const type of ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click']) {
                            const EventType = type.startsWith('pointer') ? (window.PointerEvent || MouseEvent) : MouseEvent;
                            target.dispatchEvent(new EventType(type, {
                                bubbles: true, cancelable: true, clientX: x, clientY: y,
                                pointerId: 1, pointerType: 'mouse', isPrimary: true, button: 0, buttons: type.endsWith('down') ? 1 : 0
                            }));
                        }
                        done = true;
                    }
                } else if (message.kind === 'answer') {
                    const input = [...document.querySelectorAll('input')].find(el =>
                        el.getClientRects().length && el.type !== 'hidden' && el.type !== 'checkbox');
                    if (input) {
                        Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, message.value);
                        input.dispatchEvent(new Event('input', {bubbles: true}));
                        input.dispatchEvent(new Event('change', {bubbles: true}));
                        done = true;
                    }
                } else if (message.kind === 'submit') {
                    const buttons = [...document.querySelectorAll('button, input[type="submit"]')].filter(el =>
                        el.getClientRects().length && !el.disabled);
                    const button = buttons.find(el => /submit/i.test(el.textContent || el.value || '')) ||
                        buttons.find(el => el.type === 'submit' && !!el.form);
                    if (button) { button.click(); done = true; }
                }
            } catch (error) { /* Leave the check for a later image or manual completion. */ }
            window.parent.postMessage({npia: 'picture-reply', id: message.id, done}, '*');
        });
        return;
    }

    const clean = value => String(value || '').toLowerCase().replace(/[^0-9a-z\uac00-\ud7a3]/g, '');
    const center = row => ({x: (row.left + row.right) / 2, y: (row.top + row.bottom) / 2});

    function likeness(a, b) {
        if (a === b) return 1;
        if (Math.min(a.length, b.length) >= 4 && (a.startsWith(b) || b.startsWith(a) || a.endsWith(b)))
            return .8 + .15 * Math.min(a.length, b.length) / Math.max(a.length, b.length);
        const previous = Array.from({length: b.length + 1}, (_, i) => i);
        for (let i = 1; i <= a.length; i++) {
            let last = previous[0]; previous[0] = i;
            for (let j = 1; j <= b.length; j++) {
                const old = previous[j];
                previous[j] = Math.min(previous[j] + 1, previous[j - 1] + 1, last + +(a[i - 1] !== b[j - 1]));
                last = old;
            }
        }
        return 1 - previous[b.length] / Math.max(a.length, b.length, 1);
    }

    function mapChoices(words, promptY, scale) {
        const rows = words.filter(row => row.y > promptY - 420 * scale && row.y < promptY - 30 * scale && row.key.length >= 2);
        const choices = rows.map(row => ({key: row.key, x: row.x, y: row.y}));
        for (const first of rows) for (const second of rows) {
            if (second.y - first.y >= 10 * scale && second.y - first.y <= 36 * scale &&
                Math.abs(second.x - first.x) <= 40 * scale)
                choices.push({key: first.key + second.key, x: first.x, y: first.y});
        }
        return choices;
    }

    function matchPlaces(requested, choices) {
        const used = [];
        for (const item of requested) {
            const ranked = choices.map(choice => ({score: likeness(item.key, choice.key), choice}))
                .sort((a, b) => b.score - a.score);
            if (!ranked.length || ranked[0].score < .74 ||
                ranked.some((row, index) => index > 0 && row.score > ranked[0].score - .1 &&
                    Math.abs(row.choice.x - ranked[0].choice.x) > 35)) return null;
            const choice = ranked[0].choice;
            if (used.some(row => Math.abs(row.x - choice.x) < 35 && Math.abs(row.y - choice.y) < 35)) return null;
            used.push(choice);
        }
        return used;
    }

    async function picture(png) {
        const image = new Image();
        image.src = 'data:image/png;base64,' + png;
        await image.decode();
        const canvas = document.createElement('canvas');
        canvas.width = image.naturalWidth; canvas.height = image.naturalHeight;
        const context = canvas.getContext('2d', {willReadFrequently: true});
        context.drawImage(image, 0, 0);
        return context.getImageData(0, 0, canvas.width, canvas.height);
    }

    function patch(image, x, y, radius) {
        const values = new Float32Array(32 * 32);
        for (let py = 0; py < 32; py++) for (let px = 0; px < 32; px++) {
            const ix = Math.round(x + (px / 31 * 2 - 1) * radius);
            const iy = Math.round(y + (py / 31 * 2 - 1) * radius);
            if (ix < 0 || iy < 0 || ix >= image.width || iy >= image.height) return null;
            const at = (iy * image.width + ix) * 4;
            values[py * 32 + px] = image.data[at] * .299 + image.data[at + 1] * .587 + image.data[at + 2] * .114;
        }
        return values;
    }

    function difference(a, b) {
        let total = 0;
        for (let i = 0; i < a.length; i++) total += (a[i] - b[i]) ** 2;
        return total / a.length;
    }

    function iconNumbers(image, matched, legend, scale) {
        const answer = [];
        for (const place of matched) {
            const candidates = [];
            for (let index = 0; index < 4; index++) {
                let best = Infinity;
                for (const dx of [-4, -2, 0, 2, 4]) for (const dy of [-4, -2, 0, 2, 4]) {
                    const mapIcon = patch(image, place.x + dx * scale, place.y - 28 * scale + dy * scale, 16 * scale);
                    if (!mapIcon) continue;
                    for (const shift of [-8, -4, 0, 4, 8]) for (const vertical of [-3, -1, 1, 3]) {
                        const legendIcon = patch(image, legend[index].x + shift * scale,
                            legend[index].y + vertical * scale, 19 * scale);
                        if (legendIcon) best = Math.min(best, difference(mapIcon, legendIcon));
                    }
                }
                candidates.push({score: best, number: index + 1});
            }
            candidates.sort((a, b) => a.score - b.score);
            if (!Number.isFinite(candidates[0].score) || candidates[1].score < candidates[0].score * 1.10) return null;
            answer.push(String(candidates[0].number));
        }
        return answer.join('');
    }

    async function command(frame, kind, values = {}) {
        const id = crypto.randomUUID?.() || String(Math.random());
        const reply = new Promise(resolve => {
            const onReply = event => {
                if (event.source !== frame.contentWindow || event.data?.npia !== 'picture-reply' || event.data.id !== id) return;
                window.removeEventListener('message', onReply); clearTimeout(timer); resolve(!!event.data.done);
            };
            const timer = setTimeout(() => { window.removeEventListener('message', onReply); resolve(false); }, 2500);
            window.addEventListener('message', onReply);
        });
        frame.contentWindow.postMessage({npia: 'picture-command', id, kind, ...values}, '*');
        return reply;
    }

    window.__npiaSolvePicture = async raw => {
        const fail = reason => { window.__npiaPictureStatus = reason; return false; };
        try {
            const snap = JSON.parse(raw);
            const frames = [...document.querySelectorAll('iframe')].filter(el => {
                const rect = el.getBoundingClientRect();
                return rect.width > 150 && rect.height > 150 && getComputedStyle(el).visibility === 'visible';
            }).sort((a, b) => b.getBoundingClientRect().width * b.getBoundingClientRect().height -
                a.getBoundingClientRect().width * a.getBoundingClientRect().height);
            const frame = frames.find(el => /captcha|kaptcha/i.test(el.src || '')) || frames[0];
            if (!frame || !snap?.png || !Array.isArray(snap.words)) return fail('snapshot');
            const frameRect = frame.getBoundingClientRect();
            const xScale = snap.width / window.innerWidth, yScale = snap.height / window.innerHeight;
            const scale = Math.max(.65, Math.min(1.6, frameRect.width * xScale / 690));
            const words = snap.words.map(row => ({...row, ...center(row), key: clean(row.text)}));
            const prompt = words.find(row => /(?:tapeachplace|findthefollowingplaces)/.test(row.key) &&
                (row.key.includes('map') || row.key.includes('place')));
            const submit = words.find(row => row.key === 'submit' && (!prompt || row.y > prompt.y));
            if (!prompt || !submit) return fail('prompt');
            const input = words.find(row => row.y > prompt.y && row.y < submit.y &&
                /entertheanswer|pleaseentertheanswer/.test(row.key));
            const requested = words.filter(row => row.y > prompt.y + (input ? 45 : 25) * scale &&
                row.y < Math.min(prompt.y + 155 * scale, (input?.y || submit.y) - (input ? 60 : 35) * scale) && row.key.length >= 2 &&
                !/^\d+$/.test(row.key)).sort((a, b) => a.x - b.x);
            if (!requested.length || requested.length > 4) return fail('requested');
            const matched = matchPlaces(requested, mapChoices(words, prompt.y, scale));
            if (!matched) return fail('labels');
            const numbered = !!input;
            let answer = null;
            if (numbered) {
                const origin = Math.min(...requested.map(row => row.left)) + 24 * scale;
                const legend = Array.from({length: 4}, (_, index) => ({
                    x: origin + index * 110 * scale, y: (requested[0].y + input.y) / 2
                }));
                answer = iconNumbers(await picture(snap.png), matched, legend, scale);
                if (!answer) return fail('icons');
            }
            if (answer != null) {
                if (!await command(frame, 'answer', {value: answer})) return fail('answer');
                await new Promise(resolve => setTimeout(resolve, 300));
            } else {
                for (const place of matched) {
                    const x = place.x / xScale - frameRect.left;
                    const y = (place.y - 17 * scale) / yScale - frameRect.top;
                    if (x < 0 || y < 0 || x > frameRect.width || y > frameRect.height ||
                        !await command(frame, 'tap', {x, y})) return fail('tap');
                    await new Promise(resolve => setTimeout(resolve, 250));
                }
            }
            const submitted = await command(frame, 'submit');
            window.__npiaPictureStatus = submitted ? 'submitted' : 'submit';
            return submitted;
        } catch (error) { return fail('error'); }
    };
})();
