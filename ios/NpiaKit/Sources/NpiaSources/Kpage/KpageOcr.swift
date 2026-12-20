import Foundation
import NpiaCore

/// OCR for kpage novels whose chapters are served as page images (prose typeset into pictures):
/// the desktop app's `kpage_ocr` reading, ported. Text pages (prose on white) become paragraphs;
/// pictures (illustrations, anything with colour or shading) stay images in their place. The page is
/// cut into lines by its ink rows and each line is read by a line recognizer (no detector model).
enum KpageOcr {
    /// A text page whose lines read this unsure is kept as a picture (it was probably not prose).
    static let minScore: Float = 0.6

    // MARK: Page kinds

    /// Paper: bright and without a tint (a cream or grey page is a picture, not paper).
    private static func white(_ pixel: UInt32) -> Bool {
        let r = Int((pixel >> 16) & 0xFF)
        let g = Int((pixel >> 8) & 0xFF)
        let b = Int(pixel & 0xFF)
        let low = min(r, g, b)
        return low >= 215 && max(r, g, b) - low <= 24
    }

    /// `image` scaled to about `width` pixels across (nearest pixel: no new colours are made).
    private static func small(_ image: RgbImage, width: Int = 425) -> RgbImage {
        let step = max(1, image.width / width)
        if step == 1 { return image }
        let w = (image.width + step - 1) / step
        let h = (image.height + step - 1) / step
        var out = [UInt32](repeating: 0, count: w * h)
        for y in 0..<h {
            for x in 0..<w { out[y * w + x] = image.pixels[(y * step) * image.width + x * step] }
        }
        return RgbImage(width: w, height: h, pixels: out)
    }

    /// (top, bottom) runs of true in `rows`.
    static func bands(_ rows: [Bool]) -> [(Int, Int)] {
        var out: [(Int, Int)] = []
        var start = -1
        for y in 0...rows.count {
            let on = y < rows.count && rows[y]
            if on && start < 0 {
                start = y
            } else if !on && start >= 0 {
                out.append((start, y))
                start = -1
            }
        }
        return out
    }

    /// Ink pixels whose whole `size` x `size` square is ink: thin strokes vanish, filled areas stay.
    private static func solidCount(_ ink: [Bool], width: Int, height: Int, size: Int) -> Int {
        let half = size / 2
        // Horizontal pass, then vertical, each with running counts.
        var rows = [Bool](repeating: false, count: ink.count)
        for y in 0..<height {
            var run = 0
            var counts = [Int](repeating: 0, count: width + 1)
            for x in 0..<width {
                if ink[y * width + x] { run += 1 }
                counts[x + 1] = run
            }
            for x in 0..<width {
                let from = x - half
                let to = from + size
                if from >= 0 && to <= width { rows[y * width + x] = counts[to] - counts[from] == size }
            }
        }
        var solid = 0
        for x in 0..<width {
            var run = 0
            var counts = [Int](repeating: 0, count: height + 1)
            for y in 0..<height {
                if rows[y * width + x] { run += 1 }
                counts[y + 1] = run
            }
            for y in 0..<height {
                let from = y - half
                let to = from + size
                if from >= 0 && to <= height && counts[to] - counts[from] == size { solid += 1 }
            }
        }
        return solid
    }

    /// True for a page of prose: dark or coloured lettering on a white background. Lettering is thin
    /// strokes; anything with filled areas of colour or grey (an illustration, a comic panel, a tinted
    /// background) or a drawing taller than a line of text is a picture page.
    static func isTextPage(_ image: RgbImage) -> Bool {
        let page = small(image)
        let width = page.width
        let height = page.height
        if height < 50 || width < 50 { return false }
        let ink = page.pixels.map { !white($0) }
        let inkCount = ink.reduce(0) { $0 + ($1 ? 1 : 0) }
        if Double(inkCount) > 0.30 * Double(ink.count) { return false }
        if inkCount == 0 { return false }  // a blank page: nothing to read
        // Strokes of body text are about 1% of the page width at most: wider areas are paint.
        let size = max(3, Int((Float(width) / 60).rounded()))
        if Double(solidCount(ink, width: width, height: height, size: size)) > 0.004 * Double(ink.count) { return false }
        // Text lies in rows of letters; a drawing is a tall block of ink.
        let rows = inkRows(ink, width: width, height: height)
        return !bands(rows).contains { Double($0.1 - $0.0) > 0.10 * Double(height) }
    }

