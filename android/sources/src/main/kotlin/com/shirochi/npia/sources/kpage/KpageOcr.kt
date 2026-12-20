package com.shirochi.npia.sources.kpage

import com.shirochi.npia.core.LineRecognizer
import com.shirochi.npia.core.RgbImage

/**
 * OCR for kpage novels whose chapters are served as page images (prose typeset into pictures):
 * the desktop app's `kpage_ocr` reading, ported. Text pages (prose on white) become paragraphs;
 * pictures (illustrations, anything with colour or shading) stay images in their place. The page is
 * cut into lines by its ink rows and each line is read by a line recognizer (no detector model).
 */
internal object KpageOcr {
    /** A text page whose lines read this unsure is kept as a picture (it was probably not prose). */
    const val MIN_SCORE = 0.6f

    // -- page kinds ---------------------------------------------------------------------------------

    /** Paper: bright and without a tint (a cream or grey page is a picture, not paper). */
    private fun white(pixel: Int): Boolean {
        val r = (pixel shr 16) and 0xFF
        val g = (pixel shr 8) and 0xFF
        val b = pixel and 0xFF
        val low = minOf(r, g, b)
        return low >= 215 && maxOf(r, g, b) - low <= 24
    }

    /** `image` scaled to about `width` pixels across (nearest pixel: no new colours are made). */
    private fun small(image: RgbImage, width: Int = 425): RgbImage {
        val step = maxOf(1, image.width / width)
        if (step == 1) return image
        val w = (image.width + step - 1) / step
        val h = (image.height + step - 1) / step
        val out = IntArray(w * h)
        for (y in 0 until h) for (x in 0 until w) out[y * w + x] = image.pixels[(y * step) * image.width + x * step]
        return RgbImage(w, h, out)
    }

    /** (top, bottom) runs of true in `rows`. */
    fun bands(rows: BooleanArray): List<Pair<Int, Int>> {
        val out = mutableListOf<Pair<Int, Int>>()
        var start = -1
        for (y in 0..rows.size) {
            val on = y < rows.size && rows[y]
            if (on && start < 0) start = y
            else if (!on && start >= 0) { out += start to y; start = -1 }
        }
        return out
    }

    /** Ink pixels whose whole `size` x `size` square is ink: thin strokes vanish, filled areas stay. */
    private fun solidCount(ink: BooleanArray, width: Int, height: Int, size: Int): Int {
        val half = size / 2
        // Horizontal pass, then vertical, each with running counts.
        val rows = BooleanArray(ink.size)
        for (y in 0 until height) {
            var run = 0
            val counts = IntArray(width + 1)
            for (x in 0 until width) { if (ink[y * width + x]) run++; counts[x + 1] = run }
            for (x in 0 until width) {
                val from = x - half
                val to = from + size
                if (from >= 0 && to <= width) rows[y * width + x] = counts[to] - counts[from] == size
            }
        }
        var solid = 0
        for (x in 0 until width) {
            var run = 0
            val counts = IntArray(height + 1)
            for (y in 0 until height) { if (rows[y * width + x]) run++; counts[y + 1] = run }
            for (y in 0 until height) {
                val from = y - half
                val to = from + size
                if (from >= 0 && to <= height && counts[to] - counts[from] == size) solid++
            }
        }
        return solid
    }

    /**
     * True for a page of prose: dark or coloured lettering on a white background. Lettering is thin
     * strokes; anything with filled areas of colour or grey (an illustration, a comic panel, a tinted
     * background) or a drawing taller than a line of text is a picture page.
     */
    fun isTextPage(image: RgbImage): Boolean {
        val page = small(image)
        val width = page.width
        val height = page.height
        if (height < 50 || width < 50) return false
        val ink = BooleanArray(width * height) { !white(page.pixels[it]) }
        val inkCount = ink.count { it }
        if (inkCount > 0.30 * ink.size) return false
        if (inkCount == 0) return false  // a blank page: nothing to read
        // Strokes of body text are about 1% of the page width at most: wider areas are paint.
        if (solidCount(ink, width, height, maxOf(3, Math.round(width / 60f))) > 0.004 * ink.size) return false
        // Text lies in rows of letters; a drawing is a tall block of ink.
        val rows = BooleanArray(height) { y -> (0 until width).any { ink[y * width + it] } }
        return bands(rows).none { (top, bottom) -> bottom - top > 0.10 * height }
    }

