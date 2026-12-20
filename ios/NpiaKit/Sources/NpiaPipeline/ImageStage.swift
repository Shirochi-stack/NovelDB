import Foundation
import NpiaCore
import NpiaImages

/// Downloads and recompresses chapter images with bounded concurrency, then points the
/// chapter HTML at the final file names.
public struct ImageStage: Sendable {
    public var http: any HTTPFetching
    public var settings: AppSettings
    public var source: SourceID
    public var logger: any JobLogging
    /// Images that started downloading while the chapters were read: waited for, then taken from it.
    var prefetch: ImagePrefetch? = nil

    public init(http: any HTTPFetching, settings: AppSettings, source: SourceID, logger: any JobLogging = NullLogger()) {
        self.http = http
        self.settings = settings
        self.source = source
        self.logger = logger
    }

    public struct Output: Sendable {
        public var chapters: [ChapterContent]
        /// Processed bytes keyed by the (possibly renamed) `ImageRef.filename`.
        public var images: [String: Data]
        public var failed: Int
    }

    public func run(
        _ chapters: [ChapterContent],
        preserveChapterSources: Bool = false,
        onChapterReady: (@Sendable (ChapterContent, [String: Data]) async throws -> Void)? = nil,
        onProgress: @escaping @Sendable (_ done: Int, _ total: Int) -> Void = { _, _ in }
    ) async throws -> Output {
        if settings.images.saveImageURLsOnly {
            return Output(chapters: chapters.map(Self.remoteOnly), images: [:], failed: 0)
        }

        // One download per file name, in reading order. A chapter read by OCR has its pages too (the
        // Folder, ZIP and CBZ outputs): they come before its pictures.
        var unique: [ImageRef] = []
        var seen = Set<String>()
        for ref in chapters.flatMap({ $0.everyImage() }) where seen.insert(ref.filename).inserted {
            unique.append(ref)
        }

        var pageOf: [String: URL] = [:]
        for chapter in chapters {
            for image in chapter.everyImage() where pageOf[image.filename] == nil { pageOf[image.filename] = chapter.ref.url }
        }
        // The desktop's label for each image's log lines: "[12] Image #3 [Chapter title]".
        var labelOf: [String: String] = [:]
        for chapter in chapters {
            let number = (chapter.ref.isNotice ? "N" : "") + String(chapter.ref.index)
            for (position, image) in chapter.everyImage().enumerated() where labelOf[image.filename] == nil {
                labelOf[image.filename] = "[\(number)] Image #\(position + 1) [\(chapter.ref.title)]"
            }
        }
        let processor = ImageProcessor(settings: settings.images)
        let workers = max(1, settings.effective(for: source).imageWorkers)
        let compressionGate = AsyncGate(limit: max(1, settings.images.compressionWorkers))
        var processed: [String: ProcessedImage] = [:]
        var panels: [String: ProcessedImage] = [:]
        var unfinished = onChapterReady == nil ? [] : seen
        let ordered = onChapterReady == nil ? [] : chapters.filter(\.ref.isNotice) + chapters.filter { !$0.ref.isNotice }
        var panelUses: [String: Int] = [:]
        if preserveChapterSources {
            for chapter in ordered {
                for name in Set(chapter.pageView().images.map(\.filename)) { panelUses[name, default: 0] += 1 }
            }
        }
        var nextChapter = 0
        var failed = 0
        var done = 0
        onProgress(0, unique.count)

        func publishReady() async throws {
            guard let onChapterReady else { return }
            while nextChapter < ordered.count {
                // The Folder/ZIP view of the chapter: its page images under the list's name (a chapter read by OCR).
                var chapter = ordered[nextChapter].pageView()
                if chapter.images.contains(where: { unfinished.contains($0.filename) }) { break }
                var names: [String] = []
                var ready: [String: ProcessedImage] = [:]
                var known = Set<String>()
                for ref in chapter.images where known.insert(ref.filename).inserted {
                    names.append(ref.filename)
                    ready[ref.filename] = preserveChapterSources ? panels[ref.filename] : processed[ref.filename]
                    if let uses = panelUses[ref.filename] {
                        if uses == 1 {
                            panels[ref.filename] = nil
                            panelUses[ref.filename] = nil
                        } else { panelUses[ref.filename] = uses - 1 }
                    }
                }
                let renamed = Self.renames(for: names, processed: ready)
                // Keep missing refs in this view so a failed panel cannot join strips across a gap.
                for index in chapter.images.indices {
                    let name = chapter.images[index].filename
                    chapter.images[index].filename = renamed[name] ?? name
                    chapter.images[index].data = nil
                }
                try await onChapterReady(chapter, Self.imageView(ready, renames: renamed))
                nextChapter += 1
            }
        }
        try await publishReady()
        try await withThrowingTaskGroup(of: (String, ProcessedImage?, ProcessedImage?).self) { group in
            var pending = Array(unique.reversed())
            for _ in 0..<workers {
                guard let ref = pending.popLast() else { break }
                let page = pageOf[ref.filename]
                let label = labelOf[ref.filename] ?? ref.filename
                group.addTask {
                    let (image, raw) = try await self.fetch(ref, page: page, label: label, processor: processor, gate: compressionGate,
                                                            preserveSource: preserveChapterSources)
                    return (ref.filename, image, raw)
                }
            }
            while let (name, image, raw) = try await group.next() {
                if let image { processed[name] = image } else { failed += 1 }
                if let raw { panels[name] = raw }
                unfinished.remove(name)
                done += 1
                onProgress(done, unique.count)
                if let ref = pending.popLast() {
                    let page = pageOf[ref.filename]
                    let label = labelOf[ref.filename] ?? ref.filename
                    group.addTask {
                        let (image, raw) = try await self.fetch(ref, page: page, label: label, processor: processor, gate: compressionGate,
                                                                preserveSource: preserveChapterSources)
                        return (ref.filename, image, raw)
                    }
                }
                try await publishReady()
            }
        }

        let renames = Self.renames(for: unique.map(\.filename), processed: processed)
        let rewritten = chapters.map { Self.apply(renames, to: $0, keeping: processed) }
        return Output(chapters: rewritten, images: Self.imageView(processed, renames: renames), failed: failed)
    }

