/*
 * The generic fallback engine for the mobile apps: any site's metadata, chapter list and chapter
 * text, without site rules. A port of the desktop's noveldb/core/engines/generic.py; keep the two
 * in step. The Android and iOS apps ship copies of this file (tests/test_generic_lib.py checks them).
 *
 * It runs in the book's own web view page, so the page the site's scripts built is the first one read
 * (the desktop's "render"); a list that loads as you scroll is scrolled here. Further pages come
 * through the page's fetch (same site) or the app's transport (other sites, refused requests).
 *
 * window.__GEN_parseBook(url)        -> JSON book {bookname, author, ..., chapters: [{url, name}]}, or {error}
 * window.__GEN_parseChapter(json)    -> JSON chapter {chapterName, contentHtml, contentText}, or {error}
 */
(function () {
if (window.__GEN_READY) { return; }
try {

const GEN_API = 1;
const nativeFetch = window.fetch.bind(window);
const bkrLimited = new Set();
const bkrPuzzleUnmatched = new Set();

const CHAPTER_WORDS = new RegExp(
    "(chapter|chap\\b|ch\\.?\\s*\\d|episode|ep\\.?\\s*\\d|\\bpart\\s*\\d|prologue|epilogue|side ?story|extra|" +
    "глава|capítulo|capitulo|chapitre|kapitel|bölüm|bab\\s*\\d|chương|ตอน|" +
    "第\\s*[\\d零一二三四五六七八九十百千两]+\\s*[章节話话回卷集]|\\d+\\s*[화話话章回]|[화話]\\s*$)", "i");
const NEXT_WORDS = new RegExp(
    "^\\s*(next(\\s+chapter)?|next\\s*»|»|›|→|下一章|下一页|下章|下一話|下一话|다음\\s*화?|다음 ?페이지|次へ|次の話|" +
    "siguiente|suivant|próximo|weiter|далее|следующая|sonraki)\\s*[»›>→]*\\s*$", "i");
const NEXT_PAGE_WORDS = /(下一页|下页|next\s*page|다음\s*페이지|次のページ|página siguiente|page suivante)/i;
const BAD_BLOCKS = new RegExp(
    "(comment|share|social|sidebar|footer|header|nav|menu|breadcrumb|related|recommend|" +
    "advert|\\bads?\\b|sponsor|banner|popup|modal|cookie|subscribe|newsletter|login|rating|" +
    "widget|pagination|pager|toolbar|copyright)", "i");
const GOOD_BLOCKS = new RegExp(
    "(chapter|content|text|reader|reading|entry|article|post-body|novel|story|txt|" +
    "main|nr_?content|booktxt|bookcontent)", "i");
const SECOND_LEVEL = new Set(["co", "com", "ne", "net", "or", "org", "go", "ac", "ed", "gov", "edu"]);

const MAX_LIST_PAGES = 150;
const MAX_CHAIN = 400;
const MAX_CHAPTER_PAGES = 15;
const MAX_MANGA_PAGES = 250;

// -- pages ------------------------------------------------------------------------------------------

const MOJIBAKE = /[ÂÃâ][\u0080-¿€‚-„‘-”™œš]/;
const WESTERN = ["iso-8859-1", "latin-1", "latin1", "windows-1252", "cp1252", "us-ascii", "ascii"];
// The characters cp1252 puts at 0x80-0x9f.
const CP1252 = {
    0x20ac: 0x80, 0x201a: 0x82, 0x0192: 0x83, 0x201e: 0x84, 0x2026: 0x85, 0x2020: 0x86, 0x2021: 0x87,
    0x02c6: 0x88, 0x2030: 0x89, 0x0160: 0x8a, 0x2039: 0x8b, 0x0152: 0x8c, 0x017d: 0x8e, 0x2018: 0x91,
    0x2019: 0x92, 0x201c: 0x93, 0x201d: 0x94, 0x2022: 0x95, 0x2013: 0x96, 0x2014: 0x97, 0x02dc: 0x98,
    0x2122: 0x99, 0x0161: 0x9a, 0x203a: 0x9b, 0x0153: 0x9c, 0x017e: 0x9e, 0x0178: 0x9f
};

/** UTF-8 text that was read as Latin-1 ("â€™" for "’"), put right. */
function repair(text) {
    if (!text || !MOJIBAKE.test(text)) {
        return text;
    }
    let bytes = new Uint8Array(text.length);
    for (let i = 0; i < text.length; i++) {
        let code = text.charCodeAt(i);
        if (code < 0x100) {
            bytes[i] = code;
        } else if (CP1252[code] !== undefined) {
            bytes[i] = CP1252[code];
        } else {
            return text;
        }
    }
    try {
        return new TextDecoder("utf-8", { fatal: true }).decode(bytes);
    } catch (e) {
        return text;
    }
}

/** The page's text in the charset its meta tag or headers declare; a Western or missing one that is valid UTF-8 is UTF-8. */
function decode(bytes, headers) {
    let head = "";
    for (let i = 0; i < Math.min(bytes.length, 4096); i++) {
        head += String.fromCharCode(bytes[i]);
    }
    let match = /<meta[^>]+charset\s*=\s*["']?\s*([\w-]+)/i.exec(head) || /charset=([\w-]+)/i.exec(String(headers || ""));
    let charset = (match ? match[1] : "utf-8").toLowerCase();
    charset = { gb2312: "gb18030", gbk: "gb18030", "x-gbk": "gb18030" }[charset] || charset;
    if (WESTERN.includes(charset) || charset === "utf-8" || charset === "utf8") {
        try {
            return repair(new TextDecoder("utf-8", { fatal: true }).decode(bytes));
        } catch (e) {
            // not UTF-8 after all
        }
    }
    try {
        return repair(new TextDecoder(charset).decode(bytes));
    } catch (e) {
        return repair(new TextDecoder("utf-8").decode(bytes));
    }
}

function transport() {
    return window.__GEN_transport || window.__noveldb_engine_transport || window.__npia_gm_xmlhttp_request || null;
}

function base64ToBytes(text) {
    let binary = atob(text || "");
    let bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) {
        bytes[i] = binary.charCodeAt(i);
    }
    return bytes;
}

/** The page as a browser shows it, including the site's scripts and session cookies. */
async function renderedPage(url) {
    let carrier = transport();
    if (carrier == null) return null;
    const bkr = isBkr(url) && /\/\d+-ep-[\w-]+\/?$/.test(new URL(url).pathname);
    const script = bkr
        ? `const bkrSymbolAnswer = ${bkrSymbolAnswer.toString()};` +
          `const bkrSubmitSymbols = ${bkrSubmitSymbols.toString()};` +
          `(${waitForBkrReader.toString()})(${JSON.stringify(url)}, ${scrambledHangul.toString()}, ${bkrPuzzleDisplacement.toString()})`
        : "document.documentElement.outerHTML";
    let shown = await carrier({ op: "window", url, script, delay: bkr ? 0 : 1200 });
    if (shown && shown.pending && window.__noveldb_async) {
        shown = await window.__noveldb_async.wait(shown.pending);
    }
    if (bkr && (shown?.value === "BKR:429" || /HTTP 429/.test(shown?.error || ""))) {
        bkrLimited.add(url);
        await bkrCooldown();
        return null;
    }
    if (bkr && shown?.value === "BKR:puzzle") {
        bkrPuzzleUnmatched.add(url);
        return null;
    }
    return shown && typeof shown.value === "string" && shown.value ? { html: shown.value, url: url } : null;
}

/** {html, url} of a page: the browser for the page's own site, the app's transport otherwise (or when refused). */
async function load(url, referer, extra) {
    let bytes = null;
    let headers = "";
    let finalUrl = url;
    let status = 0;
    let carrier = transport();
    let sameSite = new URL(url).origin === location.origin;
    if (sameSite || carrier == null) {
        try {
            let response = await nativeFetch(url, { credentials: "include", headers: extra || {} });
            status = response.status;
            finalUrl = response.url || url;
            headers = "content-type: " + (response.headers.get("content-type") || "");
            if (status === 429 && isBkr(url)) headers += "\nretry-after: " + (response.headers.get("retry-after") || "");
            bytes = new Uint8Array(await response.arrayBuffer());
        } catch (error) {
            if (carrier == null) {
                throw error;
            }
        }
    }
    if (bytes == null) {
        let request = {
            url: url, method: "GET", headers: Object.assign(referer ? { Referer: referer } : {},
                WEBTOONS.test(hostOf(url)) ? { "User-Agent": DESKTOP_AGENT } : {}, extra || {}),
            responseType: "arraybuffer", timeout: 60000
        };
        let result = await carrier(request);
        if (result && result.pending && window.__noveldb_async) {
            result = await window.__noveldb_async.wait(result.pending);
        }
        if (result == null || result.error) {
            throw new Error("could not load " + url + (result && result.error ? " (" + result.error + ")" : ""));
        }
        status = Number(result.status) || 0;
        finalUrl = result.finalUrl || url;
        headers = result.responseHeaders || "";
        bytes = (result.responseBase64 != null && result.responseBase64 !== "")
            ? base64ToBytes(result.responseBase64)
            : new TextEncoder().encode(result.responseText || "");
    }
    if (status === 429 && isBkr(url)) {
        bkrLimited.add(url);
        await bkrCooldown(headers.match(/^retry-after:\s*(\d+)/im)?.[1]);
        // Let the episode reader own both rendered attempts and their delay.
        if (carrier && /\/\d+-ep-[\w-]+\/?$/.test(new URL(url).pathname))
            return {html: "", url};
    }
    let html = decode(bytes, headers);
    if ((REFUSED.includes(status) || (status < 400 && CHALLENGE.test(html.slice(0, 3000)))) && carrier != null) {
        // A bot check or a refusal: the page as a browser shows it, from a hidden page of the app.
        let shown = await renderedPage(url);
        if (shown) return shown;
    }
    if (status >= 400) {
        throw new Error("could not load " + url + " (" + status + ")");
    }
    return { html: html, url: finalUrl, bytes: bytes };
}

const REFUSED = [401, 403, 418, 429, 503];
const CHALLENGE = /just a moment|attention required|security check|verify you are human/i;

function parse(html) {
    return new DOMParser().parseFromString(html, "text/html");
}

/** A page read from the network: {doc, url}. */
async function page(url, referer) {
    let found = await load(url, referer);
    return { doc: parse(found.html), url: found.url };
}

/** `fn` over `items`, `limit` at a time; results in item order, a failure gives null. */
async function pool(items, limit, fn) {
    let results = new Array(items.length).fill(null);
    let next = 0;
    async function worker() {
        while (next < items.length) {
            let index = next++;
            try {
                results[index] = await fn(items[index], index);
            } catch (e) {
                results[index] = null;
            }
        }
    }
    await Promise.all(Array.from({ length: Math.min(limit, items.length) }, worker));
    return results;
}

function hostOf(url) {
    try {
        return new URL(url).hostname.toLowerCase();
    } catch (e) {
        return "";
    }
}

/** `m.example.co.uk` gives `example.co.uk`: links on any of the site's hosts count as its own. */
function siteOf(host) {
    let labels = String(host || "").toLowerCase().split(".").filter(label => label);
    if (labels.length <= 2) {
        return labels.join(".");
    }
    let keep = labels[labels.length - 1].length === 2 && SECOND_LEVEL.has(labels[labels.length - 2]) ? 3 : 2;
    return labels.slice(-keep).join(".");
}

/** An absolute http(s) address without its fragment, or "". */
function cleanUrl(href, base) {
    href = String(href || "").trim();
    if (!href || /^(javascript:|mailto:|tel:|#|data:)/i.test(href)) {
        return "";
    }
    let parts;
    try {
        parts = new URL(href, base);
    } catch (e) {
        return "";
    }
    if ((parts.protocol !== "http:" && parts.protocol !== "https:") || !parts.host) {
        return "";
    }
    parts.hash = "";
    return parts.href;
}

function pathOf(url) {
    try {
        return new URL(url).pathname;
    } catch (e) {
        return "";
    }
}

function trimSlash(url) {
    return String(url || "").replace(/\/+$/, "");
}

/** The node's text with its parts spaced apart, as one line. */
function textOf(node) {
    if (!node) {
        return "";
    }
    if (node.nodeType === 3) {
        return node.nodeValue.replace(/\s+/g, " ").trim();
    }
    let parts = [];
    let walker = (node.ownerDocument || node).createTreeWalker(node, NodeFilter.SHOW_TEXT);
    while (walker.nextNode()) {
        let parent = walker.currentNode.parentNode;
        if (parent && /^(SCRIPT|STYLE|NOSCRIPT)$/.test(parent.nodeName)) {
            continue;
        }
        let text = walker.currentNode.nodeValue.trim();
        if (text) {
            parts.push(text);
        }
    }
    return parts.join(" ").replace(/\s+/g, " ").trim();
}

/** A block's text length, quickly (for scoring). */
function flatLength(node) {
    return (node.textContent || "").replace(/\s+/g, " ").trim().length;
}

function hintOf(node) {
    if (!node || !node.getAttribute) {
        return "";
    }
    return (node.getAttribute("class") || "") + " " + (node.getAttribute("id") || "");
}

/** Text nodes whose text matches `pattern`, at most `limit`. */
function textNodes(doc, pattern, limit) {
    let out = [];
    let root = doc.body || doc.documentElement;
    if (!root) {
        return out;
    }
    let walker = doc.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    while (walker.nextNode() && out.length < (limit || 8)) {
        if (pattern.test(walker.currentNode.nodeValue)) {
            out.push(walker.currentNode);
        }
    }
    return out;
}

function nextElement(node) {
    return node ? node.nextElementSibling : null;
}

// -- metadata ---------------------------------------------------------------------------------------

function jsonLd(doc) {
    let out = [];
    for (let script of doc.querySelectorAll("script[type*='ld+json' i]")) {
        let data;
        try {
            data = JSON.parse(script.textContent || "");
        } catch (e) {
            continue;
        }
        let stack = Array.isArray(data) ? data.slice() : [data];
        while (stack.length) {
            let item = stack.shift();
            if (item && typeof item === "object" && !Array.isArray(item)) {
                out.push(item);
                for (let key of ["@graph", "mainEntity", "itemListElement"]) {
                    let value = item[key];
                    if (Array.isArray(value)) {
                        stack.push(...value);
                    } else if (value && typeof value === "object") {
                        stack.push(value);
                    }
                }
            }
        }
    }
    return out;
}

function ldText(value) {
    if (Array.isArray(value)) {
        return value.map(ldText).filter(v => v).join(", ");
    }
    if (value && typeof value === "object") {
        return String(value.name || value.url || value["@id"] || "");
    }
    return value == null ? "" : String(value);
}

// The last tag of a name wins: a page whose script adds its own (Inertia, React Helmet) keeps the
// site's default first ("Bookkor - Web novels", then the book's title).
function meta(doc, ...names) {
    let tags = Array.from(doc.querySelectorAll("meta[property], meta[name]"));
    for (let name of names) {
        let found = tags.filter(tag => (tag.getAttribute("property") === name || tag.getAttribute("name") === name)
            && (tag.getAttribute("content") || "").trim());
        if (found.length) {
            return found[found.length - 1].getAttribute("content").trim();
        }
    }
    return "";
}

/** `global.example.co.uk` gives `example`: the name people use for the site. */
function siteLabel(url) {
    let labels = hostOf(url).replace(/^www\./, "").split(".").filter(part => part);
    if (labels.length < 2) {
        return "";
    }
    let site = siteOf(labels.join(".")).split(".");
    return site[0] || "";
}

function cleanPageTitle(title, url) {
    let text = String(title || "").replace(/\s+/g, " ").trim();
    if (!text) {
        return "";
    }
    let label = siteLabel(url).toLowerCase();
    let parts = text.split(/\s+[-–—|·•]\s+|\s*\|\s*/).map(part => part.trim()).filter(part => part);
    let kept = parts.filter(part => !((label.length >= 3 && part.toLowerCase().includes(label))
        || ["home", "official site"].includes(part.toLowerCase())));
    return (kept.length ? kept.join(" - ") : text).slice(0, 200);
}

function stripSiteName(title, siteName, url) {
    title = title ? cleanPageTitle(title, url) : "";
    if (siteName && title.toLowerCase().endsWith(siteName.toLowerCase()) && title.length > siteName.length + 3) {
        title = title.slice(0, -siteName.length).replace(/[ \-|–—·:]+$/, "");
    }
    title = title.replace(/^(read\s+)/i, "");
    title = title.replace(/\s+(novel|light novel|manga|manhwa|webtoon)?\s*(online)?\s*(for\s+)?free.*$/i, "");
    title = title.replace(/[\s\-|:]+(all |the )?latest chapters?$/i, "");  // "X Latest Chapter" (mangabats)
    return title.trim();
}

const DATE = /(\d{4})[-./年]\s*(\d{1,2})[-./月]\s*(\d{1,2})/;
const COUNT = /(\d[\d,.\s]*\d|\d)\s*([kmb万萬억천千])?/i;
const LABELS = {
    published: "(published|release[sd]?|first published|created|start(ed)?|连载时间|發布|发布|出版|연재\\s*시작|公開日|配信開始)",
    updated: "(updated?|last updated?|last update|latest update|更新(时间|時間|日)?|최근\\s*업데이트|업데이트|最終更新)",
    rating: "(rating|rated|score|评分|評分|평점|評価)",
    likes: "(likes?|favou?rites?|bookmarks?|followers?|收藏|推荐|좋아요|선호작|お気に入り|ブックマーク)",
    views: "(views?|reads?|点击|點擊|阅读|조회수?|閲覧数|PV)",
    chapters: "(chapters?|episodes?|章节数|章節|회차|話数)"
};

function isoDate(value) {
    value = String(value || "").replace(/\s+/g, " ").trim();
    let match = DATE.exec(value);
    if (match) {
        let year = +match[1], month = +match[2], day = +match[3];
        if (year >= 1990 && year <= 2100 && month >= 1 && month <= 12 && day >= 1 && day <= 31) {
            return year + "-" + String(month).padStart(2, "0") + "-" + String(day).padStart(2, "0");
        }
    }
    return /\d/.test(value) || /\bago\b/i.test(value) ? value.slice(0, 40) : "";
}

function count(value) {
    let match = COUNT.exec(String(value || ""));
    if (!match || !match[1].replace(/[0.,\s]/g, "")) {
        return "";
    }
    return match[1].replace(/ /g, "") + (match[2] || "").toUpperCase();
}

function labelled(doc, label) {
    let pattern = new RegExp("^\\s*" + label + "\\s*[:：]?", "i");
    for (let found of textNodes(doc, pattern, 8)) {
        let node = found.parentNode;
        if (!node || /^(SCRIPT|STYLE|A|OPTION|TITLE)$/.test(node.nodeName)) {
            continue;
        }
        let rest = found.nodeValue.replace(pattern, "").replace(/^[ :：|·]+|[ :：|·]+$/g, "");
        if (!/\d/.test(rest)) {
            let whole = textOf(node);
            rest = whole.length < 80 ? whole.replace(pattern, "").replace(/^[ :：|·]+|[ :：|·]+$/g, "") : "";
        }
        if (!/\d/.test(rest)) {
            let sibling = nextElement(node);
            rest = sibling ? textOf(sibling).slice(0, 60) : "";
        }
        if (/\d/.test(rest)) {
            return rest.slice(0, 60);
        }
    }
    return "";
}

function interaction(book, ...kinds) {
    let stats = book.interactionStatistic;
    for (let stat of Array.isArray(stats) ? stats : [stats]) {
        if (stat && typeof stat === "object" && kinds.some(kind => ldText(stat.interactionType).includes(kind))) {
            return String(stat.userInteractionCount || "");
        }
    }
    return "";
}

function figures(doc, book) {
    let rating = book.aggregateRating && typeof book.aggregateRating === "object" ? book.aggregateRating : {};
    let value = String(rating.ratingValue || "") || meta(doc, "og:rating", "rating");
    if (!value) {
        let node = doc.querySelector("[itemprop=ratingValue]");
        value = node ? (node.getAttribute("content") || textOf(node)) : "";
    }
    if (!value) {
        value = labelled(doc, LABELS.rating);
    }
    value = ((/\d+(?:[.,]\d+)?/.exec(value) || [""])[0]).replace(",", ".");
    if (value && !parseFloat(value)) {
        value = "";
    }
    let best = String(rating.bestRating || "");
    if (value && best && best !== "5" && best !== "5.0") {
        value = value + "/" + best;
    }
    let published = ldText(book.datePublished || book.dateCreated)
        || meta(doc, "article:published_time", "book:release_date", "og:novel:release_time", "datePublished")
        || labelled(doc, LABELS.published);
    let updated = ldText(book.dateModified)
        || meta(doc, "article:modified_time", "og:updated_time", "og:novel:update_time", "dateModified")
        || labelled(doc, LABELS.updated);
    return {
        published: isoDate(published),
        updated: isoDate(updated),
        rating: value,
        ratings: count(String(rating.ratingCount || rating.reviewCount || "")),
        likes: count(interaction(book, "Like", "Bookmark", "Follow") || labelled(doc, LABELS.likes)),
        views: count(interaction(book, "View", "Read") || labelled(doc, LABELS.views)),
        chapters: count(String(book.numberOfEpisodes || book.numberOfPages || "") || labelled(doc, LABELS.chapters))
    };
}

const BOOK_KINDS = ["Book", "CreativeWork", "CreativeWorkSeries", "BookSeries", "ComicSeries", "Article",
    "Product", "Novel", "WebPage"];

// Where a book page keeps its synopsis, the most specific first: Madara's ".summary__content" before its
// ".summary_content" stats box, which "[class*=summary]" matches too.
// A synopsis shown short with "more", its full text kept in the page: read before anything else.
const FULL_SYNOPSIS = ".fullcontent, [class*=fullcontent], [id*=fullcontent], [class*=full-summary], [class*=full-desc]";
const SYNOPSIS = "[class*=detail-info-right-content], " +
    ".summary__content, .description-summary, .manga-excerpt, [itemprop=description], .synopsis, " +
    "[class*=synopsis], #synopsis, [class*=description], [id*=description], [class*=desc], " +
    "[class*=summary], [class*=intro], #intro, .prose";  // .prose: Tailwind's text box (dragonholic)
// A book page's own list of tags or genres (not the site's menu of them).
const TAG_LISTS = "[class*=tag-list], [class*=tags-list], [class*=genre-list], [class*=genres], .tags, .genre, [class*=manga-tags], "
    + ".categories, [class*=book-tags], [class*=info--tags], [class*=project-tags], [class*=series-tags], "
    + ".book-label, [class*=comic-chips], [class*=tagList], [class*=tag-box], [class*=tags-box]";
const COVER_IMAGES = "[class*=cover] img, [class*=thumb] img, [class*=poster] img, img[class*=cover], [class*=book] img";
const NOT_COVER = /(gravatar|googleusercontent\.com\/a\/|\/unit\/|\.svg($|\?)|(^|\/)[^\/?]*(logo|icon|flag|avatar|sprite|placeholder|default)[^\/]*$)/i;
const SYNOPSIS_HEADING = /^\s*(synopsis|summary|description|story|about( this (novel|book|series))?|sinopsis|sinopse|résumé|resumen)\s*[:：]?\s*$/i;
// A site's notice where the synopsis goes, not a synopsis.
const ANNOUNCEMENT = /(📢|📌|🔔|new feature|announcement|join (us on|our) discord|we('ve| have) moved|our new (domain|address)|bookmark (our|this) (site|domain)|reading history for guests)/i;
// A synopsis box that says there is none, and the buttons that unfold one.
const NO_SYNOPSIS = /^(n\/?a|none|null|nil|unknown|tbd|updating|coming soon|-+|(description|summary) (updating|not found)\W*|no (description|synopsis|summary)( yet| available)?\.?)$/i;
const MORE_LESS = /\[?(more|less|show more|show less|read more)\]?/gi;
// Menu links that point at the tag pages but are no tag ("All Tags", "Browse", "More genres").
const NOT_TAG = /^(all|browse|more|see all|view all|show all)\b|^(tags?|genres?|categor(y|ies))\s*[:：]?$|^(\+\s*\d+|(ещё|еще|more|и ещё)\s*\d+|\d+\s*more)$/i;
const MENU = /(^|[-_ ])(menu|nav|navbar|dropdown|header|footer|sidebar)([-_ ]|$)/i;

/** `node` sits in the site's own header, menu or footer (one of `tags`, or a menu-like class). The book's
 *  own header inside its <article> or <main> is not (novelphoenix's genres are in one). */
function siteChrome(node, tags) {
    let inBook = !!node.closest("article, main");
    for (let at = node.parentElement, depth = 0; at; at = at.parentElement, depth++) {
        if (["ARTICLE", "MAIN", "BODY", "HTML"].includes(at.tagName)) {
            return false;  // (the body's classes name the theme's parts: WordPress's "header-style-1")
        }
        // Class names only near the node: a far wrapper's "header"/"menu" classes say nothing of it.
        let names = depth < 6 ? (at.getAttribute("class") || "") : "";
        if (inBook && (at.tagName === "HEADER" || /header/i.test(names)) && !/menu|nav/i.test(names)) {
            continue;
        }
        if (tags.includes(at.tagName) || MENU.test(names)) {
            return true;
        }
    }
    return false;
}

function inMenu(node) {
    for (let at = node.parentElement; at; at = at.parentElement) {
        if (MENU.test(at.getAttribute("class") || "")) {
            return true;
        }
    }
    return false;
}

// The label a synopsis starts after, when an info box comes first ("Title: X Author: Y ... Description: ...",
// "作者：… 关于X：…", "… เรื่องย่อ …").
const SYNOPSIS_LABEL = /(description|synopsis|summary|sinopsis|sinopse|résumé|resumen|описание|简介|内容简介|あらすじ|줄거리|작품\s*소개|เรื่องย่อ|tóm tắt|giới thiệu|关于[^：:\n]{1,40}|關於[^：:\n]{1,40})\s*[:：]?\s+/i;
const INFO_LABELS = /(title|author|artist|status|genres?|type|chapters?|year|作者|类型|類型|字数|字數|状态|狀態|人气|更新|分类|分類|大小|时间|時間)\s*[:：]/gi;
// Page text that is no synopsis at all.
const NOT_SYNOPSIS = /(\bit has [\d.,]+\s*[kmb]?\s*(monthly\s+)?views?\b|summary not found|description updating|^\s*(updating|coming soon|no summary)\b|^\s*welcome to\b|\bwelcome to [\w.]+, your\b|log ?in to (keep|access|your)|sign in to (access|your)|masuk ke akun|^\s*(read|baca|leia|lee|lire|читать)\s[\s\S]{0,200}\b(online|free|gratis|grátis|bahasa)\b|read your favou?rite|当サイト|本站|이 사이트|\b(our|this) site\b|liste des chapitres|\b(manga|manhwa|webtoon|novel|roman)\s+(oku|okuyun)\b|güncel oku|türkçe (oku|manga|manhwa)|\(\s*raw\b[^)]{0,20}\bfree\s*\)|最新章节[\s\S]{0,40}(快速阅览|全文阅读|无弹窗))/i;
const CHAPTER_REF = /(\bchapter\s*\d+|\bch\.?\s*\d+|\d+\.?\s*bölüm|bölüm\s*\d+|ตอน(ที่)?\s*\d+|chương\s*\d+|capítulo\s*\d+|cap\.?\s*\d+|\d+\s*화|第\s*\d+\s*[话話章])/gi;

// A label the synopsis starts after, cut wherever it stands: a CJK or Thai one, or any with a colon.
const STRONG_LABEL = /(内容简介|漫画简介|小说简介|作品简介|简介|關於[^：:\n]{1,40}|关于[^：:\n]{1,40}|あらすじ|줄거리|작품\s*소개|เรื่องย่อ)\s*[:：]?\s*|\b(synopsis|summary|description|sinopsis|sinopse|résumé|resumen|описание|novel summary|story summary)\s*[:：]\s*/i;
// A "label: value" of an info run (one word, or a date and time), and Korean "총 55화".
const INFO_VALUE = /((title|author|artist|status|genres?|type|year|作者|类型|類型|字数|字數|状态|狀態|人气|人氣|更新|分类|分類|大小|时间|時間|작가|장르)\s*[:：]\s*[^\s]+(\s\d{1,2}:\d{2}(:\d{2})?)?|(총편수\s*)?총\s*\d+\s*화)\s*/gi;
// An introduction before the synopsis: "A brief description of the manhwa X:", "Novel Summary", "Synopsis".
const INTRO = /^\s*(an? (brief|short|quick) (description|summary|synopsis|introduction) of (the )?(manga|manhwa|manhua|novel|light novel|web ?novel|webtoon|comic|book|story|series)?[^:：.!?]{0,160}[:：]|(novel |story )?(synopsis|summary)\b\s*[:：]?)\s*/i;
// A sentence's end: what comes before a label is prose, so the label is inside the synopsis.
const SENTENCE_END = /[.!?。！？]\s|[.!?。！？]$/g;
/** Prose comes before a label (so the label is inside the synopsis): two sentences, or one in a long
 *  stretch; a title ending in "？" is not. */
function proseBefore(text) {
    let ends = (text.match(SENTENCE_END) || []).length;
    return ends >= 2 || (ends === 1 && text.length > 80);
}
const INVISIBLE = /[\u200b-\u200d\u2060-\u2064\ufeff]/g;
// A template sentence before the synopsis ("You're Reading "X" Novel at Site", "Read X for Free (English).").
const TEMPLATE_SENTENCE = /^\s*((you['’]?re reading|(read|baca|leia|lee)\b)[^.!?。]{0,200}?\b(novel|manga|manhwa|online|free|gratis)\b.{0,120}?[.!?。](?=\s|$))\s*/i;
// The page's keyword list after the synopsis ("…시작된다!!!웹툰,만화,코믹,무료,Free,W").
const KEYWORD_TAIL = /(웹툰|만화|코믹|webtoons?|manga|manhwa|comics?|小说|小說|漫画|漫畫)(\s*[,，、]\s*[^,，、\s]{1,20}){3,}\s*$/i;

/** The synopsis in `text`: after its label when an info box comes first; "" for text that is no synopsis
 *  (a placeholder, a rank line, a template, a login prompt, a list of figures or chapters). */
function cleanSynopsis(text) {
    text = String(text || "").replace(INVISIBLE, "").trim();  // zero-width marks inside words
    if (!text) {
        return "";
    }
    for (let i = 0; i < 2; i++) {
        text = text.replace(TEMPLATE_SENTENCE, "").trim();  // "You're Reading "X" Novel ...", "Read X for Free."
    }
    let head = text.slice(0, 400);
    let strong = STRONG_LABEL.exec(head);
    let found = SYNOPSIS_LABEL.exec(head);
    if (strong && !proseBefore(head.slice(0, strong.index))) {
        // "关于X：", "漫画简介：", "Synopsis:", "เรื่องย่อ" after a title or an info box (not inside the synopsis);
        // a label with nothing after it means there is no synopsis.
        text = text.slice(strong.index + strong[0].length).trim();
        if (!text) {
            return "";
        }
    } else if (found && found.index > 0 && ((head.slice(0, found.index).match(INFO_LABELS) || []).length >= 2
            || (head.slice(0, found.index).match(/\d/g) || []).length >= 4)) {
        text = text.slice(found.index + found[0].length).trim();
    } else {
        // An info run first ("类型：都市 字数：1787364字 ... 更新：2026/11/4 16:58:01", "총편수 총 55화"): what follows it.
        let values = Array.from(head.slice(0, 300).matchAll(INFO_VALUE));
        let last = values[values.length - 1];
        if (values.length >= 2 && !proseBefore(head.slice(0, values[0].index))) {
            text = text.slice(last.index + last[0].length).trim();
            if (!text) {
                return "";  // only the info run ("作者：… 大小：1.11 MB 时间：2021-10-20")
            }
        }
    }
    text = text.replace(INTRO, "").trim().replace(KEYWORD_TAIL, "").trim();
    if (!text || NOT_SYNOPSIS.test(text.slice(0, 300))) {
        return "";
    }
    let words = text.slice(0, 600).match(/[\p{L}]{2,}/gu) || [];
    let numbers = text.slice(0, 600).match(/\d[\d.,:]*/g) || [];
    if (numbers.length >= 4 && numbers.length * 2 >= words.length) {
        return "";  // mostly figures: ratings, counts, dates ("One Piece 4.7 1197 29 ...")
    }
    let parts = text.slice(0, 400).split(/[,，、|/]/).map(part => part.trim()).filter(Boolean);
    if (parts.length >= 3 && parts.every(part => part.split(/\s+/).length <= 3 && part.length <= 30) && text.length < 400) {
        return "";  // a list of genres or keywords ("Reincarnation , Action , Long Strip , Delinquents")
    }
    if ((text.slice(0, 400).match(CHAPTER_REF) || []).length >= 2 && text.length < 400) {
        return "";  // a list of chapters ("Naruto 700 Naruto 699", "39. Bölüm 38. Bölüm")
    }
    return text;
}

const COUNTED = /[(\[]\s*[\d,.]+\s*[)\]]\s*$/;
const LINK_WORDS = /^(here|more|click|link|read|download|next|prev(ious)?|home|top|see|view|show)$/i;

/** Tags as a reader wants them: no "#", no counts, no links' words ("here"), no SEO tags naming the book
 *  ("<title> latest", "<title> mtl"), each once. */
function cleanTags(tags, title) {
    let out = [];
    let seen = new Set();
    let name = String(title || "").replace(/\s+/g, " ").trim().toLowerCase();
    for (let tag of tags) {
        tag = String(tag || "").replace(/^[#,，、;:·•|\s]+|[,，、;:·•|\s]+$/g, "").trim();
        if (!tag || COUNTED.test(tag) || LINK_WORDS.test(tag) || NOT_TAG.test(tag) || UI_WORDS.test(tag)) {
            continue;
        }
        if (name.length > 3 && tag.toLowerCase().includes(name) && tag.length > name.length) {
            continue;
        }
        if (!seen.has(tag.toLowerCase())) {
            seen.add(tag.toLowerCase());
            out.push(tag);
        }
    }
    return out;
}

/** Text that reads as words (a synopsis), not a box of figures ("5 43 42", a rating and its votes). */
function prose(text) {
    return (String(text || "").match(/[\p{L}]{2,}/gu) || []).length >= 4;
}

/** A meta description written from a template for every book ("<title> chapters for free, don't miss out the
 *  latest updates"), not a synopsis. */
const TEMPLATE = /(chapters? (for )?free|read (it |the )?(online|for free|now|full)|don'?t miss|latest (chapters?|updates?|releases?)|free online|online for free|in high quality)/i;
function template(description) {
    return String(description || "").length < 260 && TEMPLATE.test(description || "");
}

/** A description that never names the book: the site's blurb, the same on every page. */
// What a site's own blurb talks about (its site, reading, the catalogue), unlike a book's synopsis.
const BLURB_WORDS = /\b(read(ing)?|online|free|website|site|platform|updated?|daily|latest|library|collection|thousands|hundreds|manga|manhwa|manhua|webtoons?|comics?|novels|upload|translat(ed|ion|ions)|community|discord|favou?rite)\b|サイト|漫画|小说|网站|웹툰|사이트/gi;

/** The site's blurb, the same on every page: it never names the book, and it talks of the site or of
 *  reading ("Read your favorite manga online!", "Upload your manga / novel on Niadd"). A synopsis that only
 *  happens not to name the book is kept (kaynscans'). */
function siteWide(description, title, site) {
    let words = (String(title || "").toLowerCase().match(/[\p{L}\p{N}]{4,}/gu) || [])
        .filter(w => !["manga", "novel", "read", "online"].includes(w));
    if (!description || !words.length || description.length >= 600) {
        return false;
    }
    let text = description.toLowerCase();
    if (words.some(w => text.includes(w))) {
        return false;
    }
    let names = (String(site || "").toLowerCase().match(/[\p{L}\p{N}]{3,}/gu) || [])
        .filter(n => !["com", "net", "org", "www"].includes(n));
    return names.some(n => text.includes(n)) || (description.match(BLURB_WORDS) || []).length >= 2;
}

const STATS_WORDS = /(\brating\b|\baverage\b|\bout of\b|alternative|author\(s\)|artist\(s\)|genre\(s\)|\brelease\b|\bstatus\b|\bcomments?\b|bookmarked|read first|read last|التقييم|التصنيف|الحالة|평점|评分|評価)/gi;

/** A block of a book page's figures (rating, alternative names, genres, status, bookmarks), not a synopsis. */
function statsBox(text) {
    let head = text.slice(0, 600);
    let found = new Set((head.match(STATS_WORDS) || []).map(word => word.toLowerCase()));
    return found.size >= 3 || /\d(?:\.\d)?\s*\/\s*(5|10)\b.{0,20}\bout of\b/i.test(head);
}

/** A tag as words: a link to a genre page becomes the genre it names ("...?genre=summoned_hero" gives "Summoned Hero"). */
function tagText(tag) {
    tag = String(tag || "").trim();
    if (/^https?:\/\//.test(tag)) {
        let parts;
        try { parts = new URL(tag); } catch (e) { return ""; }
        let named = /(?:^|&)(?:genre|tag|tags|category)=([^&]+)/.exec(parts.search.replace(/^\?/, ""));
        tag = named ? decodeURIComponent(named[1]) : (parts.pathname.replace(/\/+$/, "").split("/").pop() || "");
        tag = tag.replace(/[_\-+]+/g, " ").trim().replace(/\b\w/g, c => c.toUpperCase());
    }
    return tag.length > 1 && tag.length <= 40 ? tag : "";
}

/** A synopsis that came as HTML (in a page's structured data) as plain text, its paragraphs kept. */
function htmlText(text) {
    if (!/<(p|br|div|span|em|strong|i|b)\b[^>]*>/i.test(text)) return text;
    let root = parse("<div>" + text + "</div>").body.firstElementChild;
    return root ? plain(root) : text;
}

/** `node` is (in) a comment section ("comment-summary": its replies, Login to reply...). */
function inComments(node) {
    for (let at = node, n = 0; at && at.getAttribute && n < 7; at = at.parentElement, n++) {
        if (/comment|disqus|reply|review/i.test((at.getAttribute("class") || "") + " " + (at.getAttribute("id") || ""))) {
            return true;
        }
    }
    return false;
}

// A label the book's genres follow: "Genre:", "Géneros", "ジャンル", "장르", "类型：".
const GENRE_LABEL = /^\s*(genres?|g[eéê]neros?|tags?|categor(y|ies)|categorias|kategori(ler)?|türler?|жанры?|теги|ジャンル|タグ|类型|類型|分类|分類|标签|標籤|题材|題材|장르|태그|thể loại)\s*[:：]?\s*$/i;

/** The genres next to their label: links in the label's row, or the text after it ("Action, Comedy"). */
function labelledTags(doc) {
    let out = [];
    for (let label of textNodes(doc, GENRE_LABEL, 6)) {
        let node = label.parentElement;
        if (!node || siteChrome(node, ["HEADER", "NAV", "FOOTER"])) {
            continue;
        }
        // The links after the label, up to the next label ("类型：仙侠 … 作者：X" stops before the author).
        let links = [];
        let walker = doc.createTreeWalker(doc.body || doc.documentElement, 5);  // elements and text
        walker.currentNode = node;
        for (let element = walker.nextNode(), n = 0; element && n < 200; element = walker.nextNode(), n++) {
            if (element.nodeType === 3) {
                if (links.length && /^\s*\S{1,14}\s*[:：]\s*$/.test(element.nodeValue)) {
                    break;
                }
                continue;
            }
            if (links.length && /^(TR|LI|DT|H1|H2|H3|SECTION|ARTICLE)$/.test(element.tagName)) {
                break;
            }
            if (element.tagName === "A") {
                links.push(textOf(element));
            }
            if (links.length >= 30) {
                break;
            }
        }
        if (links.length > 20) {
            links = [];  // a menu of every genre, not the book's
        }
        let sibling = node.nextElementSibling;
        if (!links.length && sibling) {
            links = Array.from(sibling.querySelectorAll("a")).map(a => textOf(a));
            if (!links.length) {
                links = textOf(sibling).split(/[,，、/|·•]/);
            }
        }
        if (!links.length && node.nextSibling && node.nextSibling.nodeType === 3) {
            links = node.nextSibling.nodeValue.split(/[,，、/|·•]/);
        }
        out.push(...links.map(word => word.trim()).filter(word => word.length > 1 && word.length <= 40));
        if (out.length) {
            break;
        }
    }
    return out;
}

const NOT_CHIP_LINK = /(chapter|\/read|episode|viewer|login|signin|bookmark|\/user|\/author|#)/i;
const UI_WORDS = /(start reading|continue|latest|bookmark|follow|subscribe|share|report|download|menu_book|schedule|visibility|favorite|북마크|이어보기|읽기|첫화|구독|続きを読む|読む|收藏|阅读|閱讀)/i;

/** A row of chip buttons (rounded links or spans side by side, Tailwind's flex-wrap): its words. */
function chipTags(doc) {
    for (let row of doc.querySelectorAll("[class*=flex-wrap]")) {
        if (siteChrome(row, ["HEADER", "NAV", "FOOTER"])) {
            continue;
        }
        let chips = Array.from(row.children).filter(child => /^(A|SPAN|BUTTON)$/.test(child.tagName)
            && /rounded/.test(child.getAttribute("class") || "") && !NOT_CHIP_LINK.test(child.getAttribute("href") || ""));
        let words = chips.map(chip => textOf(chip)).filter(word => !UI_WORDS.test(word));
        if (words.length < chips.length) {
            continue;  // a row of the page's buttons ("Start Reading", "북마크"), not tags
        }
        if (chips.length >= 2 && chips.length <= 30 && words.every(word => word.length > 1 && word.length <= 30 && !/\d{2,}/.test(word))) {
            return words;
        }
    }
    return [];
}

/** The block right after a "Synopsis" (or "Summary", "Description") heading. */
function headedSynopsis(doc) {
    let out = [];
    for (let heading of Array.from(doc.querySelectorAll("h2, h3, h4, h5, h6, strong, b")).slice(0, 400)) {
        if (SYNOPSIS_HEADING.test(textOf(heading)) && !heading.closest("nav, footer") && heading.nextElementSibling) {
            out.push(heading.nextElementSibling);
        }
    }
    return out;
}

function mangakProps(doc) {
    try {
        return JSON.parse(doc.querySelector("script#__NEXT_DATA__")?.textContent || "{}").props?.pageProps || {};
    } catch (error) {
        return {};
    }
}

function mangakTags(row) {
    let tags = row.isAdult === true ? ["18+"] : [];
    for (let items of [row.genres, row.tags]) {
        if (!Array.isArray(items)) continue;
        for (let item of items) {
            if (typeof item?.name === "string" && item.name.trim()) tags.push(item.name.trim().replace(/^#+/, ""));
        }
    }
    return Array.from(new Set(tags));
}

/** {title, author, cover, description, tags, status, figures...} of any book page. */
function metadata(doc, url) {
    let book = {};
    let bestScore = -1;
    let books = [];
    for (let item of jsonLd(doc)) {
        let kinds = Array.isArray(item["@type"]) ? item["@type"] : [item["@type"]];
        if (kinds.some(kind => BOOK_KINDS.includes(String(kind)))) {
            books.push(item);
            let score = ["author", "image", "genre", "description", "numberOfPages"].filter(key => item[key]).length;
            if (score >= bestScore) {
                book = item;
                bestScore = score;
            }
        }
    }
    // What the chosen block lacks, from the page's other blocks of the same book (wuxiaworld's synopsis is in
    // its "Product" block, its author in the "Book" one).
    book = Object.assign({}, book);
    for (let item of books) {
        if (ldText(item.name) === ldText(book.name)) {
            for (let key of ["description", "genre", "keywords", "author", "image"]) {
                if (!book[key] && item[key]) {
                    book[key] = item[key];
                }
            }
        }
    }
    let siteName = meta(doc, "og:site_name", "application-name");
    let title = ldText(book.name || book.headline) || meta(doc, "og:title", "twitter:title");
    if (qdnGlobalCatalog(url)) {
        title = textOf(doc.querySelector("h1")) || title;
    }
    if (!title) {
        let h1 = doc.querySelector("h1");
        title = h1 ? textOf(h1) : textOf(doc.querySelector("title"));
    }
    // The book's author: its structured data, the page's itemprop=author, then the meta tags, unless they
    // name the site itself (novelphoenix's <meta name="author"> is "Novel Phoenix").
    let author = ldText(book.author || book.creator);
    if (!author) {
        let node = doc.querySelector("[itemprop=author]");
        author = node ? (node.getAttribute("content") || textOf(node)) : "";
    }
    if (!author) {
        author = meta(doc, "book:author", "author", "og:novel:author");
        if (author && siteName && author.trim().toLowerCase() === siteName.trim().toLowerCase()) {
            author = "";
        }
    }
    if (!author) {
        let label = textNodes(doc, /^\s*(author|writer|作者|저자|작가|著者|autor|auteur|автор)(\(s\)|s)?\s*[:：]?\s*$/i, 1)[0];
        let node = label ? label.parentNode : null;
        if (node) {
            let inside = textOf(node).replace(label.nodeValue.trim(), "").replace(/^[ :：]+|[ :：]+$/g, "");
            // The name may be bare text after the label ("<p>Author(s):</p> Shirakawa Miabi").
            let following = node.nextSibling;
            let bare = following && following.nodeType === 3 ? following.nodeValue.trim() : "";
            let sibling = nextElement(node);
            author = inside || bare || (sibling ? textOf(sibling) : "");
        }
        if (!author) {
            let link = Array.from(doc.querySelectorAll("a[href]"))
                .find(a => /\/(author|authors|writer|artist)\//i.test(a.getAttribute("href")));
            author = link ? textOf(link) : "";
        }
    }
    if (!author) {
        let found = textNodes(doc, /(author|作者|저자|著者)\s*[:：]/i, 1)[0];
        if (found) {
            author = found.nodeValue.split(/[:：]/).slice(1).join(":").trim().slice(0, 80);
        }
    }
    let cover = ldText(book.image) || meta(doc, "og:image", "twitter:image", "og:novel:image");
    if (!cover) {
        // The page's marked cover first, then images in a cover-like box; never an icon, a flag or a logo
        // (novelcool's language flags sit in a "book" box before its cover).
        for (let image of [...doc.querySelectorAll("img[itemprop=image]"), ...doc.querySelectorAll(COVER_IMAGES)]) {
            let source = image.getAttribute("data-src") || image.getAttribute("data-original") || image.getAttribute("lazy_url")
                || image.getAttribute("src") || "";
            let width = parseInt(image.getAttribute("width") || "", 10);
            if (source && !NOT_COVER.test(source) && !(width && width <= 60)) {
                cover = source;
                break;
            }
        }
    }
    cover = cover ? cleanUrl(cover, url) : "";
    let description = ldText(book.description) || meta(doc, "og:description", "description", "twitter:description");
    if (qdnGlobalCatalog(url)) {
        description = meta(doc, "description") || description;
    }
    if (siteWide(description, title, siteName || new URL(url).host) || !prose(description) || template(description)) {
        description = "";  // the site's own blurb on every page ("Read your favorite manga online!..."), or figures
    }
    let blocks = [...doc.querySelectorAll(FULL_SYNOPSIS), ...doc.querySelectorAll(SYNOPSIS), ...headedSynopsis(doc)];
    // A synopsis box that says there is none ("N/A"): neither it nor a bigger box holding it (that would
    // be the page around it); other boxes still count (niadd's genres and "N/A" boxes sit beside its text).
    let empty = blocks.filter(block => NO_SYNOPSIS.test(textOf(block).replace(MORE_LESS, "").trim()));
    blocks = blocks.filter(block => !empty.some(none => block === none || block.contains(none)));
    if (ANNOUNCEMENT.test(description.slice(0, 200))) {
        description = "";
    }
    for (let block of blocks) {
        let longer = textOf(block);
        if (ANNOUNCEMENT.test(longer.slice(0, 200)) || inComments(block)) {
            continue;  // the site's notice in the synopsis box ("📢 New Feature: Save Reading History..."), or comments
        }
        if (longer.length > description.length && !statsBox(longer) && prose(longer)) {
            description = longer;
            break;
        }
    }
    let tags = [];
    let genre = book.genre || book.keywords;
    if (genre) {
        tags.push(...ldText(genre).split(/[,;|]/).map(tagText).filter(t => t));
    }
    // Genre links by their address, and the links of the page's tag or genre list wherever they point
    // (fanfox's /directory/action/); none from the site's own menus.
    let tagLinks = Array.from(doc.querySelectorAll("a[href]"))
        // (A footer's or a menu's genre links list the site's genres, not the book's.)
        .filter(a => /[\/-](genres?|tags?|categor(y|ies)|keywords?)[\/-]|[?&][\w-]*(genres?|tags?|categor(y|ies))[\w-]*=/i.test(a.getAttribute("href"))
            && !siteChrome(a, ["FOOTER"])).slice(0, 40);
    let boxed = Array.from(doc.querySelectorAll(TAG_LISTS)).filter(box => !siteChrome(box, ["HEADER", "NAV", "FOOTER"]));
    if (boxed.some(box => box.querySelector("a[href]"))) {
        tagLinks = [];  // the page's genre box is the book's: other genre links are a site-wide table (mangabats)
    }
    for (let box of boxed) {
        let found = Array.from(box.querySelectorAll("a[href]")).slice(0, 40);
        if (found.length >= 6 && found.filter(link => COUNTED.test(textOf(link))).length * 2 >= found.length) {
            continue;  // a site-wide genre widget, each genre with its count ("Action (215)")
        }
        tagLinks.push(...found);
        if (!found.length) {
            // Genres with no links: each in an element of its own (zongheng's spans, mhscans' chips), or
            // written out in one (webtoons' <h2 class="genre">Fantasy</h2>, "Action, Comedy").
            let leaves = Array.from(box.querySelectorAll("*")).filter(item => !item.firstElementChild).map(item => textOf(item));
            if (/^H[1-6]$/.test(box.tagName) && leaves.length >= 2) {
                continue;  // a heading of several parts (linovelib's volume list: "(共3卷) 倒序 | 正序"), not tags
            }
            let words = leaves.length >= 2 ? leaves : textOf(box).split(/[,/|·•]/);
            tags.push(...words.map(word => word.trim())
                .filter(word => word.length > 1 && word.length <= 40 && !NOT_TAG.test(word)));
        }
    }
    for (let link of tagLinks) {
        let word = textOf(link);
        if (word.length > 1 && word.length <= 40 && !NOT_TAG.test(word)) {
            tags.push(word);
        }
    }
    let status = meta(doc, "og:novel:status");
    if (!status) {
        let found = textNodes(doc, /\b(ongoing|completed|complete|hiatus)\b/i, 1)[0];
        let match = found ? /(ongoing|completed|complete|hiatus)/i.exec(found.nodeValue) : null;
        status = match ? match[1][0].toUpperCase() + match[1].slice(1).toLowerCase() : "";
    }
    let row = hostOf(url).replace(/^www\./, "") === "mangak.io" ? mangakProps(doc).initialManga : null;
    let structuredTags = row ? mangakTags(row) : [];
    return Object.assign(figures(doc, book), {
        title: stripSiteName(String(title || "").replace(/\s+/g, " ").trim(), siteName, url).slice(0, 300),
        author: String(author || "").replace(/\s+/g, " ").trim().slice(0, 200),
        cover: cover,
        description: cleanSynopsis(htmlText(String(description || "")).replace(/[ \t]+/g, " ").trim()).slice(0, 4000),
        tags: (structuredTags.length ? structuredTags : cleanTags(tags.length ? tags : (labelledTags(doc).length ? labelledTags(doc) : chipTags(doc)), stripSiteName(String(title || "").replace(/\s+/g, " ").trim(), siteName, url))).slice(0, 30),
        status: status,
        site: siteName
    });
}

// -- the chapter list -------------------------------------------------------------------------------

/** The address with its numbers as placeholders: chapters of one book share a shape. */
function shape(url) {
    let parts;
    try {
        parts = new URL(url);
    } catch (e) {
        return url;
    }
    let path = parts.pathname.replace(/\/+$/, "").replace(/\d+/g, "{n}");
    let query = parts.search.replace(/^\?/, "").split("&").filter(q => q)
        .map(q => q.split("=")[0].replace(/\d+/g, "{n}") + "=").sort().join("&");
    let segments = path.split("/");
    let last = segments[segments.length - 1];
    if (last && last.includes("{n}")) {
        segments[segments.length - 1] = last.split("{n}")[0] + "{n}*";
    }
    return parts.host.replace(/^www\./, "") + segments.join("/") + (query ? "?" + query : "");
}

const AGE = new RegExp(
    "\\s*(updated\\s*)?(\\d+|an?|one)\\s*(seconds?|secs?|minutes?|mins?|hours?|hrs?|days?|weeks?|months?|years?|" +
    "mo|mos|yrs?|[smhdwy]|" +
    "초|분|시간|일|주|개월|년|秒|分钟?|小时|天|周|个月|年|日|週間|か月|ヶ月)\\s*(ago|전|前)\\s*$", "i");
const DATE_TAIL = /\s*(updated\s*)?\d{4}[-./]\d{1,2}[-./]\d{1,2}(\s+\d{1,2}:\d{2}(:\d{2})?)?\s*$/i;

/** A chapter name without its age or date, a "Read" prefix or a repeated number. */
function cleanName(text) {
    let name = String(text || "").replace(/\s+/g, " ").trim();
    // Its views and comments after its age ("Chapter 1197 5 days ago 9.0K 4", rawkuma): the age goes below.
    name = name.replace(/(\s\d+\s*[^\W\d]+\s+ago)(\s+[\d.,]+[kmb]?)+$/i, "$1");
    for (let i = 0; i < 2; i++) {
        name = name.replace(AGE, "");
        name = name.replace(DATE_TAIL, "").trim();
    }
    name = name.replace(/^(read|start reading|continue reading|read now)\s+/i, "");
    name = name.replace(/^(\d+(?:\.\d+)?)\s+\1\b\s*/, "$1 ");
    name = name.replace(/ /g, " ").replace(/\s{2,}/g, " ");
    name = name.replace(/^(novel chapters|chapters?\s+list|latest chapters?)\s+/i, "");
    return name.replace(/^[ \-|:·]+|[ \-|:·]+$/g, "");
}

const NUMBERED = /(?:(?:^|[^a-z])(?:chapter|chap|ch|episode|ep)(?![a-z])|第|(?:^|[^a-z])no\.?|#)\s*[-_.]?\s*(\d+(?:\.\d+)?)/i;

function chapterNumber(text, url) {
    text = cleanName(text);
    let path = pathOf(url);
    for (let source of [text, path]) {
        let found = NUMBERED.exec(source);
        if (found) {
            return parseFloat(found[1]);
        }
    }
    let numbers = text.match(/\d+(?:\.\d+)?/g) || (path.split("/").pop() || "").match(/\d+/g);
    return numbers ? parseFloat(numbers[0]) : null;
}

/** The list, in reading order, begins well into the book (a "Latest chapters" box). */
function startsMidBook(chapters) {
    let ordered = readingOrder(chapters);
    let first = ordered.length ? chapterNumber(ordered[0].name, "") : null;
    return first !== null && first >= 3;
}

/** The numbered chapters skip a stretch (1-30, then 401-421): a list folded behind "Show all". */
function hasGap(chapters) {
    let numbers = chapters.map(c => chapterNumber(c.name, "")).filter(n => n !== null).sort((a, b) => a - b);
    if (numbers.length < Math.max(4, chapters.length * 0.8)) {
        return false;
    }
    return numbers.some((n, i) => i > 0 && n - numbers[i - 1] > 5);
}

function bare(name) {
    return /^\s*((chapter|chap|ch|episode|ep)\.?\s*)?\d+(\.\d+)?\s*$/i.test(name || "");
}

function urlNumbers(chapters) {
    let found = chapters.map(chapter => {
        let parts;
        try {
            parts = new URL(chapter.url);
        } catch (e) {
            return [];
        }
        return ((parts.pathname.split("/").pop() || "") + "?" + parts.search.replace(/^\?/, "")).match(/\d+/g) || [];
    });
    if (found.length < 2 || new Set(found.map(n => n.length)).size !== 1 || !found[0].length) {
        return null;
    }
    let varying = [];
    for (let i = 0; i < found[0].length; i++) {
        if (new Set(found.map(n => n[i])).size > 1) {
            varying.push(i);
        }
    }
    if (varying.length !== 1) {
        return null;
    }
    let values = found.map(n => parseFloat(n[varying[0]]));
    return new Set(values).size === values.length ? values : null;
}

/** Chapters by their number when every one differs; a newest-first list turned round; else as given. */
function readingOrder(chapters) {
    let numbers = urlNumbers(chapters);
    if (numbers == null) {
        numbers = chapters.map(c => chapterNumber(c.name, c.url));
        let known = numbers.filter(n => n != null);
        if (!(known.length === chapters.length && new Set(known).size === known.length)) {
            if (known.length >= Math.max(2, chapters.length * 0.6) && known[0] > known[known.length - 1]) {
                return chapters.slice().reverse();
            }
            return chapters;
        }
    }
    return chapters.map((chapter, index) => [numbers[index], index, chapter])
        .sort((a, b) => a[0] - b[0] || a[1] - b[1]).map(entry => entry[2]);
}

function links(doc, base) {
    let site = siteOf(hostOf(base));
    let out = [];
    for (let anchor of doc.querySelectorAll("a[href]")) {
        let href = cleanUrl(anchor.getAttribute("href"), base);
        if (!href || siteOf(hostOf(href)) !== site) {
            continue;
        }
        if (/\.(jpe?g|png|gif|webp|zip|pdf|epub|css|js)(\?|$)/i.test(href)) {
            continue;
        }
        out.push([href, textOf(anchor) || anchor.getAttribute("title") || "", anchor]);
    }
    return out;
}

function inBadBlock(anchor) {
    let hints = [];
    for (let node = anchor.parentElement; node; node = node.parentElement) {
        hints.push(node.getAttribute("class") || node.getAttribute("id") || "");
    }
    return BAD_BLOCKS.test(hints.join(" "));
}

/** The selected qdn Global book's catalog, including links pasted from a chapter. */
function qdnGlobalCatalog(url) {
    const parts = new URL(url);
    const domain = "\u0077\u0065\u0062\u006e\u006f\u0076\u0065\u006c.com";
    if (parts.hostname !== domain && !parts.hostname.endsWith("." + domain)) return "";
    const match = /^\/(book|comic)\/(?:[^/]+_)?(\d+)(?:\/(?:catalog|(?:[^/]+_)?\d+))?\/?$/.exec(parts.pathname);
    return match ? "https://www." + domain + "/" + match[1] + "/" + match[2] + "/catalog" : "";
}

function qdnGlobalChapters(doc, base, catalog) {
    const chapters = [], seen = new Set();
    let anchors = doc.querySelectorAll("ul.content-list a[href], div.volume-item ol a[href]");
    if (!anchors.length) anchors = doc.querySelectorAll("a[href]");
    for (const anchor of anchors) {
        const href = cleanUrl(anchor.getAttribute("href"), base);
        if (!href || qdnGlobalCatalog(href) !== catalog) continue;
        const segments = pathOf(href).replace(/^\/|\/$/g, "").split("/");
        const id = segments[segments.length - 1].split("_").pop();
        if (segments.length !== 3 || !/^\d+$/.test(id) || seen.has(id)) continue;
        seen.add(id);
        const title = anchor.getAttribute("title") || textOf(anchor.querySelector("strong") || anchor);
        chapters.push({url: href, name: cleanName(title) || "Chapter " + (chapters.length + 1)});
    }
    return chapters;
}

/** The page's chapter links in reading order: [{url, name}]. */
function findChapters(doc, base) {
    const catalog = qdnGlobalCatalog(base);
    if (catalog) return qdnGlobalChapters(doc, base, catalog);
    let found = links(doc, base);
    if (!found.length) {
        return [];
    }
    let bookPath = pathOf(base).replace(/\/+$/, "");
    let groups = new Map();
    for (let link of found) {
        if (trimSlash(link[0]) === trimSlash(base)) {
            continue;
        }
        let key = shape(link[0]);
        if (!groups.has(key)) {
            groups.set(key, []);
        }
        groups.get(key).push(link);
    }
    let best = null;
    let bestScore = 0;
    for (let [key, members] of groups) {
        let unique = new Set(members.map(m => m[0]));
        if (unique.size < 2 && !(unique.size === 1 && CHAPTER_WORDS.test(members[0][1] || ""))) {
            continue;
        }
        let worded = members.filter(m => CHAPTER_WORDS.test(m[1] || "")).length / members.length;
        let numbered = members.filter(m => chapterNumber(m[1], m[0]) != null).length / members.length;
        let underBook = bookPath ? members.filter(m => pathOf(m[0]).startsWith(bookPath + "/")).length / members.length : 0;
        let sample = members.slice(0, 20);
        let inBad = sample.filter(m => inBadBlock(m[2])).length / sample.length;
        let score = Math.sqrt(unique.size) * (1 + 3 * worded + numbered + 2 * underBook) * (1 - 0.6 * inBad);
        if (!key.includes("{n}")) {
            score *= 0.3;
        }
        if (score > bestScore) {
            best = members;
            bestScore = score;
        }
    }
    if (!best) {
        return [];
    }
    let seen = new Map();
    let chapters = [];
    for (let [href, rawText] of best) {
        let text = cleanName(rawText);
        if (seen.has(href)) {
            let chapter = seen.get(href);
            if (text && CHAPTER_WORDS.test(text) && !CHAPTER_WORDS.test(chapter.name)) {
                chapter.name = text;
            }
            continue;
        }
        let chapter = { url: href, name: text || "Chapter " + (chapters.length + 1) };
        seen.set(href, chapter);
        chapters.push(chapter);
    }
    return readingOrder(chapters);
}

/** Further pages of a chapter list (?page=2, /page/2, rel=next), not yet read. */
function listPages(doc, base, seen) {
    let out = [];
    let baseParts = new URL(base);
    let basePath = baseParts.pathname.replace(/\/+$/, "");
    let slug = (basePath.split("/").pop() || "").replace(/\.\w+$/, "");
    let prefix = basePath.split("/page/")[0].replace(/\.\w+$/, "");
    for (let anchor of doc.querySelectorAll("a[href], link[href]")) {
        let href = cleanUrl(anchor.getAttribute("href"), base);
        if (!href || seen.has(href) || out.includes(href)) {
            continue;
        }
        let parts = new URL(href);
        if (parts.host !== baseParts.host) {
            continue;
        }
        let rel = String(anchor.getAttribute("rel") || "");
        let sameBook = parts.pathname.replace(/\/+$/, "").startsWith(prefix) || (slug.length > 3 && parts.search.includes(slug));
        let paged = /([?&](page|p|pg|pageNo|epage)=\d+)|(\/page\/\d+\/?$)|(_\d+\/?$)/i.test(href);
        if ((sameBook && paged) || (/next/i.test(rel) && sameBook)) {
            out.push(href);
        }
    }
    // Pages a script draws as buttons (no links): the page's own data names them, as a Laravel
    // paginator does ("next_page_url", "last_page_url": "...?page=2") in Inertia's data-page JSON.
    for (let href of dataPageUrls(doc, base)) {
        let parts = new URL(href);
        if (parts.host === baseParts.host && !seen.has(href) && !out.includes(href)
            && parts.pathname.replace(/\/+$/, "").startsWith(prefix) && /[?&](page|p|pg|pageNo)=\d+/i.test(href)) {
            out.push(href);
        }
    }
    return out;
}

/** The list page addresses in a page's embedded data (scripts and data-page attributes). */
function dataPageUrls(doc, base) {
    let out = [];
    let texts = Array.from(doc.querySelectorAll("script")).map(s => s.textContent || "")
        .concat(Array.from(doc.querySelectorAll("[data-page]")).map(el => el.getAttribute("data-page") || ""));
    for (let text of texts) {
        if (text.length > 3000000 || !/_page_url/.test(text)) {
            continue;
        }
        for (let match of text.matchAll(/"(?:first|last|next|prev)_page_url"\s*:\s*"((?:[^"\\]|\\.)*)"/g)) {
            let url;
            try {
                url = cleanUrl(JSON.parse('"' + match[1] + '"'), base);
            } catch (e) {
                continue;
            }
            if (url && !out.includes(url)) {
                out.push(url);
            }
        }
    }
    return out;
}

/** List pages that differ only in a page number: every page up to the highest one shown. */
function numberedPages(pages) {
    if (!pages.length) {
        return pages;
    }
    let pattern = null;
    let numbers = [];
    for (let url of pages) {
        let found = Array.from(url.matchAll(/([?&/_=-])(\d{1,4})(?=(\.html?)?(\/|&|$))/g));
        if (!found.length) {
            return pages;
        }
        let last = found[found.length - 1];
        let start = last.index + last[1].length;
        let shapeNow = url.slice(0, start) + "{n}" + url.slice(start + last[2].length);
        if (pattern == null) {
            pattern = shapeNow;
        } else if (shapeNow !== pattern) {
            return pages;
        }
        numbers.push(parseInt(last[2], 10));
    }
    let top = Math.max(...numbers);
    if (top > 400 || top <= new Set(numbers).size) {
        return pages;
    }
    let low = Math.min(...numbers);
    let out = [];
    for (let n = low; n <= top; n++) {
        out.push(pattern.replace("{n}", String(n)));
    }
    return out;
}

const ALL_CHAPTERS = new RegExp(
    "^\\s*(view|see|show|read)?\\s*(all|full|complete)\\s*(chapters?|episodes?|list|chapter list|toc)\\b|" +
    "^\\s*(chapter list|table of contents|contents|toc|index)\\s*$|" +
    "全部章[节節]|章[节節]目[录錄]|完整目[录錄]|目[录錄]|章[节節]列表|查看(全部|完整)章[节節]|전체\\s*(목록|회차)|" +
    "目次|すべての話|^\\s*(oldest|ascending|sort by oldest|from the beginning)\\s*$", "i");

function fullListLinks(doc, base) {
    let out = [];
    for (let anchor of doc.querySelectorAll("a[href]")) {
        if (ALL_CHAPTERS.test(textOf(anchor) || anchor.getAttribute("title") || "")) {
            let url = cleanUrl(anchor.getAttribute("href"), base);
            if (url && trimSlash(url) !== trimSlash(base) && siteOf(hostOf(url)) === siteOf(hostOf(base)) && !out.includes(url)) {
                out.push(url);
            }
        }
    }
    return out.slice(0, 3);
}

function nextLink(doc, base, words) {
    words = words || NEXT_WORDS;
    for (let link of doc.querySelectorAll("a[rel][href], link[rel][href]")) {
        if (/(^|\s)next(\s|$)/i.test(link.getAttribute("rel"))) {
            let href = cleanUrl(link.getAttribute("href"), base);
            if (href) {
                return href;
            }
        }
    }
    for (let anchor of doc.querySelectorAll("a[href]")) {
        if (words.test(textOf(anchor) || anchor.getAttribute("title") || anchor.getAttribute("aria-label") || "")) {
            let href = cleanUrl(anchor.getAttribute("href"), base);
            if (href && trimSlash(href) !== trimSlash(base)) {
                return href;
            }
        }
    }
    return "";
}

const CHAPTER_PATH = /\/(c|ch|chap|chapter|episode|ep|vol|v)[-_.]?\d+(\.\d+)?(\/|\.html?|$)/i;

function isChapterAddress(url) {
    return CHAPTER_PATH.test(pathOf(url));
}

/** The addresses above a chapter's, nearest first: /manga/x/c147/2.html -> /manga/x/c147/, /manga/x/. */
function parentAddresses(url) {
    let parts = new URL(url);
    let segments = parts.pathname.split("/").filter(s => s);
    let out = [];
    while (segments.length) {
        segments = segments.slice(0, -1);
        if (!segments.length) {
            break;
        }
        let path = "/" + segments.join("/") + "/";
        if (!CHAPTER_PATH.test(path)) {
            out.push(parts.protocol + "//" + parts.host + path);
        }
    }
    return out.slice(0, 2);
}

/** Scrolls the live page to its end and clicks "Load more" until it stops growing (lists that load as you scroll). */
function scrollToEnd() {
    return new Promise(resolve => {
        let words = /^(load|show|view|see)\s+(more|all)|more chapters|all chapters|show all|view all|더보기|더 보기|加[载載]更多|載入更多|查看更多|全部章[节節]|展[开開]全部|更多章[节節]|もっと見る/i;
        let rounds = 0, still = 0, last = 0;
        function step() {
            rounds++;
            Array.from(document.querySelectorAll("button, a, [role=button], div[class*=more], span[class*=more]"))
                .filter(el => { let t = (el.innerText || "").trim(); return t.length < 40 && words.test(t) && el.offsetParent; })
                .slice(0, 2).forEach(el => {
                    try {
                        let href = el.getAttribute("href");
                        if (!href || /^#|javascript/i.test(href)) {
                            el.click();
                        }
                    } catch (e) {
                        // a control that refuses the click
                    }
                });
            window.scrollTo(0, document.documentElement.scrollHeight);
            let size = document.documentElement.scrollHeight + document.querySelectorAll("[class*=chapter] a, [id*=chapter] a, li a").length;
            still = size === last ? still + 1 : 0;
            last = size;
            if (still >= 3 || rounds >= 60) {
                window.scrollTo(0, 0);
                resolve();
                return;
            }
            setTimeout(step, 700);
        }
        step();
    });
}

function sameAddress(a, b) {
    return trimSlash(String(a || "").split("#")[0]) === trimSlash(String(b || "").split("#")[0]);
}

function mergeNames(chapters, found) {
    let byUrl = new Map(chapters.map(c => [c.url, c]));
    for (let chapter of found) {
        let earlier = byUrl.get(chapter.url);
        if (earlier && bare(earlier.name) && !bare(chapter.name)) {
            earlier.name = chapter.name;
        }
    }
}

async function moreListPages(doc, base, chapters, warnings, publish, active) {
    let seenPages = new Set([base]);
    let known = new Set(chapters.map(c => c.url));
    let queue = numberedPages(listPages(doc, base, seenPages));
    if (queue.length > 2 && !publish) {
        // Every numbered list page at once (8 at a time), kept in page order.
        let pages = await pool(queue.slice(0, MAX_LIST_PAGES), 8, async url => {
            let read = await page(url, base);
            return findChapters(read.doc, read.url);
        });
        for (let found of pages) {
            if (!found) {
                continue;
            }
            mergeNames(chapters, found);
            let more = found.filter(c => !known.has(c.url));
            more.forEach(c => known.add(c.url));
            chapters.push(...more);
        }
        if (queue.length > MAX_LIST_PAGES) {
            warnings.push("The chapter list goes on past " + MAX_LIST_PAGES + " pages; read the first ones.");
        }
        return chapters.length > 2 ? readingOrder(chapters) : chapters;
    }
    if (publish && queue.length && active()) {
        publish(chapters);
        if (chapterNumber(chapters[0].name, chapters[0].url) > 1) queue.reverse();
    }
    let pages = 0;
    while (queue.length && pages < MAX_LIST_PAGES && active()) {
        let url = queue.shift();
        if (seenPages.has(url)) {
            continue;
        }
        seenPages.add(url);
        pages++;
        let read;
        try {
            read = await page(url, base);
        } catch (e) {
            continue;
        }
        let found = findChapters(read.doc, read.url);
        mergeNames(chapters, found);
        let more = found.filter(c => !known.has(c.url));
        more.forEach(c => known.add(c.url));
        chapters.push(...more);
        if (publish && more.length && active()) publish(chapters);
        for (let next of listPages(read.doc, read.url, seenPages)) {
            if (!queue.includes(next)) {
                queue.push(next);
            }
        }
    }
    if (pages >= MAX_LIST_PAGES) {
        warnings.push("The chapter list goes on past " + MAX_LIST_PAGES + " pages; read the first ones.");
    }
    return chapters.length > 2 ? readingOrder(chapters) : chapters;
}

async function chain(start, doc, warnings, publish, active) {
    let chapters = [];
    let seen = new Set();
    let url = start;
    let current = doc;
    while (url && !seen.has(url) && chapters.length < MAX_CHAIN && active()) {
        seen.add(url);
        let heading = current.querySelector("h1, h2");
        chapters.push({ url: url, name: textOf(heading) || "Chapter " + (chapters.length + 1) });
        if (publish) publish(chapters);
        let following = nextLink(current, url);
        if (!following || seen.has(following)) {
            break;
        }
        let read;
        try {
            read = await page(following, url);
        } catch (e) {
            break;
        }
        url = read.url;
        current = read.doc;
    }
    if (chapters.length >= MAX_CHAIN) {
        warnings.push("Followed " + MAX_CHAIN + " chapters through their 'next' links; stopped there.");
    }
    return chapters;
}

/**
 * Every chapter of a MangaBuddy-platform page (mangak and its sister sites): the page holds its newest 50
 * (initialManga in __NEXT_DATA__), the rest come from the site's API (its address in /api/site-config),
 * titles/<id>/chapters. [] for any other page.
 */
async function platformChapters(doc, final) {
    let data = doc.querySelector("script#__NEXT_DATA__");
    let found = data ? /"initialManga"\s*:\s*\{\s*"id"\s*:\s*"([\w-]+)"/.exec(data.textContent || "") : null;
    if (!found) {
        return [];
    }
    try {
        let origin = new URL(final).origin;
        let config = await load(origin + "/api/site-config", final);
        let api = (/"apiUrl"\s*:\s*"([^"]+)"/.exec(config.html) || [])[1];
        if (!api) {
            return [];
        }
        let answer = await load(api.replace(/\/+$/, "") + "/titles/" + found[1] + "/chapters", final);
        let listed = ((JSON.parse(answer.html).data || {}).chapters || []).filter(c => c && c.url);
        listed.sort((a, b) => (Number(a.number) || 0) - (Number(b.number) || 0));
        return listed.map(c => ({ url: new URL(c.url, origin).href, name: c.name || "Chapter " + c.number }));
    } catch (e) {
        return [];
    }
}

/** An Inertia app's page data ({component, props, version, ...}) in `doc`, or {}. */
function appPage(doc) {
    let holder = doc.querySelector('script[data-page="app"]');
    let raw = holder ? holder.textContent : null;
    if (raw == null) {
        let element = doc.querySelector("[data-page]");
        raw = element ? element.getAttribute("data-page") : null;
    }
    try {
        let data = raw ? JSON.parse(raw) : {};
        return data && typeof data === "object" ? data : {};
    } catch (e) {
        return {};
    }
}

/**
 * Every chapter of an Inertia app's book page (bookkor), oldest first, or []. The page holds only its
 * newest 10 episodes (props.episodes, out of episodesTotal); the site's script asks the same address for
 * the rest as a partial reload of props.episodesAll.
 */
async function appChapters(doc, final) {
    let data = appPage(doc);
    let props = data.props && typeof data.props === "object" ? data.props : {};
    let rows = Array.isArray(props.episodes) ? props.episodes : [];
    if (!rows.length) {
        return [];
    }
    if ((Number(props.episodesTotal) || 0) > rows.length && data.component) {
        try {
            let answer = await load(final, final, {
                "X-Inertia": "true", "X-Inertia-Version": String(data.version || ""),
                "X-Inertia-Partial-Component": String(data.component), "X-Inertia-Partial-Data": "episodesAll",
                "X-Requested-With": "XMLHttpRequest", "Accept": "text/html, application/xhtml+xml"
            });
            let full = ((JSON.parse(answer.html).props || {}).episodesAll || {}).rows;
            if (Array.isArray(full) && full.length > rows.length) {
                rows = full;
            }
        } catch (e) {
            // the newest ones only
        }
    }
    let base = final.replace(/\/+$/, "") + "/";
    let chapters = [];
    for (let row of rows) {
        let title = Array.isArray(row) ? row[1] : row && row.title;
        let slug = Array.isArray(row) ? row[2] : row && row.slug;
        if (typeof slug === "string" && slug) {
            chapters.push({ url: new URL(encodeURI(slug), base).href, name: String(title || slug) });
        }
    }
    return String(props.episodeOrder || "").toLowerCase() === "desc" ? chapters.reverse() : chapters;
}

async function book(url, onChapters, active = () => true) {
    let doc, final;
    url = qdnGlobalCatalog(url || location.href) || acqqSeries(asuraAddress(webtoonsSeries(dm5Desktop(url || location.href))));
    if (sameAddress(url, location.href)) {
        // The page the site's scripts built: the desktop reads this one only after the plain page fails.
        doc = document;
        final = location.href;
    } else {
        let read = await page(url);
        doc = read.doc;
        final = read.url;
    }
    if (isBkr(final) && doc === document) return bkrBook(active);
    let chapters = findChapters(doc, final);
    if (isChapterAddress(final)) {
        // A chapter's link (a manga chapter's pages look like a chapter list): the series page above it.
        for (let parent of parentAddresses(final)) {
            let read;
            try {
                read = await page(parent, final);
            } catch (e) {
                continue;
            }
            let found = findChapters(read.doc, read.url);
            if (found.length >= 2 && found.filter(c => isChapterAddress(c.url)).length >= found.length / 2) {
                doc = read.doc;
                final = read.url;
                chapters = found;
                break;
            }
        }
    }
    let info = metadata(doc, final);
    let warnings = [];
    let expected = parseInt(String(info.chapters || "").replace(/\D/g, ""), 10) || 0;
    if (chapters.length && (expected && chapters.length < expected * 0.8 || startsMidBook(chapters))) {
        // Only some chapters (often a newest-first "Latest chapters" box): the "All chapters" page.
        for (let link of fullListLinks(doc, final)) {
            let read;
            try {
                read = await page(link, final);
            } catch (e) {
                continue;
            }
            let found = findChapters(read.doc, read.url);
            if (found.length > chapters.length) {
                doc = read.doc;
                final = read.url;
                chapters = found;
                break;
            }
        }
    }
    let episodes = [];
    if (webtoonsTitle(final)) {
        // Every episode from the episode list (the series pages show ten each).
        final = webtoonsDesktop(final);
        try {
            episodes = webtoonsChapters((await load(webtoonsEpisodesApi(final), final)).html);
        } catch (e) {
            episodes = [];
        }
        if (episodes.length) {
            chapters = episodes;
        }
        for (let [key, value] of Object.entries(webtoonsMetadata(doc))) {
            if (value && (!Array.isArray(value) || value.length)) {
                info[key] = value;
            }
        }
    }
    let published = [];
    const entries = chapters => chapters.map((chapter, index) => ({
        url: chapter.url, name: chapter.name, number: index + 1, bookUrl: final, isVIP: !!chapter.paid, isPaid: !!chapter.paid
    }));
    function publish(chapters, numbered = true) {
        let ordered = numbered ? readingOrder(chapters) : chapters.slice();
        if (numbered) {
            // Only publish the known beginning, including when the source lists its newest chapters first.
            let expectedNumber = chapterNumber(ordered[0].name, ordered[0].url);
            let end = 0;
            if (expectedNumber === 0 || expectedNumber === 1) {
                for (const chapter of ordered) {
                    const number = chapterNumber(chapter.name, chapter.url);
                    if (number == null || number <= expectedNumber - 1 || number > expectedNumber) break;
                    if (number === expectedNumber) expectedNumber++;
                    end++;
                }
            }
            ordered = ordered.slice(0, end);
        }
        if (ordered.length > published.length && published.every((chapter, i) => chapter.url === ordered[i].url)) {
            published = ordered;
            onChapters(entries(published));
        }
    }
    if (chapters.length && !episodes.length && !qdnGlobalCatalog(final)) {
        chapters = await moreListPages(doc, final, chapters, warnings, onChapters && publish, active);
    }
    if (!active()) return failure("the reader was closed");
    let listed = await platformChapters(doc, final);
    if (listed.length > chapters.length) {
        chapters = listed;
    }
    listed = await appChapters(doc, final);
    if (listed.length > chapters.length) {
        chapters = listed;
    }
    listed = dm5Chapters(doc, final);
    if (listed.length) {
        chapters = listed;  // both tabs, in reading order (the address groups split them)
        for (let [key, value] of Object.entries(dm5Metadata(doc))) {
            if (value) {
                info[key] = value;
            }
        }
    }
    let sold = acqqComic(final) ? acqqChapters(doc, final) : [];
    if (sold.length) {
        // The comic page lists every chapter, the paid ones marked (Skip paid leaves those out).
        chapters = sold;
        expected = 0;
        for (let [key, value] of Object.entries(acqqMetadata(doc))) {
            if (value) {
                info[key] = value;
            }
        }
    }
    if (doc === document && (chapters.length < 2 || (expected && chapters.length < expected * 0.8) || hasGap(chapters))) {
        // A list that loads as you scroll, or behind "Load more".
        await scrollToEnd();
        let found = findChapters(document, location.href);
        if (found.length > chapters.length) {
            chapters = found;
        }
    }
    if (!chapters.length && nextLink(doc, final)) {
        // No list: the page may be a chapter itself; follow its "next" links.
        chapters = await chain(final, doc, warnings, onChapters && (found => publish(found, false)), active);
    }
    if (!chapters.length) {
        return { error: "The generic engine found no chapter list on this page.", noParser: true };
    }
    if (published.length) {
        const byUrl = new Map(chapters.map(chapter => [chapter.url, chapter]));
        chapters = published.map(chapter => {
            const named = byUrl.get(chapter.url) || chapter;
            byUrl.delete(chapter.url);
            return named;
        }).concat(Array.from(byUrl.values()));
    }
    let list = entries(chapters);
    return {
        api: GEN_API,
        engine: "generic",
        ruleName: "Generic (no site rules)",
        bookUrl: final,
        pageUrl: final,
        bookname: info.title || hostOf(final),
        author: isBkr(final) ? (doc.querySelector("h1")?.parentElement?.nextElementSibling
            ?.querySelector("span:not(.border)")?.textContent.trim() || info.author) : info.author,
        ...(isBkr(final) ? {language: "ko"} : {}),
        introduction: info.description,
        introductionHTML: "",
        coverUrl: info.cover || null,
        tags: info.tags,
        status: info.status,
        published: info.published,
        updated: info.updated,
        rating: info.rating,
        likes: info.likes,
        views: info.views,
        chapterCount: list.length,
        chapters: list,
        warnings: warnings
    };
}

// -- DM5-platform manga sites (fanfox, mangahere) ---------------------------------------------------
// A book page lists its chapters in two tabs, newest first, under two address shapes (/c1046.5/ and
// /v01/c001/). A chapter page draws no pages: its script asks chapterfun.ashx for them, two at a time,
// and the page's key and every answer are packed JavaScript (Dean Edwards' p,a,c,k,e,d). The pages'
// server wants the site as the Referer. (The mobile site's chapters say "licensed and not available".)

const PACKED = /\}\s*\(\s*'((?:[^'\\]|\\.)*)'\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*'((?:[^'\\]|\\.)*)'\s*\.split\(\s*'\|'\s*\)/g;
const RADIX = "0123456789abcdefghijklmnopqrstuvwxyz";
// The site's advertisement that ends every chapter (HaruNeko leaves it out the same way).
const DM5_AD_SIZE = [1000, 563];

/** The code of each packed script in `source` (`eval(function(p,a,c,k,e,d){...}('...',62,9,'...'.split('|'),0,{}))`). */
function unpackJs(source) {
    let out = [];
    for (let found of String(source || "").matchAll(PACKED)) {
        let radix = parseInt(found[2], 10);
        let count = parseInt(found[3], 10);
        let words = found[4].split("|");
        if (radix < 2 || radix > 62) {
            continue;
        }
        let name = n => (n < radix ? "" : name(Math.floor(n / radix)))
            + (n % radix > 35 ? String.fromCharCode(n % radix + 29) : RADIX[n % radix]);
        let table = new Map();
        for (let i = 0; i < count; i++) {
            table.set(name(i), i < words.length && words[i] ? words[i] : name(i));
        }
        let payload = found[1].replace(/\\(.)/g, "$1");
        out.push(payload.replace(/\b\w+\b/g, word => (table.has(word) ? table.get(word) : word)));
    }
    return out;
}

const ASURA_HOSTS = new Set(["asuracomic.net", "www.asuracomic.net", "asurascans.com", "www.asurascans.com"]);

/**
 * An Asura comic's address as asurascans.com has it: /comics/<name>[/chapter/<n>]. Its old addresses
 * (asuracomic.net/series/<name>) now lead to the home page, read as a book called "Series".
 */
function asuraAddress(url) {
    let parsed;
    try {
        parsed = new URL(url);
    } catch (e) {
        return url;
    }
    if (!ASURA_HOSTS.has(parsed.hostname.toLowerCase())) {
        return url;
    }
    let found = /^\/(?:series|comics)\/([^/]+)(\/chapter\/[^/]+)?\/?$/.exec(parsed.pathname);
    return found ? "https://asurascans.com/comics/" + found[1] + (found[2] || "") : url;
}

/** An Asura comic chapter's pictures, in order, from its page's data (the page draws them with a script). */
function asuraPages(html) {
    let text = String(html || "").replace(/&quot;/g, '"').replace(/&amp;/g, "&");
    let pages = [];
    let pattern = /\{"url":\[0,"(https:\/\/[^"]+\/asura-images\/chapters\/[^"]+)"\]/g, found;
    while ((found = pattern.exec(text))) {
        if (pages.indexOf(found[1]) < 0) {
            pages.push(found[1]);
        }
    }
    return pages;
}

const DM5_MOBILE = { "m.fanfox.net": "fanfox.net", "m.mangahere.cc": "www.mangahere.cc" };
const DM5_DESKTOP = new Set(["fanfox.net", "www.fanfox.net", "mangahere.cc", "www.mangahere.cc"]);

/**
 * A DM5-platform mobile address as the desktop one (whose chapters have pages); other addresses as they are.
 * A phone's web view is sent from the desktop pages to the mobile site, so the page it shows is not read.
 */
function dm5Desktop(url) {
    let parsed;
    try {
        parsed = new URL(url);
    } catch (e) {
        return url;
    }
    // Always https: an http chapter page held no pages (a book opened from an http link read none).
    let name = parsed.hostname.toLowerCase();
    let host = DM5_MOBILE[name] || (DM5_DESKTOP.has(name) ? name : "");
    if (!host) {
        return url;
    }
    parsed.protocol = "https:";
    parsed.hostname = host;
    parsed.pathname = parsed.pathname.replace(/^\/roll_manga\//, "/manga/");
    parsed.hash = "";
    return parsed.href;
}

/** A DM5-platform book page's chapters, oldest first ([] for any other page). */
function dm5Chapters(doc, base) {
    let anchors = Array.from(doc.querySelectorAll("#chapterlist ul.detail-main-list li a[href]")).reverse();
    let seen = new Set();
    let out = [];
    for (let anchor of anchors) {
        let url = cleanUrl(anchor.getAttribute("href"), base);
        if (!url || seen.has(url) || !/\/c\d+(\.\d+)?\//.test(url)) {
            continue;
        }
        seen.add(url);
        let title = anchor.querySelector(".title3");
        out.push({ url: url, name: cleanName(title ? textOf(title) : anchor.getAttribute("title") || "") });
    }
    let number = chapter => {
        let found = /\/c(\d+(?:\.\d+)?)\//.exec(chapter.url);
        return found ? parseFloat(found[1]) : Infinity;
    };
    return out.map((chapter, index) => [chapter, index])
        .sort((a, b) => (number(a[0]) - number(b[0])) || (a[1] - b[1]))
        .map(pair => pair[0]);
}

/** The title and whole synopsis a DM5-platform book page shows ({} for any other page). */
function dm5Metadata(doc) {
    let title = doc.querySelector(".detail-info-right-title-font");
    if (!title) {
        return {};
    }
    let synopsis = doc.querySelector(".fullcontent") || doc.querySelector(".detail-info-right-content");
    return { title: textOf(title), description: synopsis ? cleanSynopsis(textOf(synopsis)) : "" };
}

/**
 * {cid, count, key, images} of a DM5-platform chapter page, or null for any other page. `images` is the
 * page's own list when it has one (newImgs), else [] (they come from chapterfun.ashx).
 */
function dm5Chapter(html) {
    let cid = /\bvar\s+chapterid\s*=\s*(\d+)/.exec(html || "");
    let count = /\bimagecount\s*=\s*(\d+)/.exec(html || "");
    if (!cid || !count) {
        return null;
    }
    let key = "";
    let images = [];
    for (let code of unpackJs(html)) {
        code = code.split("\\").join("");
        let found = /guidkey\s*=\s*([^;]+);/.exec(code);
        if (found && !key) {
            key = Array.from(found[1].matchAll(/'([^']*)'/g), m => m[1]).join("");
        }
        let listed = /newImgs\s*=\s*\[([^\]]*)\]/.exec(code);
        if (listed && !images.length) {
            images = Array.from(listed[1].matchAll(/['"]([^'"]+)['"]/g), m => m[1]);
        }
    }
    return { cid: cid[1], count: parseInt(count[1], 10), key: key, images: images };
}

/** The page addresses in one chapterfun.ashx answer (usually two pages, from the one asked for). */
function dm5Images(answer, base) {
    let codes = unpackJs(answer);
    for (let code of codes.length ? codes : [String(answer || "")]) {
        let values = /pvalue\s*=\s*\[([^\]]*)\]/.exec(code);
        if (!values) {
            continue;
        }
        let pix = /\bpix\s*=\s*"([^"]*)"/.exec(code);
        let first = /i\s*==\s*0\s*\)\s*\{\s*pvalue\[i\]\s*=\s*"([^"]*)"\s*\+/.exec(code);
        return Array.from(values[1].matchAll(/"([^"]*)"/g), (m, index) => {
            let prefix = first && index === 0 ? first[1] : (pix ? pix[1] : "");
            return new URL(prefix + m[1], base).href;
        });
    }
    return [];
}

/** [width, height] of a JPEG, PNG, GIF or WebP from its bytes, or null. */
function imageSize(bytes) {
    if (!bytes || bytes.length < 24) {
        return null;
    }
    let big = (at, n) => { let v = 0; for (let i = 0; i < n; i++) { v = v * 256 + bytes[at + i]; } return v; };
    let little = (at, n) => { let v = 0; for (let i = n - 1; i >= 0; i--) { v = v * 256 + bytes[at + i]; } return v; };
    let ascii = (at, n) => String.fromCharCode.apply(null, Array.from(bytes.subarray(at, at + n)));
    if (bytes[0] === 137 && ascii(1, 3) === "PNG") {
        return [big(16, 4), big(20, 4)];
    }
    if (ascii(0, 6) === "GIF87a" || ascii(0, 6) === "GIF89a") {
        return [little(6, 2), little(8, 2)];
    }
    if (ascii(0, 4) === "RIFF" && ascii(8, 4) === "WEBP" && bytes.length >= 30) {
        let kind = ascii(12, 4);
        if (kind === "VP8X") {
            return [1 + little(24, 3), 1 + little(27, 3)];
        }
        if (kind === "VP8 ") {
            return [little(26, 2) & 0x3fff, little(28, 2) & 0x3fff];
        }
        if (kind === "VP8L") {
            let bits = little(21, 4);
            return [(bits & 0x3fff) + 1, Math.floor(bits / 16384) % 16384 + 1];
        }
    }
    if (bytes[0] === 0xff && bytes[1] === 0xd8) {
        let at = 2;
        while (at + 9 < bytes.length) {
            if (bytes[at] !== 0xff) {
                at += 1;
                continue;
            }
            let marker = bytes[at + 1];
            if ([0xc0, 0xc1, 0xc2, 0xc3, 0xc5, 0xc6, 0xc7, 0xc9, 0xca, 0xcb, 0xcd, 0xce, 0xcf].includes(marker)) {
                return [big(at + 7, 2), big(at + 5, 2)];
            }
            if (marker === 0xd8 || marker === 0x01 || (marker >= 0xd0 && marker <= 0xd7) || marker === 0xff) {
                at += marker === 0xff ? 1 : 2;
                continue;
            }
            at += 2 + big(at + 2, 2);
        }
    }
    return null;
}

/** A DM5-platform chapter (fanfox, mangahere): its pages from chapterfun.ashx; null for other pages. */
async function dm5MangaChapter(html, final) {
    let info = dm5Chapter(html);
    if (!info) {
        return null;
    }
    let count = Math.min(info.count, MAX_MANGA_PAGES);
    let images = info.images.map(image => new URL(image, final).href).slice(0, count);
    if (!images.length && count) {
        let ask = final.replace(/\/[^\/]*$/, "") + "/chapterfun.ashx";
        let found = new Map();  // page index -> its address
        // Each answer holds two pages: every other page is asked for, then any still missing.
        for (let round = 0; round < 2; round++) {
            let wanted = [];
            for (let page = 1; page <= count; page += round === 0 ? 2 : 1) {
                if (round === 0 || !found.has(page - 1)) {
                    wanted.push(page);
                }
            }
            if (!wanted.length) {
                break;
            }
            await pool(wanted, 6, async page => {
                let answer = await load(ask + "?cid=" + info.cid + "&page=" + page + "&key=" + info.key, final,
                    { "X-Requested-With": "XMLHttpRequest" });
                dm5Images(answer.html, final).forEach((image, offset) => {
                    if (page - 1 + offset < count && !found.has(page - 1 + offset)) {
                        found.set(page - 1 + offset, image);
                    }
                });
            });
        }
        for (let index = 0; index < count; index++) {
            if (found.has(index)) {
                images.push(found.get(index));
            }
        }
    }
    if (!images.length) {
        throw new Error("the site listed no pages for this chapter");
    }
    if (images.length > 1) {
        try {
            let last = await load(images[images.length - 1], final, { Accept: "image/*" });
            let size = imageSize(last.bytes);
            if (size && size[0] === DM5_AD_SIZE[0] && size[1] === DM5_AD_SIZE[1]) {
                images.pop();
            }
        } catch (e) {
            // kept
        }
    }
    return images.map(image => "<p><img src=\"" + image.replace(/"/g, "&quot;") + "\" alt=\"\"/></p>").join("");
}

// -- webtoons.com -----------------------------------------------------------------------------------
// A series page shows ten episodes a page; the mobile site's API lists them all. An episode's images are
// lazy (`data-url`) on the desktop page and a script list (`imageList = [{url: ...}]`) on the mobile one, and
// their server wants the site as the Referer. A phone is sent to m.webtoons.com (by the server, on its
// browser's name): the app's requests there name a desktop browser instead (DESKTOP_AGENT).

const WEBTOONS = /(^|\.)webtoons\.com$/i;
const DESKTOP_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36";

/** ["webtoon" or "canvas", title number] of a webtoons.com series or episode address, else null. */
function webtoonsTitle(url) {
    let parsed;
    try {
        parsed = new URL(url);
    } catch (e) {
        return null;
    }
    let found = /(?:^|&)title_no=(\d+)/.exec(parsed.search.replace(/^\?/, ""));
    if (!found || !WEBTOONS.test(parsed.hostname)) {
        return null;
    }
    return [/\/(canvas|challenge)\//.test(parsed.pathname) ? "canvas" : "webtoon", found[1]];
}

/** A webtoons.com address on www (the mobile site's as the desktop one), without the redirect marker. */
function webtoonsDesktop(url) {
    if (!webtoonsTitle(url)) {
        return url;
    }
    let parsed = new URL(url);
    let query = parsed.search.replace(/^\?/, "").split("&").filter(q => q && !q.startsWith("webtoon-platform-redirect=")).join("&");
    return "https://www.webtoons.com" + parsed.pathname + (query ? "?" + query : "");
}

/** The series page of a webtoons.com episode address (`.../episode-slug/viewer?title_no=95&episode_no=1`). */
function webtoonsSeries(url) {
    let desktop = webtoonsDesktop(url);
    let parsed = new URL(desktop);
    if (!parsed.pathname.endsWith("/viewer")) {
        return desktop;
    }
    let path = parsed.pathname.slice(0, -"/viewer".length).replace(/\/[^\/]*$/, "") + "/list";
    return "https://www.webtoons.com" + path + "?title_no=" + webtoonsTitle(url)[1];
}

function webtoonsEpisodesApi(url) {
    let [kind, number] = webtoonsTitle(url);
    return "https://m.webtoons.com/api/v1/" + kind + "/" + number + "/episodes?pageSize=99999";
}

/** The episodes in the episodes API's answer, oldest first ([] when it lists none). */
function webtoonsChapters(answer) {
    let rows;
    try {
        rows = ((JSON.parse(answer || "{}").result || {}).episodeList) || [];
    } catch (e) {
        return [];
    }
    return rows.filter(row => row && typeof row === "object" && row.viewerLink)
        .sort((a, b) => (Number(a.episodeNo) || 0) - (Number(b.episodeNo) || 0))
        .map(row => ({
            url: webtoonsDesktop(new URL(row.viewerLink, "https://www.webtoons.com/").href),
            name: cleanName(String(row.episodeTitle || "Episode " + row.episodeNo))
        }));
}

/** Title, author, synopsis and genres of a webtoons.com series page (desktop or mobile). */
function webtoonsMetadata(doc) {
    let title = doc.querySelector("h1.subj, h1.title, strong.subject");
    let author = doc.querySelector(".author_area, .author");
    let synopsis = doc.querySelector("p.summary, .summary");
    let genres = Array.from(doc.querySelectorAll(".info .genre, h2.genre, p.genre, .genre"), textOf).filter(g => g);
    let authorText = (author ? textOf(author) : "").replace(/\s*author info\s*$/i, "").trim().replace(/\s*,\s*/g, ", ");
    return {
        title: title ? textOf(title) : "", author: authorText,
        description: synopsis ? cleanSynopsis(textOf(synopsis)) : "", tags: Array.from(new Set(genres)).slice(0, 8)
    };
}

/** An episode's images in order: the desktop page's lazy `data-url`s, else the mobile page's script list. */
function webtoonsImages(html, base) {
    let doc = parse(html || "");
    let images = Array.from(doc.querySelectorAll("#_imageList img[data-url]"), img => cleanUrl(img.getAttribute("data-url"), base));
    if (!images.filter(i => i).length) {
        let listed = /imageList\s*=\s*\[([\s\S]*?)\]\s*;/.exec(html || "");
        images = listed ? Array.from(listed[1].matchAll(/url\s*:\s*"([^"]+)"/g), m => m[1]) : [];
    }
    return Array.from(new Set(images.filter(i => i)));
}

// -- ac.qq.com (Tencent's comics) -------------------------------------------------------------------
//
// A comic's page lists every chapter, the paid ones marked; a chapter's page keeps its images in DATA, base64
// of JSON with letters put in at the places a "nonce" names. The nonce is written as arithmetic for the page's
// script to work out (`"8" + (+eval("!!1+!1+1")).toString() + ...`), after a decoy that is a plain string.

const ACQQ_PATH = /^\/(?:comic\/comicinfo|comicview\/index|comic\/index|chapter\/index)\/id\/(\d+)(?:\/cid\/(\d+))?/i;

/** [comic id, chapter id or ""] of an ac.qq.com comic or chapter address (the phone site's too), else null. */
function acqqComic(url) {
    let parsed;
    try {
        parsed = new URL(url || "");
    } catch (error) {
        return null;
    }
    if (!["ac.qq.com", "m.ac.qq.com"].includes(parsed.hostname.toLowerCase())) {
        return null;
    }
    let found = ACQQ_PATH.exec(parsed.pathname);
    return found ? [found[1], found[2] || ""] : null;
}

/** The comic's page on the desktop site, for a comic or chapter address; other addresses as they are. */
function acqqSeries(url) {
    let found = acqqComic(url);
    return found ? "https://ac.qq.com/Comic/comicInfo/id/" + found[0] : url;
}

/** A chapter's address on the desktop site (the phone site's page keeps its images elsewhere). */
function acqqChapter(url) {
    let found = acqqComic(url);
    return found && found[1] ? "https://ac.qq.com/ComicView/index/id/" + found[0] + "/cid/" + found[1] : url;
}

/** The comic page's chapters in reading order, `paid` on those the site sells (read in its app). */
function acqqChapters(doc, base) {
    let chapters = [], seen = new Set();
    for (let item of doc.querySelectorAll("ol.chapter-page-all .works-chapter-item")) {
        let link = item.querySelector("a[href]");
        let url = link ? acqqChapter(cleanUrl(link.getAttribute("href"), base)) : "";
        if (!url || seen.has(url) || !(acqqComic(url) || ["", ""])[1]) {
            continue;
        }
        seen.add(url);
        let name = textOf(link) || (link.getAttribute("title") || "").split("：").pop().trim();
        chapters.push({ url, name: /^\d+$/.test(name) ? "第" + name + "话" : name, paid: !!item.querySelector(".ui-icon-pay") });
    }
    return chapters;
}

function acqqMetadata(doc) {
    let title = doc.querySelector(".works-intro-title");
    let author = doc.querySelector(".works-intro-digi .first em, .works-author-name");
    let synopsis = doc.querySelector(".works-intro-short");
    let cover = doc.querySelector(".works-cover img[src]");
    return {
        title: title ? textOf(title) : "", author: author ? textOf(author).replace(/^[\s ]+|[\s ]+$/g, "") : "",
        description: synopsis ? textOf(synopsis) : "", cover: cover ? cover.getAttribute("src") : ""
    };
}

/**
 * The arithmetic a page writes a value as: numbers, strings, ! ~ + - * / % & | ^, comparisons, a ? b : c,
 * brackets, Math, parseInt, eval("...") of the same, the string methods and the page objects it tests for
 * (window.Array, document.children, document.getElementsByTagName('html')). Anything else throws: the page's
 * text is never run.
 */
const SCRIPT_THING = { thing: true };
const SCRIPT_TOKEN = /\s*(?:(\d+\.?\d*|\.\d+)|("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')|([A-Za-z_$][\w$]*)|(===|!==|==|!=|<=|>=|&&|\|\||<<|>>|.))/gy;
const SCRIPT_MATH = { pow: Math.pow, round: Math.round, floor: Math.floor, ceil: Math.ceil, abs: Math.abs, sqrt: Math.sqrt, max: Math.max, min: Math.min };

function scriptValue(source, depth = 0) {
    const fail = () => { throw new Error("the page's value is not arithmetic"); };
    if (depth > 4 || source.length > 4000) {
        fail();
    }
    let tokens = [], at = 0, found;
    SCRIPT_TOKEN.lastIndex = 0;
    while (SCRIPT_TOKEN.lastIndex < source.length && (found = SCRIPT_TOKEN.exec(source))) {
        if (found[1]) {
            tokens.push(["n", parseFloat(found[1])]);
        } else if (found[2]) {
            tokens.push(["s", found[2].slice(1, -1).replace(/\\(.)/g, "$1")]);
        } else if (found[3]) {
            tokens.push(["i", found[3]]);
        } else if (found[4] && found[4].trim()) {
            tokens.push(["p", found[4]]);
        }
    }
    const peek = sign => at < tokens.length && tokens[at][0] === "p" && tokens[at][1] === sign;
    const take = sign => (peek(sign) ? (at++, true) : false);
    const need = sign => take(sign) || fail();
    const isTrue = value => value === SCRIPT_THING || !!value;
    const number = value => (value === SCRIPT_THING ? fail() : typeof value === "string" ? (value.trim() ? Number(value) : 0) : Number(value));
    const text = value => (value === SCRIPT_THING ? fail() : String(value));
    const isName = value => Array.isArray(value);

    function choice() {
        let test = either();
        if (!take("?")) {
            return test;
        }
        let yes = choice();
        need(":");
        let no = choice();
        return isTrue(test) ? yes : no;
    }
    function either() {
        let left = compare();
        while (peek("&&") || peek("||")) {
            let both = take("&&") || !take("||");
            let right = compare();
            left = both ? (isTrue(left) ? right : left) : (isTrue(left) ? left : right);
        }
        return left;
    }
    function compare() {
        let left = bits();
        for (let sign of ["===", "!==", "==", "!=", "<=", ">=", "<", ">"]) {
            if (take(sign)) {
                let right = bits();
                if (sign.includes("=") && sign.length >= 2 && sign !== "<=" && sign !== ">=") {
                    let same = typeof left === "string" && typeof right === "string" ? left === right
                        : left === SCRIPT_THING || right === SCRIPT_THING ? left === right : number(left) === number(right);
                    return sign[0] === "!" ? !same : same;
                }
                let a = number(left), b = number(right);
                return sign === "<=" ? a <= b : sign === ">=" ? a >= b : sign === "<" ? a < b : a > b;
            }
        }
        return left;
    }
    function bits() {
        let left = sum();
        while (["&", "|", "^", "<<", ">>"].some(peek)) {
            let sign = tokens[at++][1], a = number(left) | 0, b = number(sum()) | 0;
            left = sign === "&" ? a & b : sign === "|" ? a | b : sign === "^" ? a ^ b : sign === "<<" ? a << b : a >> b;
        }
        return left;
    }
    function sum() {
        let left = product();
        while (peek("+") || peek("-")) {
            let plus = take("+") || !take("-");
            let right = product();
            left = plus && (typeof left === "string" || typeof right === "string") ? text(left) + text(right)
                : number(left) + number(right) * (plus ? 1 : -1);
        }
        return left;
    }
    function product() {
        let left = unary();
        while (peek("*") || peek("/") || peek("%")) {
            let sign = tokens[at++][1], a = number(left), b = number(unary());
            left = sign === "*" ? a * b : sign === "/" ? a / b : a % b;
        }
        return left;
    }
    function unary() {
        if (take("!")) {
            return !isTrue(unary());
        }
        if (take("~")) {
            return ~(number(unary()) | 0);
        }
        if (take("+")) {
            return number(unary());
        }
        if (take("-")) {
            return -number(unary());
        }
        return member();
    }
    function args() {
        let values = [];
        if (!take(")")) {
            for (;;) {
                values.push(choice());
                if (take(")")) {
                    break;
                }
                need(",");
            }
        }
        return values;
    }
    function member() {
        if (at >= tokens.length) {
            fail();
        }
        let [kind, token] = tokens[at++], value;
        if (kind === "n" || kind === "s") {
            value = token;
        } else if (kind === "p" && token === "(") {
            value = choice();
            need(")");
        } else if (kind === "i" && ["window", "document", "Math", "eval", "parseInt", "Number", "String"].includes(token)) {
            value = ["name", token];
        } else {
            fail();
        }
        for (;;) {
            if (take(".")) {
                if (at >= tokens.length || tokens[at][0] !== "i") {
                    fail();
                }
                let name = tokens[at++][1];
                if (isName(value) && value[0] === "name" && value[1] === "Math") {
                    value = ["name", "Math." + name];
                } else if ((isName(value) && value[0] === "name" && ["window", "document"].includes(value[1])) || value === SCRIPT_THING) {
                    // window.Array, document.children: there; document.getElementsByTagName(...): called below
                    value = peek("(") ? ["name", "document." + name] : SCRIPT_THING;
                } else if (isName(value)) {
                    fail();
                } else if (name === "length" && typeof value === "string") {
                    value = value.length;
                } else {
                    value = ["method", value, name];
                }
            } else if (peek("(") && isName(value)) {
                at++;
                let values = args();
                if (value[0] === "method") {
                    let target = value[1], name = value[2];
                    if (name === "toString") {
                        value = text(target);
                    } else if (typeof target === "string" && ["charCodeAt", "indexOf", "substring", "slice", "substr", "charAt"].includes(name)) {
                        let plain = values.map(v => (name === "indexOf" ? text(v) : number(v)));
                        value = target[name](...plain);
                        if (typeof value === "number" && isNaN(value)) {
                            fail();
                        }
                    } else {
                        fail();
                    }
                } else if (value[1] === "eval" && values.length === 1 && typeof values[0] === "string") {
                    value = scriptValue(values[0], depth + 1);
                } else if (["parseInt", "Number"].includes(value[1]) && values.length) {
                    value = value[1] === "parseInt" ? Math.trunc(number(values[0])) : number(values[0]);
                } else if (value[1] === "String" && values.length) {
                    value = text(values[0]);
                } else if (value[1].startsWith("Math.") && Object.prototype.hasOwnProperty.call(SCRIPT_MATH, value[1].slice(5))) {
                    value = SCRIPT_MATH[value[1].slice(5)](...values.map(number));
                } else if (value[1].startsWith("document.")) {
                    value = SCRIPT_THING;  // document.getElementsByTagName('html'): found
                } else {
                    fail();
                }
            } else {
                break;
            }
        }
        if (isName(value)) {
            if (value[0] === "name" && ["window", "document"].includes(value[1])) {
                return SCRIPT_THING;
            }
            fail();
        }
        return value;
    }

    let result = choice();
    if (at !== tokens.length) {
        fail();
    }
    return result;
}

/** A chapter page's data ({comic, chapter, picture}); null when the page has none. Throws when it does not read. */
function acqqPage(html) {
    let data = /\bDATA\s*=\s*'([A-Za-z0-9+/=]+)'/.exec(html || "");
    if (!data) {
        return null;
    }
    let nonces = [];
    for (let found of (html || "").matchAll(/window\[([^\]\n]{1,80})\]\s*=\s*([^\n]{1,4000}?);?[ \t]*(?:\r?\n|<\/script>)/g)) {
        try {
            if (scriptValue(found[1]) === "nonce") {
                nonces.push(String(scriptValue(found[2])));
            }
        } catch (error) {
            // a line that is not the nonce
        }
    }
    for (let nonce of nonces.reverse()) {  // the page's script reads the last one written
        let text = data[1];
        for (let part of (nonce.match(/\d+[a-zA-Z]+/g) || []).reverse()) {
            let at = parseInt(part, 10) & 255;
            text = text.slice(0, at) + text.slice(at + part.replace(/\d+/g, "").length);
        }
        try {
            let page = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(base64ToBytes(text + "=".repeat((4 - text.length % 4) % 4))));
            if (page && Array.isArray(page.picture)) {
                return page;
            }
        } catch (error) {
            // the decoy's nonce: the next one
        }
    }
    // The data is there and did not read: an error, not a chapter made of the page's own pictures.
    throw new Error("the chapter page's image list could not be read");
}

/** The chapter's images in order. A chapter the site sells holds only its "read it in the app" picture. */
function acqqImages(page) {
    let chapter = page.chapter && typeof page.chapter === "object" ? page.chapter : {};
    let images = (page.picture || []).map(p => (p && typeof p.url === "string" && p.url.startsWith("http") ? p.url : "")).filter(u => u);
    if (chapter.canRead === false || (String(chapter.vipStatus) === "2" && images.length <= 1)) {
        throw new Error("the site sells this chapter: it reads only in the site's app");
    }
    return Array.from(new Set(images));
}

// -- chapter text -----------------------------------------------------------------------------------

function score(node) {
    let length = flatLength(node);
    if (length < 80) {
        return 0;
    }
    let linkText = 0;
    for (let a of node.querySelectorAll("a")) {
        linkText += flatLength(a);
    }
    let density = linkText / Math.max(1, length);
    let paragraphs = 0;
    let direct = 0;
    for (let child of node.childNodes) {
        if (child.nodeName === "P") {
            paragraphs += 1;
        } else if (child.nodeName === "BR") {
            paragraphs += 0.5;
        } else if (child.nodeType === 3) {
            direct += child.nodeValue.trim().length;
        }
    }
    let hint = hintOf(node);
    let value = length * Math.pow(1 - density, 2) + paragraphs * 40;
    if (GOOD_BLOCKS.test(hint)) {
        value *= 1.5;
    }
    if (BAD_BLOCKS.test(hint)) {
        value *= 0.2;
    }
    return value + direct * 0.5;
}

function words(text) {
    return String(text || "").toLowerCase().replace(/[^\p{L}\p{N}]+/gu, "");
}

/** One paragraph per line. */
function plain(node) {
    let clone = node.cloneNode(true);
    clone.querySelectorAll("br").forEach(br => br.replaceWith("\n"));
    clone.querySelectorAll("p, div, li, h1, h2, h3, h4, blockquote, pre, tr, hr").forEach(block => {
        block.insertAdjacentText("beforebegin", "\n");
        block.insertAdjacentText("afterend", "\n");
    });
    return clone.textContent.split("\n").map(line => line.replace(/\s+/g, " ").trim()).filter(line => line).join("\n");
}

/** [content HTML, plain text] of the chapter's main text block. */
function extractContent(doc, url, title) {
    doc.querySelectorAll("script, style, noscript, iframe, form, button, nav, footer, header, aside, svg, select, " +
        "input, textarea, ins").forEach(node => node.remove());
    for (let node of Array.from(doc.querySelectorAll("*"))) {
        if (!node.isConnected) {
            continue;
        }
        let hint = hintOf(node);
        let style = (node.getAttribute("style") || "").replace(/ /g, "").toLowerCase();
        if ((BAD_BLOCKS.test(hint) && !GOOD_BLOCKS.test(hint)) || style.includes("display:none")) {
            if (node !== doc.body && node !== doc.documentElement) {
                node.remove();
            }
        }
    }
    let best = null;
    let bestScore = 0;
    for (let node of doc.querySelectorAll("div, article, section, td, main, pre")) {
        let value = score(node);
        if (value > bestScore) {
            best = node;
            bestScore = value;
        }
    }
    best = best || doc.body || doc.documentElement;
    for (let anchor of Array.from(best.querySelectorAll("a"))) {
        let text = textOf(anchor);
        if (NEXT_WORDS.test(text) || /(previous|prev|上一章|이전|前へ|index|table of contents|目录|목록)/i.test(text)) {
            anchor.remove();
        }
    }
    for (let image of Array.from(best.querySelectorAll("img"))) {
        let source = image.getAttribute("data-src") || image.getAttribute("data-original")
            || image.getAttribute("data-lazy-src") || image.getAttribute("src");
        source = source ? cleanUrl(source, url) : "";
        for (let attribute of Array.from(image.attributes)) {
            image.removeAttribute(attribute.name);
        }
        if (source) {
            image.setAttribute("src", source);
        } else {
            image.remove();
        }
    }
    for (let node of best.querySelectorAll("*")) {
        for (let attribute of Array.from(node.attributes)) {
            if (!["src", "href", "alt"].includes(attribute.name)) {
                node.removeAttribute(attribute.name);
            }
        }
    }
    let heading = best.querySelector("h1, h2, h3");
    if (heading && title && words(textOf(heading)) === words(title)) {
        heading.remove();
    }
    return [best.innerHTML.trim(), plain(best)];
}

const SKIP_IMAGES = new RegExp(
    "(logo|icon|avatar|banner|sprite|loading|spinner|blank|pixel|emoji|button|ads?[-_/]|" +
    "advert|placeholder|thumb[-_]?nav|\\.svg|\\.gif$)", "i");

/** A manga page's own images (not logos, icons or ads), in page order. */
function pageImages(doc, base) {
    let out = [];
    for (let image of doc.querySelectorAll("img")) {
        let source = (image.getAttribute("data-src") || image.getAttribute("data-original") || image.getAttribute("data-lazy-src")
            || image.getAttribute("data-url") || image.getAttribute("src") || "").trim();
        if (!source || source.startsWith("data:") || SKIP_IMAGES.test(source)) {
            continue;
        }
        let hint = hintOf(image) + " " + (image.getAttribute("alt") || "");
        if (/(logo|icon|avatar|ads?\b|banner)/i.test(hint)) {
            continue;
        }
        let width = /^\d+/.exec(String(image.getAttribute("width") || ""));
        if (width && parseInt(width[0], 10) < 150) {
            continue;
        }
        let blocked = false;
        for (let parent = image.parentElement; parent; parent = parent.parentElement) {
            let parentHint = hintOf(parent);
            if (BAD_BLOCKS.test(parentHint) && !GOOD_BLOCKS.test(parentHint)) {
                blocked = true;
                break;
            }
        }
        if (blocked) {
            continue;
        }
        let url = cleanUrl(source, base);
        if (url && !out.includes(url)) {
            out.push(url);
        }
    }
    let listed = dataImages(doc, base);
    return listed.length > out.length ? listed : out;
}

/** A chapter's images listed in the page's own data (Next.js __NEXT_DATA__, initialChapter.images or
 *  .pages): mangak's pages show a few as <img> and load the rest from that list. */
function dataImages(doc, base) {
    let script = doc.querySelector("script#__NEXT_DATA__");
    let props;
    try {
        props = script ? JSON.parse(script.textContent).props.pageProps : null;
    } catch (e) {
        props = null;
    }
    let chapter = props && (props.initialChapter || props.chapter);
    if (!chapter || typeof chapter !== "object") {
        return [];
    }
    let images = chapter.images || (chapter.pages || []).map(page => page && page.url);
    let out = [];
    for (let image of images || []) {
        let url = typeof image === "string" ? cleanUrl(image, base) : "";
        if (url && !out.includes(url)) {
            out.push(url);
        }
    }
    return out;
}

/** The other pages of a chapter shown one image per page: its page picker, or ".../c147/2.html" links. */
function chapterPages(doc, base) {
    let path = pathOf(base);
    let folder = path.endsWith("/") ? path : path.slice(0, path.lastIndexOf("/") + 1);
    let found = [];
    for (let option of doc.querySelectorAll("select option[value]")) {
        let url = cleanUrl(option.getAttribute("value") || "", base);
        if (url && pathOf(url).startsWith(folder) && !found.includes(url)) {
            found.push(url);
        }
    }
    if (found.length < 2) {
        found = [];
        for (let anchor of doc.querySelectorAll("a[href]")) {
            let url = cleanUrl(anchor.getAttribute("href"), base);
            let urlPath = url ? pathOf(url) : "";
            if (urlPath.startsWith(folder) && /^\d{1,3}(\.html?)?$/.test(urlPath.slice(folder.length)) && !found.includes(url)) {
                found.push(url);
            }
        }
        found.sort((a, b) => parseInt(/(\d+)(\.html?)?$/.exec(pathOf(a))[1], 10) - parseInt(/(\d+)(\.html?)?$/.exec(pathOf(b))[1], 10));
    }
    return found.filter(u => trimSlash(u) !== trimSlash(base));
}

/** A chapter of images as HTML, or null for a chapter of text. */
async function mangaChapter(doc, final) {
    let text = plain(doc.body || doc.documentElement).replace(/\s+/g, "").length;
    let images = pageImages(doc, final);
    let pages = chapterPages(doc, final);
    if (!images.length || (!pages.length && text > 3000 && images.length < 3)) {
        return null;
    }
    if (pages.length && images.length <= 3) {
        let found = await pool(pages.slice(0, MAX_MANGA_PAGES), 8, async url => {
            let read = await page(url, final);
            return pageImages(read.doc, read.url).slice(0, 3);
        });
        for (let more of found) {
            for (let image of more || []) {
                if (!images.includes(image)) {
                    images.push(image);
                }
            }
        }
    } else if (images.length < 3) {
        return null;
    }
    return images.map(image => "<p><img src=\"" + image.replace(/"/g, "&quot;") + "\" alt=\"\"/></p>").join("");
}

/**
 * The chapter's own page built from an Inertia app's page data, or null. bookkor draws its chapter text
 * scrambled (each syllable swapped for a random one) and its script shows the real text from the page
 * data (props.episode.body.html).
 */
function appDataChapter(doc) {
    let props = appPage(doc).props || {};
    let episode = props && typeof props === "object" ? props.episode || props.chapter : null;
    let body = episode && typeof episode === "object" ? episode.body : null;
    let markup = body && typeof body === "object" ? body.html : null;
    if (typeof markup !== "string" || markup.length < 20) {
        return null;
    }
    let built = parse("<html><head><title></title></head><body><article>" + markup + "</article></body></html>");
    built.title = String(episode.title || "");
    return built;
}

/** The desktop's scrambled_hangul check. Short text needs more evidence to classify. */
function scrambledHangul(text) {
    let syllables = 0;
    let finals = 0;
    for (let character of text) {
        let code = character.charCodeAt(0) - 0xAC00;
        if (code >= 0 && code < 11172) {
            syllables++;
            if (code % 28) finals++;
        }
    }
    return syllables >= 200 && finals / syllables > 0.8;
}

function listedComicPages(doc, base) {
    if (chapterPages(doc, base).length) return [];
    const list = /(?:^|[-_])(?:reader|chapter|manga|comic|webtoon)[-_](?:pages|images)(?:$|[-_])/i;
    const transformed = /scrambl|encrypt|decrypt|descrambl|drm|tiles?|transform|clip-path|filter:/i;
    const attributes = node => Array.from(node.attributes, attr => attr.name + " " + attr.value).join(" ");
    for (const block of doc.querySelectorAll("div[id],div[class],main,section,article,ul")) {
        if (![block.id, ...block.classList].some(token => list.test(token))) continue;
        if (block.querySelector("canvas,iframe") || transformed.test(attributes(block))) continue;
        const nodes = Array.from(block.querySelectorAll("img"));
        const declared = block.getAttribute("data-page-count") || block.getAttribute("data-total-pages") || "";
        if (/^\d+$/.test(declared) && Number(declared) !== nodes.length) continue;
        if (nodes.length < 2 || nodes.some(image => transformed.test(attributes(image)))) continue;
        const links = nodes.map(image => {
            const source = ["data-src", "data-original", "data-lazy-src", "data-url", "src"]
                .map(key => image.getAttribute(key)).find(value => value && value.trim());
            return source ? cleanUrl(source.trim(), base) : "";
        });
        if (links.every(link => link && /\.(?:avif|gif|jpe?g|png|webp)$/i.test(pathOf(link)) && !SKIP_IMAGES.test(link))) return links;
    }
    return [];
}

async function bkrBook(active) {
    const read = () => {
            const base = decodeURIComponent(location.pathname).replace(/\/+$/, '') + '/';
            const rows = new Map();
            const links = document.querySelectorAll('a.ep-a[href]');
            for (const a of links.length ? links : document.querySelectorAll('a[href*="-ep-"]')) {
                let path;
                try { path = decodeURIComponent(a.pathname); } catch { continue; }
                if (a.origin !== location.origin || !path.startsWith(base)) continue;
                const slug = path.slice(base.length).replace(/\/$/, '');
                if (!/^\d+-ep-[\w-]+$/.test(slug) || rows.has(slug)) continue;
                const name = a.textContent.replace(/\s+/g, ' ').replace(/\d{4}-\d\d-\d\d.*$/, '').trim();
                const num = Number(name.match(/^(\d+)\s*화/)?.[1]);
                rows.set(slug, {url:a.origin+a.pathname+a.search, name:name || (num ? num+'화' : slug),
                                num:num || null, isVIP:false, isPaid:false});
            }
            const expected = Number(appPage(document).props?.episodesTotal) || 0;
            const section = document.querySelector('section:has(ul.ep-chunk), section:has(a.ep-a)');
            const total = (section || document.body).textContent.match(/총\s*([\d,]+)\s*화/);
            const title = document.querySelector('h1')?.innerText.trim() ||
                document.querySelector('meta[property="og:title"]')?.content || document.title;
            const cover = Array.from(document.images).find(i => i.alt.trim() === title &&
                i.src.includes('/storage/') && !i.src.includes('/storage/banners/'));
            return {bookname:title, coverUrl:cover?.src || '',
                    author:document.querySelector('meta[name="author"]')?.content ||
                        document.querySelector('h1')?.parentElement.nextElementSibling
                            ?.querySelector('span:not(.border)')?.textContent.trim() || 'Unknown',
                    total:expected || (total ? Number(total[1].replace(/,/g,'')) : 0), chapters:[...rows.values()]};
        };
    const more = skip => {
            for (const el of document.querySelectorAll('button,a,[role="button"],span,div')) {
                if (el.children.length && !el.matches('button,a,[role="button"]')) continue;
                const label = el.textContent.replace(/\s+/g,' ').trim().match(/(이전|다음) 회차 더 보기/)?.[0];
                if (!label || skip.includes(label) || !el.getClientRects().length ||
                    el.closest(':disabled,[aria-disabled="true"]')) continue;
                const link = el.closest('a');
                if (link) link.addEventListener('click', e => e.preventDefault(), {once:true});
                el.click();
                return label;
            }
            return '';
        };
    let attemptedPicture = "", refreshedPicture = 0, matchedPicture = false;
    for (let attempt = 0; attempt < 120 && active(); attempt++) {
        if (read().chapters.length) break;
        const root = document.querySelector("[data-bk-puzzle]") || document.querySelector('main[role="status"]');
        const image = root?.querySelector("[data-bk-puzzle-tap] img, #im");
        if (image?.src?.startsWith("data:image/") && image.src !== attemptedPicture) {
            attemptedPicture = image.src;
            try {
                const answer = await bkrSymbolAnswer(root);
                if (answer && bkrSubmitSymbols(root, answer)) matchedPicture = true;
                else if (refreshedPicture < 3) {
                    const refresh = [...root.querySelectorAll("button")].find(button =>
                        /\uC0C8 \uADF8\uB9BC|New picture/i.test(button.textContent || ""));
                    if (refresh) { refresh.click(); refreshedPicture++; }
                }
            } catch (error) { /* Leave a changed picture for the next pass. */ }
        }
        await new Promise(resolve => setTimeout(resolve, 250));
    }
    if (!read().chapters.length && (
        /\uC790\uB3D9\s*\uC218\uC9D1\s*\uD504\uB85C\uADF8\uB7A8\uC778\uC9C0\s*\uD655\uC778/.test(document.body?.innerText || "") ||
        document.querySelector("[data-bk-puzzle]")
    )) return failure("Reader verification is required before the episode list is available.");
    const rows = new Map();
    let data = read();
    let stalls = 0;
    for (let pass = 0; pass < 300 && active(); pass++) {
        for (const c of data.chapters) rows.set(c.url, c);
        if (data.total && rows.size >= data.total) break;
        if (!more([]) && rows.size && !data.total) break;
        // A click before hydration or a failed expansion can leave the same
        // button on screen. Allow another click after the page settles.
        const before = rows.size;
        for (let i = 0; i < 40 && active(); i++) {
            await new Promise(resolve => setTimeout(resolve, 250));
            data = read();
            for (const c of data.chapters) rows.set(c.url, c);
            if (rows.size > before) break;
        }
        stalls = rows.size > before ? 0 : stalls + 1;
        if (stalls >= 2) break;
    }
    const chapters = data.chapters.length === rows.size ? data.chapters : [...rows.values()];
    if (!chapters.length || (data.total && chapters.length < data.total))
        return failure("BKR: incomplete episode list (" + chapters.length + "/" + data.total + ")");
    const nums = chapters.map(c => c.num).filter(Boolean);
    if (nums.length > 1 && nums[0] > nums[nums.length - 1]) chapters.reverse();
    const bookUrl = location.href;
    return {api:GEN_API, engine:"generic", ruleName:"BKR", bookUrl, pageUrl:bookUrl,
        bookname:data.bookname, author:data.author, language:"ko", coverUrl:data.coverUrl || null,
        chapterCount:chapters.length, chapters:chapters.map((c, i) => ({...c, bookUrl, number:i+1})),
        warnings:matchedPicture ? ["Reader picture check cleared in the hidden page."] : []};
}

// Runs inside the native WebView. The initial HTML can contain a placeholder
// even after DOMContentLoaded. Wait for two matching, readable snapshots.
function bkrPuzzleDisplacement(image) {
    const {width, height, data} = image;
    if (width < 200 || width > 1200 || height < 100 || height > 800) return null;
    const bright = new Uint8Array(width * height);
    const dark = new Uint8Array(width * height);
    for (let i = 0; i < width * height; i++) {
        const r = data[i * 4], g = data[i * 4 + 1], b = data[i * 4 + 2];
        bright[i] = +(Math.min(r, g, b) > 175 && Math.max(r, g, b) - Math.min(r, g, b) < 65);
        dark[i] = +(r < 58 && g < 58 && b < 67 && Math.max(r, g, b) - Math.min(r, g, b) < 40);
    }
    const seen = new Uint8Array(width * height);
    const contours = [];
    for (let y = 4; y < height - 4; y++) for (let x = 4; x < width - 4; x++) {
        const start = y * width + x;
        if (!bright[start] || seen[start]) continue;
        const queue = [start];
        seen[start] = 1;
        let left = x, right = x, top = y, bottom = y;
        for (let cursor = 0; cursor < queue.length; cursor++) {
            const at = queue[cursor], cx = at % width, cy = (at / width) | 0;
            left = Math.min(left, cx); right = Math.max(right, cx);
            top = Math.min(top, cy); bottom = Math.max(bottom, cy);
            for (let dy = -1; dy <= 1; dy++) for (let dx = -1; dx <= 1; dx++) {
                const nx = cx + dx, ny = cy + dy;
                if (nx < 4 || nx >= width - 4 || ny < 4 || ny >= height - 4) continue;
                const next = ny * width + nx;
                if (bright[next] && !seen[next]) { seen[next] = 1; queue.push(next); }
            }
        }
        if (queue.length < 150 || right - left + 1 < 25 || right - left + 1 > 100 ||
            bottom - top + 1 < 25 || bottom - top + 1 > 100) continue;
        let filled = 0, area = 0;
        for (let iy = top + 4; iy < bottom - 3; iy++) for (let ix = left + 4; ix < right - 3; ix++) {
            filled += dark[iy * width + ix]; area++;
        }
        contours.push({left, right, top, bottom, fraction: filled / Math.max(1, area)});
    }
    const pairs = [];
    for (let i = 0; i < contours.length; i++) for (let j = i + 1; j < contours.length; j++) {
        const a = contours[i], b = contours[j];
        if (Math.abs((a.right - a.left) - (b.right - b.left)) > 5 ||
            Math.abs(a.top - b.top) > 5 || Math.abs(a.bottom - b.bottom) > 5) continue;
        const piece = a.fraction < b.fraction ? a : b, hole = a.fraction < b.fraction ? b : a;
        if (piece.fraction < .2 && hole.fraction > piece.fraction + .25)
            pairs.push(Math.round((hole.left + hole.right - piece.left - piece.right) / 2));
    }
    return pairs.length === 1 ? pairs[0] : null;
}

function bkrSubmitSymbols(root, answer) {
    if (answer.kind === "grid") {
        const cells = [...root.querySelectorAll('button[aria-label^="\uCE78"], .c')];
        const rows = Math.round(answer.height / (answer.width / 3));
        if (cells.length !== rows * 3) return false;
        for (const [x,y] of answer.points)
            cells[Math.min(rows-1,Math.floor(y*rows/answer.height))*3+
                Math.min(2,Math.floor(x*3/answer.width))].click();
        const confirm = root.querySelector("#ok") || [...root.querySelectorAll("button")]
            .find(button => /\uD655\uC778/.test(button.textContent || ""));
        if (!confirm) return false;
        confirm.click();
    } else {
        const tap = root.querySelector("[data-bk-puzzle-tap], #bx");
        if (!tap) return false;
        const box = tap.getBoundingClientRect();
        for (const [x,y] of answer.points) {
            const clientX = box.left+x*box.width/answer.width;
            const clientY = box.top+y*box.height/answer.height;
            for (const type of ["pointerdown","pointerup","click"])
                tap.dispatchEvent(new PointerEvent(type,{bubbles:true,cancelable:true,
                    pointerType:"touch",clientX,clientY}));
        }
    }
    return true;
}

async function bkrSymbolAnswer(root) {
    const bridge = window.__npiaSymbolVision;
    if (typeof bridge !== "function") return null;
    const names = ["book", "car", "cat", "cup", "fish", "flower", "house", "key", "moon", "star", "tree", "umbrella"];
    const aliases = {
        book:["book","books","\uCC45"], car:["car","cars","\uC790\uB3D9\uCC28"],
        cat:["cat","cats","\uACE0\uC591\uC774"], cup:["cup","cups","\uCEF5"],
        fish:["fish","\uBB3C\uACE0\uAE30"], flower:["flower","flowers","\uAF43"],
        house:["house","houses","\uC9D1"], key:["key","keys","\uC5F4\uC1E0"],
        moon:["moon","moons","\uB2EC"], star:["star","stars","\uBCC4"],
        tree:["tree","trees","\uB098\uBB34"], umbrella:["umbrella","umbrellas","\uC6B0\uC0B0"]
    };
    const identify = token => {
        token = token.toLowerCase();
        return names.find(name => aliases[name].some(word => token === word ||
            /[\uAC00-\uD7A3]/.test(word) && token.startsWith(word))) || null;
    };
    const question = root.querySelector("[data-bk-puzzle-q], #q, p")?.textContent || "";
    const tokens = part => (part.match(/[A-Za-z]+|[\uAC00-\uD7A3]+/g) || []).map(identify).filter(Boolean);
    const parts = question.split(/\s*(?:\u2192|->|\u27A1)\s*/);
    let kind, wanted;
    if (parts.length > 1) {
        const choices = parts.map((part, i) => {
            const found = tokens(part);
            return i === 0 ? found.at(-1) : found[0];
        });
        if (choices.length < 2 || choices.length > 5 || choices.some(item => !item)) return null;
        kind = "order"; wanted = choices;
    } else if (/\uCE78|squares?|tiles?|cells?/i.test(question)) {
        const choices = tokens(question);
        if (choices.length !== 1) return null;
        kind = "grid"; wanted = choices;
    } else return null;
    const image = root.querySelector("[data-bk-puzzle-tap] img, #im");
    if (!image?.src?.startsWith("data:image/")) return null;
    await image.decode();
    const sourceWidth = image.naturalWidth, sourceHeight = image.naturalHeight;
    if (sourceWidth < 100 || sourceHeight < 100 || sourceWidth > 1600 || sourceHeight > 1600) return null;
    const width = kind === "order" ? 480 : sourceWidth;
    const height = kind === "order" ? Math.max(1, Math.round(sourceHeight * width / sourceWidth)) : sourceHeight;
    const canvas = document.createElement("canvas");
    canvas.width = width; canvas.height = height;
    const context = canvas.getContext("2d", {willReadFrequently:true});
    context.drawImage(image, 0, 0, width, height);
    const rgba = context.getImageData(0, 0, width, height).data;
    let regions = [];
    if (kind === "grid") {
        const columns = 3, rows = Math.round(height / (width / columns));
        if (rows < 2 || rows > 3) return null;
        for (let row = 0; row < rows; row++) for (let col = 0; col < columns; col++)
            regions.push([(col + .5) * width / columns, (row + .5) * height / rows,
                .8 * Math.min(width / columns, height / rows)]);
    } else {
        let mask = new Uint8Array(width * height);
        for (let i = 0; i < mask.length; i++) {
            const at = i * 4, r = rgba[at], g = rgba[at+1], b = rgba[at+2];
            mask[i] = Math.min(r,g,b) < 112 || Math.max(r,g,b) - Math.min(r,g,b) > 85 ? 1 : 0;
        }
        const morph = (input, size, dilate) => {
            const integral = new Int32Array((width+1)*(height+1));
            for (let y=0; y<height; y++) for (let x=0; x<width; x++)
                integral[(y+1)*(width+1)+x+1] = input[y*width+x] + integral[y*(width+1)+x+1]
                    + integral[(y+1)*(width+1)+x] - integral[y*(width+1)+x];
            const out = new Uint8Array(input.length), radius = Math.floor(size/2);
            for (let y=0; y<height; y++) for (let x=0; x<width; x++) {
                const left=Math.max(0,x-radius), top=Math.max(0,y-radius);
                const right=Math.min(width,x+size-radius), bottom=Math.min(height,y+size-radius);
                const sum=integral[bottom*(width+1)+right]-integral[top*(width+1)+right]
                    -integral[bottom*(width+1)+left]+integral[top*(width+1)+left];
                out[y*width+x] = dilate ? +(sum>0) : +(sum===(right-left)*(bottom-top));
            }
            return out;
        };
        mask=morph(morph(mask,2,false),2,true);
        mask=morph(morph(mask,7,true),7,false);
        const seen=new Uint8Array(mask.length), stack=new Int32Array(mask.length);
        for (let origin=0; origin<mask.length; origin++) {
            if (!mask[origin] || seen[origin]) continue;
            let head=0,tail=1; stack[0]=origin; seen[origin]=1;
            let minX=width,minY=height,maxX=0,maxY=0,sumX=0,sumY=0,area=0;
            while (head<tail) {
                const at=stack[head++], x=at%width, y=(at/width)|0;
                area++;sumX+=x;sumY+=y;
                minX=Math.min(minX,x);maxX=Math.max(maxX,x);minY=Math.min(minY,y);maxY=Math.max(maxY,y);
                for (let dy=-1;dy<=1;dy++) for(let dx=-1;dx<=1;dx++) {
                    if (!dx&&!dy) continue;
                    const xx=x+dx,yy=y+dy;
                    if(xx<0||yy<0||xx>=width||yy>=height) continue;
                    const next=yy*width+xx;
                    if(mask[next]&&!seen[next]) {seen[next]=1;stack[tail++]=next;}
                }
            }
            const w=maxX-minX+1,h=maxY-minY+1;
            if(w>=18&&w<=110&&h>=15&&h<=110&&area>=150&&area<=6000&&
                minX>1&&minY>1&&maxX<width-2&&maxY<height-2)
                regions.push([Math.round(sumX/area),Math.round(sumY/area),
                    Math.max(80,Math.min(112,Math.round(Math.max(w,h)*1.1)))]);
        }
        if (regions.length<3||regions.length>7) return null;
    }
    const side=224,plane=side*side;
    const tensor=new Float32Array(regions.length*3*plane);
    const mean=[.48145466,.4578275,.40821073],std=[.26862954,.26130258,.27577711];
    const crop=document.createElement("canvas");crop.width=side;crop.height=side;
    const ctx=crop.getContext("2d",{willReadFrequently:true});ctx.imageSmoothingQuality="high";
    for(let region=0;region<regions.length;region++) {
        const [x,y,size]=regions[region];
        ctx.fillStyle="#000";ctx.fillRect(0,0,side,side);
        ctx.drawImage(canvas,x-size/2,y-size/2,size,size,0,0,side,side);
        const pixels=ctx.getImageData(0,0,side,side).data;
        for(let p=0;p<plane;p++) for(let channel=0;channel<3;channel++)
            tensor[region*3*plane+channel*plane+p]=(pixels[p*4+channel]/255-mean[channel])/std[channel];
    }
    const bytes=new Uint8Array(tensor.buffer);let encoded="";
    for(let i=0;i<bytes.length;i+=8192)
        encoded+=String.fromCharCode(...bytes.subarray(i,i+8192));
    const reply=await bridge({data:btoa(encoded),count:regions.length});
    const scores=reply?.scores;
    if(!Array.isArray(scores)||scores.length!==regions.length||scores.some(row=>!Array.isArray(row)||row.length!==12))
        return null;
    let picks=[];
    if(kind==="order") {
        const columns=wanted.map(name=>names.indexOf(name));
        let best=-Infinity,bestPicks=[];
        const search=(selected,used,total)=>{
            if(selected.length===columns.length) {if(total>best){best=total;bestPicks=[...selected];}return;}
            const col=columns[selected.length];
            for(let i=0;i<regions.length;i++) if(!used.has(i)) {
                const value=scores[i][col]-.7*(Math.max(...scores[i])-scores[i][col]);
                selected.push(i);used.add(i);search(selected,used,total+value);
                selected.pop();used.delete(i);
            }
        };
        search([],new Set(),0);
        if(bestPicks.length!==wanted.length) return null;
        for(let j=0;j<bestPicks.length;j++) {
            const col=columns[j],pick=bestPicks[j];
            const adjusted=i=>scores[i][col]-.7*(Math.max(...scores[i])-scores[i][col]);
            if(adjusted(pick)-Math.max(...regions.map((_,i)=>i===pick?-Infinity:adjusted(i)))<.0002) return null;
        }
        picks=bestPicks;
    } else {
        const column=names.indexOf(wanted[0]),threshold=wanted[0]==="tree"?-.02:.003;
        picks=regions.map((_,i)=>i).filter(i=>{
            const margin=scores[i][column]-Math.max(...scores[i].filter((_,j)=>j!==column));
            return margin>threshold && (wanted[0]!=="tree" || margin>.01 || scores[i][column]>.565);
        });
        if(picks.length<1||picks.length>regions.length/2) return null;
    }
    return {kind,points:picks.map(i=>[
        Math.round(regions[i][0]*sourceWidth/width),
        Math.round(regions[i][1]*sourceHeight/height)]),width:sourceWidth,height:sourceHeight};
}

async function waitForBkrReader(url, scrambled, displacement) {
    const path = value => decodeURIComponent(new URL(value).pathname).replace(/\/+$/, "");
    const expected = path(url);
    let last = "";
    let attemptedImage = null, submitted = false, refreshed = 0, unmatchedAt = 0;
    for (let i = 0; i < 360; i++) {
        if (location.origin !== new URL(url).origin || path(location.href) !== expected) return "";
        const article = document.querySelector("article.novel-reader, .novel-reader-wrap article, .novel-reader");
        if (article) {
            const text = Array.from(article.querySelectorAll("p"), p => p.textContent).join("\n");
            if (text === last && (text.match(/[가-힣]/g) || []).length >= 50 && !scrambled(text))
                return article.outerHTML;
            last = text;
        }
        const notice = (document.body?.innerText || "").replace(/\s+/g, " ");
        if (/too many verifications in a short time|\uC9E7\uC740 \uC2DC\uAC04\uC5D0 \uD655\uC778\uC774 \uB108\uBB34 \uB9CE\uC774 \uBC18\uBCF5/i.test(notice))
            return "BKR:429";
        const puzzleRoot = document.querySelector("[data-bk-puzzle]") || document.querySelector('main[role="status"]');
        const symbolImage = puzzleRoot?.querySelector("[data-bk-puzzle-tap] img, #im");
        if (symbolImage?.src?.startsWith("data:image/")) {
            const signature = symbolImage.src;
            if (signature !== attemptedImage) { attemptedImage = signature; submitted = false; unmatchedAt = 0; }
            if (!submitted) {
                try {
                    const answer = await bkrSymbolAnswer(puzzleRoot);
                    if (answer) submitted = bkrSubmitSymbols(puzzleRoot, answer);
                } catch (error) { /* A changed check is retried when its picture changes. */ }
                if (!submitted && !unmatchedAt) unmatchedAt = Date.now();
            }
        }
        const handle = document.querySelector('button[aria-label^="\uC870\uAC01 \uBC00\uAE30"]');
        if (puzzleRoot && handle && !handle.disabled) {
            const candidates = [...puzzleRoot.querySelectorAll("img,canvas")].filter(el => {
                const box = el.getBoundingClientRect();
                return box.width >= 200 && box.height >= 100;
            });
            const signature = candidates.map(el => {
                try { return el.currentSrc || el.src || el.toDataURL?.() || el.outerHTML; }
                catch { return el.outerHTML; }
            }).join("|");
            if (signature !== attemptedImage) { attemptedImage = signature; submitted = false; unmatchedAt = 0; }
            if (!submitted && candidates.length) {
                for (const element of candidates) {
                    try {
                        const canvas = document.createElement("canvas");
                        canvas.width = element.naturalWidth || element.width;
                        canvas.height = element.naturalHeight || element.height;
                        const context = canvas.getContext("2d", {willReadFrequently:true});
                        context.drawImage(element, 0, 0);
                        const pixels = context.getImageData(0, 0, canvas.width, canvas.height);
                        const nativeMove = displacement(pixels);
                        if (nativeMove == null) continue;
                        const move = Math.round(nativeMove * element.getBoundingClientRect().width / canvas.width);
                        const before = handle.getBoundingClientRect().left;
                        let remaining = move;
                        for (let step = 0; step < 120 && Math.abs(remaining) > 1; step++) {
                            const key = remaining > 0 ? "ArrowRight" : "ArrowLeft";
                            handle.dispatchEvent(new KeyboardEvent("keydown", {key, code:key,
                                shiftKey:Math.abs(remaining) < 4, bubbles:true, cancelable:true}));
                            await new Promise(resolve => setTimeout(resolve, 25));
                            remaining = Math.round(before + move - handle.getBoundingClientRect().left);
                        }
                        if (Math.abs(remaining) <= 1) {
                            handle.dispatchEvent(new KeyboardEvent("keydown", {key:"Enter", code:"Enter", bubbles:true, cancelable:true}));
                            submitted = true;
                            break;
                        }
                    } catch (error) { /* An inaccessible image leaves the check unresolved. */ }
                }
                if (!submitted && !unmatchedAt) unmatchedAt = Date.now();
            }
        } else if (/\uC7A0\uC2DC \uD6C4 \uC0C8 \uADF8\uB9BC\uC744 \uB20C\uB7EC/.test(notice) && refreshed < 3) {
            const button = [...document.querySelectorAll("button")].find(el => /\uC0C8 \uADF8\uB9BC/.test(el.textContent || ""));
            if (button && !button.disabled) { button.click(); refreshed++; attemptedImage = null; submitted = false; }
        }
        if (unmatchedAt && !submitted && Date.now() - unmatchedAt > 2000) {
            const button = puzzleRoot?.querySelector("#nw") || [...document.querySelectorAll("button")].find(el =>
                /\uC0C8 \uADF8\uB9BC|New picture/i.test(el.textContent || ""));
            if (refreshed >= 3 || !button || button.disabled) return "BKR:puzzle";
            button.click();
            refreshed++;
            unmatchedAt = 0;
            attemptedImage = null;
            submitted = false;
        }
        await new Promise(resolve => setTimeout(resolve, 250));
    }
    // A body request can be limited even if the document itself loaded.
    if (performance.getEntriesByType("resource").some(entry =>
        entry.responseStatus === 429 && new URL(entry.name, location.href).origin === location.origin))
        return "BKR:429";
    return "";
}

async function bkrCooldown(seconds) {
    const delay = Math.min(300, Number(seconds) || 60);
    await new Promise(resolve => setTimeout(resolve, delay * 1000));
}

function isBkr(url) {
    const domain = "\u0062\u006f\u006f\u006b\u006b\u006f\u0072.com";
    const host = hostOf(url);
    return host === domain || host.endsWith("." + domain);
}

// Restrict extraction to the episode. A navigation shell can contain hundreds
// of characters of comments and recommendations while the reader is empty.
function bkrProse(doc, base, name) {
    const article = doc.querySelector("article.novel-reader, .novel-reader-wrap article, .novel-reader");
    const embedded = appDataChapter(doc);
    for (const root of [article, embedded && embedded.querySelector("article")]) {
        if (!root) continue;
        const copy = root.cloneNode(true);
        copy.querySelectorAll("section,details,nav,aside,header,footer,form,script,style,[hidden],[class*='comment'],[class*='banner'],[class*='series-card']").forEach(n => n.remove());
        for (const p of copy.querySelectorAll("p")) {
            if (/^(?:댓글을 불러오는 중|이 작품은 구글에서)/.test(p.textContent.trim())) p.remove();
        }
        const prose = Array.from(copy.querySelectorAll("p"), p => p.textContent).join("\n");
        if ((prose.match(/[가-힣]/g) || []).length < 50 || scrambledHangul(prose)) continue;
        const seen = new Set();
        for (const img of copy.querySelectorAll("img")) {
            const raw = img.getAttribute("data-src") || img.getAttribute("src");
            let src;
            try { src = new URL(raw || "", base); } catch { img.remove(); continue; }
            if (!raw || !/^https?:$/.test(src.protocol) || seen.has(src.href)) { img.remove(); continue; }
            seen.add(src.href);
            img.setAttribute("src", src.href);
        }
        const isolated = parse("<html><body><article>" + copy.innerHTML + "</article></body></html>");
        const [content, text] = extractContent(isolated, base, name);
        if (text.length >= 50) return {chapterName:name, contentHtml:content, contentText:text, imageCount:seen.size, images:[], imageReferer:base};
    }
    return null;
}

async function chapter(item, listedOnly) {
    let url = acqqChapter(asuraAddress(webtoonsDesktop(dm5Desktop(item.url || ""))));
    let name = item.fullName || item.name || "";
    if (isBkr(url) && !listedOnly) {
        // Read the live hidden page directly. A separate HTTP fetch can receive
        // scrambled text while the page itself is waiting for a picture check.
        bkrLimited.delete(url);
        bkrPuzzleUnmatched.delete(url);
        for (let attempt = 0; attempt < 2; attempt++) {
            if (attempt) await new Promise(resolve => setTimeout(resolve, 3000));
            const shown = await renderedPage(url);
            const result = shown && bkrProse(parse(shown.html), shown.url, name);
            if (result) return result;
            if (bkrLimited.has(url)) break;
        }
        return failure(bkrLimited.has(url) ? "BKR: reader verification is temporarily limited after a retry" :
            bkrPuzzleUnmatched.has(url) ? "BKR: could not match the reader picture check after a retry" :
            "BKR: missing or unreadable chapter prose");
    }
    let loaded = await load(url, item.bookUrl || location.href);
    let read = { doc: parse(loaded.html), url: loaded.url };
    if (listedOnly) {
        let images = listedComicPages(read.doc, read.url);
        if (images.length) {
            let html = images.map(image => '<p><img src="' + image.replace(/&/g, "&amp;").replace(/"/g, "&quot;") + '" alt=""/></p>').join("");
            return {chapterName: name, contentHtml: html, contentText: "", imageCount: images.length,
                    images: [], comic: true, imageReferer: read.url, imageFallback: true};
        }
        return failure("the chapter page did not list its images");
    }
    let manga = await dm5MangaChapter(loaded.html, read.url);
    if (manga == null && webtoonsTitle(read.url)) {
        let images = webtoonsImages(loaded.html, read.url);
        manga = images.length ? images.map(image => "<p><img src=\"" + image.replace(/"/g, "&quot;") + "\" alt=\"\"/></p>").join("") : null;
    }
    if (manga == null && acqqComic(read.url)) {
        let images;
        try {
            let page = acqqPage(loaded.html);
            images = page ? acqqImages(page) : [];
        } catch (error) {
            return failure(error.message);  // a chapter the site sells, or a page that did not read
        }
        manga = images.length ? images.map(image => "<p><img src=\"" + image.replace(/"/g, "&quot;") + "\" alt=\"\"/></p>").join("") : null;
    }
    if (manga == null && ASURA_HOSTS.has(hostOf(read.url))) {
        let images = asuraPages(loaded.html);
        manga = images.length ? images.map(image => "<p><img src=\"" + image.replace(/"/g, "&quot;") + "\" alt=\"\"/></p>").join("") : null;
    }
    if (manga == null) {
        manga = await mangaChapter(read.doc, read.url);
    }
    if (manga != null) {
        return { chapterName: name, contentHtml: manga, contentText: "", imageCount: 0, images: [], comic: true, imageReferer: read.url };
    }
    let [content, text] = extractContent(appDataChapter(read.doc) || read.doc, read.url, name);
    if (scrambledHangul(text)) {
        let shown = await renderedPage(url);
        if (shown) {
            read = { doc: parse(shown.html), url: shown.url };
            [content, text] = extractContent(appDataChapter(read.doc) || read.doc, read.url, name);
        }
        if (scrambledHangul(text)) throw new Error("the site returned scrambled chapter text");
    }
    let firstDoc = parse(read.doc.documentElement.outerHTML);
    // A chapter split over several pages ("下一页", "Next page"): join them.
    let final = read.url;
    let seen = new Set([final]);
    let doc = firstDoc;
    for (let i = 0; i < MAX_CHAPTER_PAGES; i++) {
        let following = nextLink(doc, final, NEXT_PAGE_WORDS);
        if (!following || seen.has(following) || shape(following) !== shape(final)) {
            break;
        }
        seen.add(following);
        let more;
        try {
            more = await page(following, url);
        } catch (e) {
            break;
        }
        final = more.url;
        doc = parse(more.doc.documentElement.outerHTML);
        let [moreContent, moreText] = extractContent(more.doc, final, name);
        content += "\n" + moreContent;
        text += "\n" + moreText;
    }
    if (text.length < 20 && !content.includes("<img")) {
        throw new Error("no chapter text found on " + url);
    }
    return { chapterName: name, contentHtml: content, contentText: text, imageCount: 0, images: [] };
}

function failure(error) {
    return { error: String((error && error.message) || error || "unknown error") };
}

window.__GEN_parseBook = async function (url, onChapters, active) {
    try {
        return JSON.stringify(await book(url || location.href, onChapters, active));
    } catch (error) {
        return JSON.stringify(failure(error));
    }
};

window.__GEN_parseChapter = async function (itemJson, listedOnly) {
    try {
        let item = typeof itemJson === "string" ? JSON.parse(itemJson) : itemJson;
        return JSON.stringify(await chapter(item || {}, listedOnly));
    } catch (error) {
        return JSON.stringify(failure(error));
    }
};

// The helpers the mobile Catalog's search (scripts/generic/catalog-app.js) shares with this engine.
window.__GEN_lib = {
    shape, cleanName, chapterNumber, readingOrder, numberedPages, findChapters, metadata, extractContent, mangakProps, mangakTags,
    repair, siteOf, hostOf, cleanUrl, textOf, parse, cleanPageTitle, parentAddresses, isChapterAddress, decode,
    CHAPTER_WORDS, unpackJs, asuraAddress, asuraPages, dm5Chapter, dm5Images, dm5Chapters, dm5Desktop, imageSize,
    webtoonsTitle, webtoonsDesktop, webtoonsSeries, webtoonsEpisodesApi, webtoonsChapters, webtoonsImages,
    acqqComic, acqqSeries, acqqChapter, acqqChapters, acqqMetadata, acqqPage, acqqImages, scriptValue
};
window.__GEN_test = window.__GEN_lib;
window.__GEN_API = GEN_API;
window.__GEN_READY = true;
} catch (error) {
    window.__GEN_LOAD_ERROR = { message: String((error && error.message) || error) };
}
})();