    /** One line of text on a page, cropped with a margin; `text` is filled in by the recognizer. */
    class Line(val left: Int, val top: Int, val right: Int, val bottom: Int, val crop: RgbImage) {
        var text: String = ""
        var score: Float = 0f
    }

    /** The page's lines of text, top to bottom. */
    fun cutLines(image: RgbImage): List<Line> {
        val width = image.width
        val ink = BooleanArray(width * image.height) { !white(image.pixels[it]) }
        val rows = BooleanArray(image.height) { y -> (0 until width).any { ink[y * width + it] } }
        val found = bands(rows)
        val heights = found.map { it.second - it.first }.sorted()
        val typical = if (heights.isEmpty()) 0 else heights[heights.size / 2]
        val merged = mutableListOf<Pair<Int, Int>>()
        for ((top, bottom) in found) {
            // Dots, ellipses and diacritics a little apart from their line belong to it.
            if (merged.isNotEmpty() && top - merged.last().second < typical / 3.0) merged[merged.size - 1] = merged.last().first to bottom
            else merged += top to bottom
        }
        val lines = mutableListOf<Line>()
        for ((top, bottom) in merged) {
            if (bottom - top < 4) continue  // specks, rules
            var first = -1
            var last = -1
            for (x in 0 until width) {
                if ((top until bottom).any { ink[it * width + x] }) { if (first < 0) first = x; last = x }
            }
            if (first < 0) continue
            val pad = maxOf(4, (bottom - top) / 4)
            val left = maxOf(0, first - pad)
            val right = minOf(width, last + pad + 1)
            val upper = maxOf(0, top - pad)
            val lower = minOf(image.height, bottom + pad)
            lines += Line(left, upper, right, lower, image.crop(left, upper, right, lower))
        }
        return lines
    }

    // -- paragraphs ---------------------------------------------------------------------------------

    private val hangul = Regex("[가-힣]")
    /** The last syllables of a complete Korean word: particles and verb endings. */
    private val wordEnds = "의을를은는이가에와과로도만고며서다요죠네니까야지게면데듯한할된될인운른던간들".toSet()
    private val loneSyllableEnd = Regex("^[가-힣][.?!…~,\"”’'」』)\\]]")
    private const val ENDS = ".?!…~\"”’')]」』>》"
    private const val OPENERS = "\"“‘'[「『(<《"

    private fun endsSentence(text: String): Boolean = text.trimEnd().lastOrNull()?.let { it in ENDS } ?: false

    /** Two wrapped lines as one: with a space when the line broke between words (see the desktop `_join`). */
    fun join(beforeText: String, afterText: String): String {
        val before = beforeText.trimEnd()
        val after = afterText.trimStart()
        if (before.isEmpty() || after.isEmpty()) return before + after
        val last = before.split(Regex("\\s+")).last()
        if (!hangul.matches(last.last().toString()) || !hangul.matches(after.first().toString())) return "$before $after"
        // A lone syllable closing a sentence on the new line is the end of the last word ("테니" / "까.").
        if (loneSyllableEnd.containsMatchIn(after.split(Regex("\\s+")).first())) return before + after
        val syllables = hangul.findAll(last).count()
        if (syllables >= 2 && last.last() in wordEnds) return "$before $after"
        return before + after
    }

    /** A page's paragraphs; `opensParagraph` is false when its first line carries on the last page's. */
    class PageText(val paragraphs: List<String>, val opensParagraph: Boolean = true)