    private static func inkRows(_ ink: [Bool], width: Int, height: Int) -> [Bool] {
        (0..<height).map { (y: Int) -> Bool in
            for x in 0..<width where ink[y * width + x] { return true }
            return false
        }
    }

    /// One line of text on a page, cropped with a margin; `text` is filled in by the recognizer.
    final class Line {
        let left: Int
        let top: Int
        let right: Int
        let bottom: Int
        let crop: RgbImage
        var text = ""
        var score: Float = 0

        init(left: Int, top: Int, right: Int, bottom: Int, crop: RgbImage) {
            self.left = left
            self.top = top
            self.right = right
            self.bottom = bottom
            self.crop = crop
        }
    }

    /// The page's lines of text, top to bottom.
    static func cutLines(_ image: RgbImage) -> [Line] {
        let width = image.width
        let ink = image.pixels.map { !white($0) }
        let rows = inkRows(ink, width: width, height: image.height)
        let found = bands(rows)
        let heights = found.map { $0.1 - $0.0 }.sorted()
        let typical = heights.isEmpty ? 0 : heights[heights.count / 2]
        var merged: [(Int, Int)] = []
        for (top, bottom) in found {
            // Dots, ellipses and diacritics a little apart from their line belong to it.
            if let last = merged.last, Double(top - last.1) < Double(typical) / 3.0 {
                merged[merged.count - 1] = (last.0, bottom)
            } else {
                merged.append((top, bottom))
            }
        }
        var lines: [Line] = []
        for (top, bottom) in merged {
            if bottom - top < 4 { continue }  // specks, rules
            var first = -1
            var last = -1
            for x in 0..<width {
                var hit = false
                for y in top..<bottom where ink[y * width + x] { hit = true; break }
                if hit {
                    if first < 0 { first = x }
                    last = x
                }
            }
            if first < 0 { continue }
            let pad = max(4, (bottom - top) / 4)
            let left = max(0, first - pad)
            let right = min(width, last + pad + 1)
            let upper = max(0, top - pad)
            let lower = min(image.height, bottom + pad)
            lines.append(Line(left: left, top: upper, right: right, bottom: lower,
                              crop: image.crop(left: left, top: upper, right: right, bottom: lower)))
        }
        return lines
    }

    // MARK: Paragraphs

    /// The last syllables of a complete Korean word: particles and verb endings.
    private static let wordEnds = Set("의을를은는이가에와과로도만고며서다요죠네니까야지게면데듯한할된될인운른던간들")
    private static let loneSyllableEnd = pattern("^[가-힣][.?!…~,\"”’'」』)\\]]")
    private static let ends = Set(".?!…~\"”’')]」』>》")
    private static let openers = Set("\"“‘'[「『(<《")

    private static func pattern(_ text: String, _ options: NSRegularExpression.Options = []) -> NSRegularExpression {
        // Fixed patterns, written and checked by hand: a failure here is a typo, not a runtime condition.
        try! NSRegularExpression(pattern: text, options: options)
    }

    private static func isHangul(_ character: Character) -> Bool {
        guard character.unicodeScalars.count == 1, let scalar = character.unicodeScalars.first else { return false }
        return (0xAC00...0xD7A3).contains(scalar.value)
    }

    private static func trimmedStart(_ text: String) -> String {
        String(text.drop(while: { $0.isWhitespace }))
    }

    private static func trimmedEnd(_ text: String) -> String {
        var result = Substring(text)
        while let last = result.last, last.isWhitespace { result = result.dropLast() }
        return String(result)
    }