    private static func imageView(_ processed: [String: ProcessedImage], renames: [String: String]) -> [String: Data] {
        var images: [String: Data] = [:]
        images.reserveCapacity(processed.count)
        for (name, image) in processed {
            images[renames[name] ?? name] = image.data
        }
        return images
    }

    /// `page`: the chapter's address, sent as the Referer when the image server refuses a request without one (fanfox).
    /// One log line per image, as the desktop writes them: "✓ label: size [speed]" when it arrived,
    /// "✗ label: reason" (with its address) when it did not, "⚙" when compression made it smaller.
    private func fetch(_ ref: ImageRef, page: URL?, label: String, processor: ImageProcessor, gate: AsyncGate,
                       preserveSource: Bool) async throws -> (ProcessedImage?, ProcessedImage?) {
        try Task.checkCancellation()
        let data: Data
        var held = ref.data
        if held == nil, let early = prefetch { held = await early.take(ref.filename) }
        if let bytes = held {
            // Bytes that came with the chapter, or that were downloaded while the chapters were read: no
            // request, no speed. An image downloaded early has its line (with its speed) from when it arrived.
            if prefetch?.brought(ref.filename) != true {
                logger.log(.debug, "  ✓ \(label): \(Self.formatSize(bytes.count))")
            }
            data = bytes
        } else {
            let started = Date()
            do {
                var response = try await http.get(ref.url)
                if response.status == 401 || response.status == 403, let page {
                    response = try await http.get(ref.url, headers: ["Referer": page.absoluteString])
                }
                guard (200..<300).contains(response.status), !response.body.isEmpty else {
                    logger.log(.warning, "  ✗ \(label): HTTP \(response.status): \(ref.url.absoluteString)")
                    return (nil, nil)
                }
                let seconds = max(Date().timeIntervalSince(started), 0.001)
                let speed = Self.formatSize(Int(Double(response.body.count) / seconds))
                logger.log(.debug, "  ✓ \(label): \(Self.formatSize(response.body.count)) [\(speed)/s]")
                data = response.body
            } catch is CancellationError {
                throw CancellationError()
            } catch {
                logger.log(.warning, "  ✗ \(label): \(error.localizedDescription): \(ref.url.absoluteString)")
                return (nil, nil)
            }
        }
        await gate.acquire()
        let result = Task.isCancelled ? nil : ((try? processor.process(data)) ?? ProcessedImage(data: data, fileExtension: ImageProcessor.sniffExtension(data)))
        await gate.release()
        try Task.checkCancellation()
        if let result, result.data.count < data.count {
            let saved = (1 - Double(result.data.count) / Double(data.count)) * 100
            logger.log(.debug, "  ⚙ \(label): \(Self.formatSize(data.count)) → \(Self.formatSize(result.data.count)) (\(String(format: "%.0f", saved))% saved)")
        }
        let raw = preserveSource ? ProcessedImage(data: data, fileExtension: ImageProcessor.sniffExtension(data)) : nil
        return (result, raw)
    }