    /** Lines joined into paragraphs: a paragraph starts indented (or after a gap) and its last line stops short. */
    fun pageText(all: List<Line>): PageText {
        val lines = all.filter { it.text.isNotBlank() }
        if (lines.isEmpty()) return PageText(emptyList())
        val lefts = lines.map { it.left }.sorted()
        val margin = lefts[lefts.size / 4]  // the left edge most lines share (wrapped lines)
        val right = lines.maxOf { it.right }
        val height = lines.map { it.bottom - it.top }.sorted()[lines.size / 2]
        val out = mutableListOf<String>()
        var current = ""
        var previous: Line? = null
        for (line in lines) {
            val indented = line.left - margin > height * 0.35
            val gap = previous != null && line.top - previous.bottom > height * 1.2
            // A line well short of the right margin that ends a sentence ends its paragraph.
            val closed = previous != null && endsSentence(previous.text)
            val ended = closed && (right - previous!!.right > height * 1.5 || line.text.trimStart().take(1) in OPENERS.map { it.toString() })
            if (current.isNotEmpty() && (indented || gap || ended)) {
                out += current
                current = ""
            }
            current = if (current.isNotEmpty()) join(current, line.text.trim()) else line.text.trim()
            previous = line
        }
        if (current.isNotEmpty()) out += current
        val first = lines.first()
        val opens = first.left - margin > height * 0.35 || first.text.trimStart().take(1) in OPENERS.map { it.toString() }
        return PageText(out.map { it.replace(Regex("\\s{2,}"), " ") }, opens)
    }

    /** The paragraphs of consecutive text pages, a paragraph broken across two pages made whole. */
    fun joinPages(pages: List<PageText>): List<String> {
        val out = mutableListOf<String>()
        for (page in pages) {
            val items = page.paragraphs.toMutableList()
            if (out.isNotEmpty() && items.isNotEmpty() && !page.opensParagraph && !endsSentence(out.last())) {
                out[out.size - 1] = join(out.last(), items.removeAt(0))
            }
            out += items
        }
        return out
    }

    /** The text of a text page, or null for a picture page (kept as an image). */
    fun readPage(recognizer: LineRecognizer, picture: RgbImage): PageText? {
        if (!isTextPage(picture)) return null
        val lines = cutLines(picture)
        if (lines.isEmpty()) return null
        val read = recognizer.read(lines.map { it.crop })
        lines.zip(read).forEach { (line, result) -> line.text = result.text; line.score = result.score }
        val scored = lines.filter { it.text.isNotBlank() }.map { it.score }
        if (scored.isEmpty() || scored.average() < MIN_SCORE) return null
        return pageText(lines)
    }

    // -- cover page ---------------------------------------------------------------------------------

    /**
     * A fingerprint of what a page shows: the same picture saved again (another file, another
     * compression) gets the same one. Spots the cover page every episode starts with.
     */
    fun pagePrint(image: RgbImage): String {
        val cells = DoubleArray(256)
        for (cy in 0 until 16) for (cx in 0 until 16) {
            val x0 = cx * image.width / 16
            val x1 = maxOf(x0 + 1, (cx + 1) * image.width / 16)
            val y0 = cy * image.height / 16
            val y1 = maxOf(y0 + 1, (cy + 1) * image.height / 16)
            var sum = 0.0
            var count = 0
            var y = y0
            while (y < y1) {
                var x = x0
                while (x < x1) {
                    val p = image.pixels[y * image.width + x]
                    sum += 0.299 * ((p shr 16) and 0xFF) + 0.587 * ((p shr 8) and 0xFF) + 0.114 * (p and 0xFF)
                    count++
                    x += maxOf(1, (x1 - x0) / 8)
                }
                y += maxOf(1, (y1 - y0) / 8)
            }
            cells[cy * 16 + cx] = sum / maxOf(1, count)
        }
        val mean = cells.average()
        return cells.joinToString("") { if (it > mean) "1" else "0" }
    }

    fun samePrint(a: String, b: String, slack: Int = 12): Boolean =
        a.length == b.length && a.indices.count { a[it] != b[it] } <= slack

    // -- title card ---------------------------------------------------------------------------------

    private fun titleKey(text: String): String = text.replace(Regex("[^\\p{L}\\p{N}]+"), "").lowercase()