    private static func trimmed(_ text: String) -> String {
        trimmedEnd(trimmedStart(text))
    }

    private static func isBlank(_ text: String) -> Bool {
        text.allSatisfy { $0.isWhitespace }
    }

    private static func endsSentence(_ text: String) -> Bool {
        guard let last = trimmedEnd(text).last else { return false }
        return ends.contains(last)
    }

    private static func opens(_ text: String) -> Bool {
        guard let first = trimmedStart(text).first else { return false }
        return openers.contains(first)
    }

    private static func words(_ text: String) -> [Substring] {
        text.split(whereSeparator: { $0.isWhitespace })
    }

    /// Two wrapped lines as one: with a space when the line broke between words (see the desktop `_join`).
    static func join(_ beforeText: String, _ afterText: String) -> String {
        let before = trimmedEnd(beforeText)
        let after = trimmedStart(afterText)
        if before.isEmpty || after.isEmpty { return before + after }
        guard let last = words(before).last, let lastCharacter = last.last, let afterFirst = after.first else { return before + after }
        if !isHangul(lastCharacter) || !isHangul(afterFirst) { return before + " " + after }
        // A lone syllable closing a sentence on the new line is the end of the last word ("테니" / "까.").
        if let token = words(after).first {
            let text = String(token)
            let range = NSRange(text.startIndex..., in: text)
            if loneSyllableEnd.firstMatch(in: text, range: range) != nil { return before + after }
        }
        let syllables = last.filter { isHangul($0) }.count
        if syllables >= 2 && wordEnds.contains(lastCharacter) { return before + " " + after }
        return before + after
    }

    /// A page's paragraphs; `opensParagraph` is false when its first line carries on the last page's.
    struct PageText: Sendable, Equatable {
        var paragraphs: [String]
        var opensParagraph = true
    }

    /// Lines joined into paragraphs: a paragraph starts indented (or after a gap) and its last line stops short.
    static func pageText(_ all: [Line]) -> PageText {
        let lines = all.filter { !isBlank($0.text) }
        if lines.isEmpty { return PageText(paragraphs: []) }
        let lefts = lines.map(\.left).sorted()
        let margin = lefts[lefts.count / 4]  // the left edge most lines share (wrapped lines)
        let right = lines.map(\.right).max() ?? 0
        let height = lines.map { $0.bottom - $0.top }.sorted()[lines.count / 2]
        var out: [String] = []
        var current = ""
        var previous: Line?
        for line in lines {
            let indented = Double(line.left - margin) > Double(height) * 0.35
            let gap = previous.map { Double(line.top - $0.bottom) > Double(height) * 1.2 } ?? false
            // A line well short of the right margin that ends a sentence ends its paragraph.
            let closed = previous.map { endsSentence($0.text) } ?? false
            let ended = closed && (Double(right - (previous?.right ?? 0)) > Double(height) * 1.5 || opens(line.text))
            if !current.isEmpty && (indented || gap || ended) {
                out.append(current)
                current = ""
            }
            current = !current.isEmpty ? join(current, trimmed(line.text)) : trimmed(line.text)
            previous = line
        }
        if !current.isEmpty { out.append(current) }
        let first = lines[0]
        let opensParagraph = Double(first.left - margin) > Double(height) * 0.35 || opens(first.text)
        let spaces = pattern("\\s{2,}")
        let tidy = out.map { paragraph in
            spaces.stringByReplacingMatches(in: paragraph, range: NSRange(paragraph.startIndex..., in: paragraph), withTemplate: " ")
        }
        return PageText(paragraphs: tidy, opensParagraph: opensParagraph)
    }

    /// The paragraphs of consecutive text pages, a paragraph broken across two pages made whole.
    static func joinPages(_ pages: [PageText]) -> [String] {
        var out: [String] = []
        for page in pages {
            var items = page.paragraphs
            if let last = out.last, !items.isEmpty, !page.opensParagraph, !endsSentence(last) {
                out[out.count - 1] = join(last, items.removeFirst())
            }
            out.append(contentsOf: items)
        }
        return out
    }