    /// A byte count as the desktop log writes it: "512 B", "19.5 KB", "1.20 MB".
    static func formatSize(_ bytes: Int) -> String {
        if bytes < 1024 { return "\(bytes) B" }
        if bytes < 1024 * 1024 { return String(format: "%.1f KB", Double(bytes) / 1024) }
        return String(format: "%.2f MB", Double(bytes) / (1024 * 1024))
    }

    /// Old name -> new name for every image whose extension changed. Collisions get a
    /// numeric suffix so two sources never overwrite each other.
    static func renames(for names: [String], processed: [String: ProcessedImage]) -> [String: String] {
        var taken = Set(names)
        var renames: [String: String] = [:]
        for name in names {
            guard let image = processed[name], image.fileExtension != "bin" else { continue }
            let currentExtension = (name as NSString).pathExtension.lowercased()
            let same = currentExtension == image.fileExtension || (currentExtension == "jpeg" && image.fileExtension == "jpg")
            guard !same else { continue }
            var candidate = ImageReferences.renamed(name, toExtension: image.fileExtension)
            var counter = 2
            while taken.contains(candidate) {
                let stem = (ImageReferences.renamed(name, toExtension: "x") as NSString).deletingPathExtension
                candidate = "\(stem)_\(counter).\(image.fileExtension)"
                counter += 1
            }
            taken.insert(candidate)
            renames[name] = candidate
        }
        return renames
    }

    /// Renames refs and HTML references; drops refs whose download failed.
    static func apply(_ renames: [String: String], to chapter: ChapterContent, keeping processed: [String: ProcessedImage]) -> ChapterContent {
        var chapter = chapter
        var local: [String: String] = [:]
        for ref in chapter.images {
            if let new = renames[ref.filename] { local[ref.filename] = new }
        }
        if !local.isEmpty {
            chapter.html = ImageReferences.rewrite(chapter.html, renames: local)
        }
        let renamedRefs: ([ImageRef]) -> [ImageRef] = { refs in
            refs.compactMap { ref in
                guard processed[ref.filename] != nil else { return nil }
                var ref = ref
                ref.filename = renames[ref.filename] ?? ref.filename
                ref.data = nil
                return ref
            }
        }
        chapter.images = renamedRefs(chapter.images)
        chapter.pages = renamedRefs(chapter.pages)
        return chapter
    }

    /// `saveImageURLsOnly`: point every reference at the remote URL and download nothing.
    static func remoteOnly(_ chapter: ChapterContent) -> ChapterContent {
        var chapter = chapter
        var remote: [String: String] = [:]
        for ref in chapter.images where ref.url.scheme == "http" || ref.url.scheme == "https" {
            remote[ref.filename] = ref.url.absoluteString
        }
        if !remote.isEmpty {
            // The whole value becomes the remote URL, including any `../` prefix.
            chapter.html = ImageReferences.rewriteValues(chapter.html) { value in
                if let exact = remote[value] { return exact }
                return remote.first { value.hasSuffix("/" + $0.key) }?.value
            }
        }
        chapter.images = []
        // The pages stay for the Folder output's address list; their bytes are not needed.
        for index in chapter.pages.indices { chapter.pages[index].data = nil }
        return chapter
    }
}

/// Counting semaphore for async tasks.
actor AsyncGate {
    private let limit: Int
    private var active = 0
    private var waiters: [CheckedContinuation<Void, Never>] = []

    init(limit: Int) {
        self.limit = limit
    }

    func acquire() async {
        if active < limit {
            active += 1
            return
        }
        await withCheckedContinuation { waiters.append($0) }
    }

    func release() {
        if waiters.isEmpty {
            active = max(0, active - 1)
        } else {
            waiters.removeFirst().resume()
        }
    }
}