    /** Matching characters as difflib counts them (longest common block, then both sides of it). */
    private fun matches(a: String, b: String): Int {
        if (a.isEmpty() || b.isEmpty()) return 0
        var bestLength = 0
        var bestA = 0
        var bestB = 0
        val lengths = IntArray(b.length + 1)
        for (i in a.indices) {
            var previous = 0
            for (j in b.indices) {
                val saved = lengths[j + 1]
                lengths[j + 1] = if (a[i] == b[j]) previous + 1 else 0
                if (lengths[j + 1] > bestLength) { bestLength = lengths[j + 1]; bestA = i - bestLength + 1; bestB = j - bestLength + 1 }
                previous = saved
            }
        }
        if (bestLength == 0) return 0
        return bestLength + matches(a.substring(0, bestA), b.substring(0, bestB)) +
            matches(a.substring(bestA + bestLength), b.substring(bestB + bestLength))
    }

    /** True when `paragraph` is `title`, allowing for a misread character or two. */
    fun isTitle(paragraph: String, title: String): Boolean {
        val a = titleKey(paragraph)
        val b = titleKey(title)
        if (a.isEmpty() || b.isEmpty() || a.length > b.length * 1.5 + 2) return false
        return a == b || 2.0 * matches(a, b) / (a.length + b.length) >= 0.85
    }

    // An episode marker: "002", "3화", "제3화", "(3)", "#3", "EP.3", "1권 5화", "- 1권 5화".
    // A bracket OCR misses ("드루이드 3)") still counts.
    private const val MARK = "(?:ep\\.?\\s*|#\\s*)?\\(?\\s*(?:제\\s*)?\\d+\\s*(?:권|화|회|장|부|편)?\\s*\\)?"
    private const val MARKS = "$MARK(?:[\\s,·]*$MARK)*"
    private val numberLine = Regex("^[\\s\\-–—~·:]*$MARKS[\\s.]*$", RegexOption.IGNORE_CASE)
    private val numberTail = Regex("^(.*?)[\\s\\-–—~·:]*($MARKS)[\\s.]*$", RegexOption.IGNORE_CASE)

    /** True for a line that is only an episode marker ("002화", "(3)", "- 1권 5화"). */
    fun isNumberLine(text: String): Boolean = numberLine.matches(text)

    private fun titleWithNumber(text: String, titles: List<String>): Boolean {
        val match = numberTail.matchEntire(text) ?: return false
        val head = match.groupValues[1]
        return head.isNotBlank() && titles.any { isTitle(head, it) }
    }

    /**
     * The chapter's own name when the line under the title card is one ("게임이 과연 돈이 될까 (1)",
     * "프롤로그", "1. 마나소드 오프라인!"), else "": a short line that isn't speech or a sentence.
     */
    fun chapterSubtitle(text: String): String {
        val line = text.trim()
        if (line.isEmpty() || line.length > 40) return ""
        if (line[0] in "\"“‘'[「『(<《" && !isNumberLine(line)) return ""
        if (listOf(".", "?", "…", "\"", "”", "’", "'", "。", ",").any { line.endsWith(it) }) return ""
        return line
    }

    /**
     * How many of a chapter's first lines are the title card each episode starts with (0 to 4):
     * the novel's title, numbered on the same line ("나 빼고 다 뉴비 002화") or on a line of its
     * own ("SSS급 뽑기 플레이어" / "- 1권 5화"), or a bare number ("002"). A long title may be set
     * over two or three lines ("빙의한 망나니가" / "알고 보니 무림 흑막" / "2화"). Up to four lines
     * are looked at: the card runs from the line(s) naming the novel to the last of the next two that
     * is an episode marker. A title with no marker after it stays, as does the author's chapter name
     * under the card.
     */
    fun titleCard(paragraphs: List<String>, novelTitle: String, chapterTitles: List<String>): Int {
        val head = paragraphs.take(4)
        if (head.isEmpty()) return 0
        if (isNumberLine(head[0])) return 1
        val chapters = chapterTitles.filter { it.isNotBlank() }
        val named = (listOf(novelTitle) + chapters).filter { it.isNotBlank() }
        for (size in 1..3) {
            if (size > head.size) break
            val first = head.take(size).joinToString(" ")
            val numbered = chapters.any { isTitle(first, it) } || titleWithNumber(first, named)
            if (!numbered && !(novelTitle.isNotBlank() && isTitle(first, novelTitle))) continue
            var last = if (numbered) size - 1 else -1
            for (index in size..size + 1) if (index < head.size && isNumberLine(head[index])) last = index
            return last + 1
        }
        return 0
    }
}