    /// The text of a text page, or nil for a picture page (kept as an image).
    static func readPage(_ recognizer: any LineRecognizer, _ picture: RgbImage) throws -> PageText? {
        if !isTextPage(picture) { return nil }
        let lines = cutLines(picture)
        if lines.isEmpty { return nil }
        let read = try recognizer.read(lines.map(\.crop))
        for (line, result) in zip(lines, read) {
            line.text = result.text
            line.score = result.score
        }
        let scored = lines.filter { !isBlank($0.text) }.map { Double($0.score) }
        if scored.isEmpty || scored.reduce(0, +) / Double(scored.count) < Double(minScore) { return nil }
        return pageText(lines)
    }

    // MARK: Cover page

    /// A fingerprint of what a page shows: the same picture saved again (another file, another
    /// compression) gets the same one. Spots the cover page every episode starts with.
    static func pagePrint(_ image: RgbImage) -> String {
        var cells = [Double](repeating: 0, count: 256)
        for cy in 0..<16 {
            for cx in 0..<16 {
                let x0 = cx * image.width / 16
                let x1 = max(x0 + 1, (cx + 1) * image.width / 16)
                let y0 = cy * image.height / 16
                let y1 = max(y0 + 1, (cy + 1) * image.height / 16)
                var sum = 0.0
                var count = 0
                var y = y0
                while y < y1 {
                    var x = x0
                    while x < x1 {
                        let p = image.pixels[y * image.width + x]
                        sum += 0.299 * Double((p >> 16) & 0xFF) + 0.587 * Double((p >> 8) & 0xFF) + 0.114 * Double(p & 0xFF)
                        count += 1
                        x += max(1, (x1 - x0) / 8)
                    }
                    y += max(1, (y1 - y0) / 8)
                }
                cells[cy * 16 + cx] = sum / Double(max(1, count))
            }
        }
        let mean = cells.reduce(0, +) / Double(cells.count)
        return cells.map { $0 > mean ? "1" : "0" }.joined()
    }

    static func samePrint(_ a: String, _ b: String, slack: Int = 12) -> Bool {
        let left = Array(a)
        let right = Array(b)
        guard left.count == right.count else { return false }
        var different = 0
        for index in left.indices where left[index] != right[index] { different += 1 }
        return different <= slack
    }

    // MARK: Title card

    private static let notKey = pattern("[^\\p{L}\\p{N}]+")

    private static func titleKey(_ text: String) -> [UInt16] {
        let stripped = notKey.stringByReplacingMatches(in: text, range: NSRange(text.startIndex..., in: text), withTemplate: "")
        return Array(stripped.lowercased().utf16)
    }

    /// Matching characters as difflib counts them (longest common block, then both sides of it).
    private static func matches(_ a: [UInt16], _ b: [UInt16]) -> Int {
        if a.isEmpty || b.isEmpty { return 0 }
        var bestLength = 0
        var bestA = 0
        var bestB = 0
        var lengths = [Int](repeating: 0, count: b.count + 1)
        for i in a.indices {
            var previous = 0
            for j in b.indices {
                let saved = lengths[j + 1]
                lengths[j + 1] = a[i] == b[j] ? previous + 1 : 0
                if lengths[j + 1] > bestLength {
                    bestLength = lengths[j + 1]
                    bestA = i - bestLength + 1
                    bestB = j - bestLength + 1
                }
                previous = saved
            }
        }
        if bestLength == 0 { return 0 }
        return bestLength
            + matches(Array(a[0..<bestA]), Array(b[0..<bestB]))
            + matches(Array(a[(bestA + bestLength)...]), Array(b[(bestB + bestLength)...]))
    }

    /// True when `paragraph` is `title`, allowing for a misread character or two.
    static func isTitle(_ paragraph: String, _ title: String) -> Bool {
        let a = titleKey(paragraph)
        let b = titleKey(title)
        if a.isEmpty || b.isEmpty || Double(a.count) > Double(b.count) * 1.5 + 2 { return false }
        return a == b || 2.0 * Double(matches(a, b)) / Double(a.count + b.count) >= 0.85
    }

    // An episode marker: "002", "3화", "제3화", "(3)", "#3", "EP.3", "1권 5화", "- 1권 5화".
    // A bracket OCR misses ("드루이드 3)") still counts.
    private static let mark = "(?:ep\\.?\\s*|#\\s*)?\\(?\\s*(?:제\\s*)?[0-9]+\\s*(?:권|화|회|장|부|편)?\\s*\\)?"
    private static let marks = "\(mark)(?:[\\s,·]*\(mark))*"
    private static let numberLine = pattern("^[\\s\\-–—~·:]*\(marks)[\\s.]*$", [.caseInsensitive])
    private static let numberTail = pattern("^(.*?)[\\s\\-–—~·:]*(\(marks))[\\s.]*$", [.caseInsensitive])

    /// True for a line that is only an episode marker ("002화", "(3)", "- 1권 5화").
    static func isNumberLine(_ text: String) -> Bool {
        let whole = NSRange(text.startIndex..., in: text)
        guard let match = numberLine.firstMatch(in: text, range: whole) else { return false }
        return match.range == whole
    }

    private static func titleWithNumber(_ text: String, _ titles: [String]) -> Bool {
        let whole = NSRange(text.startIndex..., in: text)
        guard let match = numberTail.firstMatch(in: text, range: whole), match.range == whole,
              let range = Range(match.range(at: 1), in: text) else { return false }
        let head = String(text[range])
        return !isBlank(head) && titles.contains { isTitle(head, $0) }
    }

    /// The chapter's own name when the line under the title card is one ("게임이 과연 돈이 될까 (1)",
    /// "프롤로그", "1. 마나소드 오프라인!"), else "": a short line that isn't speech or a sentence.
    static func chapterSubtitle(_ text: String) -> String {
        let line = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !line.isEmpty, line.count <= 40 else { return "" }
        if let opening = line.first, "\"“‘'[「『(<《".contains(opening), !isNumberLine(line) { return "" }
        if [".", "?", "…", "\"", "”", "’", "'", "。", ","].contains(where: { line.hasSuffix($0) }) { return "" }
        return line
    }

    /// How many of a chapter's first lines are the title card each episode starts with (0 to 4):
    /// the novel's title, numbered on the same line ("나 빼고 다 뉴비 002화") or on a line of its
    /// own ("SSS급 뽑기 플레이어" / "- 1권 5화"), or a bare number ("002"). A long title may be set
    /// over two or three lines ("빙의한 망나니가" / "알고 보니 무림 흑막" / "2화"). Up to four lines
    /// are looked at: the card runs from the line(s) naming the novel to the last of the next two that
    /// is an episode marker. A title with no marker after it stays, as does the author's chapter name
    /// under the card.
    static func titleCard(_ paragraphs: [String], novelTitle: String, chapterTitles: [String]) -> Int {
        let head = Array(paragraphs.prefix(4))
        guard let opening = head.first else { return 0 }
        if isNumberLine(opening) { return 1 }
        let chapters = chapterTitles.filter { !isBlank($0) }
        let named = ([novelTitle] + chapters).filter { !isBlank($0) }
        for size in 1...3 {
            if size > head.count { break }
            let first = head.prefix(size).joined(separator: " ")
            let numbered = chapters.contains { isTitle(first, $0) } || titleWithNumber(first, named)
            if !numbered && !(!isBlank(novelTitle) && isTitle(first, novelTitle)) { continue }
            var last = numbered ? size - 1 : -1
            for index in size...(size + 1) where index < head.count && isNumberLine(head[index]) { last = index }
            return last + 1
        }
        return 0
    }
}
