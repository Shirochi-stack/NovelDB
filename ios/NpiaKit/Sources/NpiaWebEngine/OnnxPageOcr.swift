import CoreGraphics
import CryptoKit
import Foundation
import ImageIO
import NpiaCore
import OnnxRuntimeBindings

/// kpage OCR on a phone: the desktop app's line recognizers (Qota-OCR, PP-OCRv5 Korean, or a
/// custom Hugging Face CTC recognizer) run with ONNX Runtime. The model files download on first use
/// into `root`, checked against Hugging Face's sizes and SHA-256 digests. ImageIO decodes pictures.
public final class OnnxPageOcr: PageOcrProviding {
    private let root: URL
    private let engines = OcrEngines()

    public init(root: URL) {
        self.root = root
    }

    public func recognizer(model: String, customID: String, log: @escaping @Sendable (String) -> Void) async throws -> any LineRecognizer {
        guard let spec = OcrModels.resolve(model: model, customID: customID) else {
            throw OcrUnavailable("A custom OCR model id looks like owner/name (optionally owner/name/folder).")
        }
        return try await engines.recognizer(spec, root: root, log: log)
    }

    /// The picture as 0xRRGGBB pixels; transparent ones count as white paper.
    public func decode(_ data: Data) -> RgbImage? {
        guard let source = CGImageSourceCreateWithData(data as CFData, nil),
              let image = CGImageSourceCreateImageAtIndex(source, 0, nil) else { return nil }
        let width = image.width
        let height = image.height
        guard width > 0, height > 0, width <= 20_000, height <= 60_000 else { return nil }
        var pixels = [UInt32](repeating: 0xFFFFFFFF, count: width * height)
        // Little-endian 32-bit with the first (high) byte skipped: each pixel reads as 0xXXRRGGBB.
        let info = CGImageAlphaInfo.noneSkipFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue
        let drawn: Bool = pixels.withUnsafeMutableBytes { raw in
            guard let context = CGContext(data: raw.baseAddress, width: width, height: height, bitsPerComponent: 8,
                                          bytesPerRow: width * 4, space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: info)
            else { return false }
            let rect = CGRect(x: 0, y: 0, width: width, height: height)
            context.setFillColor(CGColor(gray: 1, alpha: 1))
            context.fill(rect)
            context.draw(image, in: rect)
            return true
        }
        guard drawn else { return nil }
        for index in pixels.indices { pixels[index] &= 0xFFFFFF }
        return RgbImage(width: width, height: height, pixels: pixels)
    }
}

/// The loaded recognizers by model key; a load in progress is shared by the chapters that ask for it.
private actor OcrEngines {
    private var ready: [String: CtcRecognizer] = [:]
    private var loading: [String: Task<CtcRecognizer, Error>] = [:]

    func recognizer(_ spec: OcrModels.Spec, root: URL, log: @escaping @Sendable (String) -> Void) async throws -> CtcRecognizer {
        if let engine = ready[spec.key] { return engine }
        if let task = loading[spec.key] { return try await task.value }
        let task = Task { try await OcrModelStore(root: root).load(spec, log: log) }
        loading[spec.key] = task
        defer { loading[spec.key] = nil }
        let engine = try await task.value
        ready[spec.key] = engine
        return engine
    }
}

/// One file of a Hugging Face repository: its size and SHA-256 when the listing has them.
private struct HubFile {
    var path: String
    var size: Int64?
    var sha256: String?
}

/// Finds, downloads and checks a model's files (see `OcrModels.Spec`), then builds its recognizer.
private struct OcrModelStore {
    let root: URL

    func load(_ spec: OcrModels.Spec, log: @escaping @Sendable (String) -> Void) async throws -> CtcRecognizer {
        let folder = root.appendingPathComponent(spec.key, isDirectory: true)
        try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let ready = folder.appendingPathComponent("ready.json")
        let listing: [HubFile]
        if let cached = Self.readListing(ready) {
            listing = cached
        } else {
            listing = try await hubFiles(spec.repo)
        }
        let files: OcrModels.Spec
        if spec.key.hasPrefix("custom-") {
            files = try Self.customFiles(spec, listing)
        } else {
            files = spec
        }
        let modelFile = try await download(repo: files.repo, path: files.model, folder: folder, listing: listing, log: log)
        let alphabet = try await characters(files, folder: folder, listing: listing, log: log)
        let recognizer: CtcRecognizer
        do {
            recognizer = try CtcRecognizer(modelPath: modelFile.path, characters: alphabet)
        } catch {
            throw OcrUnavailable("The OCR model could not be loaded: \(error.localizedDescription)")
        }
        Self.writeListing(ready, repo: files.repo, listing: listing)
        return recognizer
    }

    // MARK: Listing

    private static func readListing(_ file: URL) -> [HubFile]? {
        guard let data = try? Data(contentsOf: file),
              let root = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
              let list = root["listing"] as? [[String: Any]] else { return nil }
        let files: [HubFile] = list.compactMap { entry in
            guard let path = entry["path"] as? String else { return nil }
            return HubFile(path: path, size: (entry["size"] as? NSNumber)?.int64Value, sha256: entry["sha256"] as? String)
        }
        return files.isEmpty ? nil : files
    }

    private static func writeListing(_ file: URL, repo: String, listing: [HubFile]) {
        let entries: [[String: Any]] = listing.map { item in
            var entry: [String: Any] = ["path": item.path]
            if let size = item.size { entry["size"] = size }
            if let sha = item.sha256 { entry["sha256"] = sha }
            return entry
        }
        let object: [String: Any] = ["repo": repo, "listing": entries]
        if let data = try? JSONSerialization.data(withJSONObject: object) { try? data.write(to: file, options: .atomic) }
    }

    /// Path -> (size, sha256) for a Hugging Face model repository, in the order it lists them.
    private func hubFiles(_ repo: String) async throws -> [HubFile] {
        let escaped = repo.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? repo
        guard let url = URL(string: "https://huggingface.co/api/models/\(escaped)/revision/main?blobs=true") else {
            throw OcrUnavailable("Hugging Face model '\(repo)' was not found (or is private).")
        }
        let (body, response) = try await Self.get(url)
        let status = (response as? HTTPURLResponse)?.statusCode ?? 0
        if [401, 403, 404].contains(status) { throw OcrUnavailable("Hugging Face model '\(repo)' was not found (or is private).") }
        if !(200..<300).contains(status) { throw OcrUnavailable("Hugging Face answered HTTP \(status) for '\(repo)'.") }
        let root = (try? JSONSerialization.jsonObject(with: body)) as? [String: Any]
        let siblings = (root?["siblings"] as? [[String: Any]]) ?? []
        return siblings.compactMap { entry in
            guard let name = entry["rfilename"] as? String else { return nil }
            let lfs = entry["lfs"] as? [String: Any]
            let size = ((lfs?["size"] ?? entry["size"]) as? NSNumber)?.int64Value
            return HubFile(path: name, size: size, sha256: lfs?["sha256"] as? String)
        }
    }

    /// A custom repository's ONNX line recognizer and its character list (GGUF models are desktop only).
    private static func customFiles(_ spec: OcrModels.Spec, _ listing: [HubFile]) throws -> OcrModels.Spec {
        var folder = spec.model
        while folder.hasSuffix("/") { folder.removeLast() }
        let inside = listing.map(\.path).filter { folder.isEmpty || $0.hasPrefix(folder + "/") }
        let onnx = inside.filter { $0.lowercased().hasSuffix(".onnx") }
        let named = onnx.filter { $0.range(of: "(^|/)(model|rec|inference)\\.onnx$", options: .regularExpression) != nil }
        let preferred = named.isEmpty ? onnx : named
        let dicts = inside.filter { $0.range(of: "(dict|keys)[^/]*\\.txt$", options: [.regularExpression, .caseInsensitive]) != nil }
        let characters = inside.filter { $0.hasSuffix("preprocessor_config.json") }
        guard let model = preferred.first, !(dicts.isEmpty && characters.isEmpty) else {
            if inside.contains(where: { $0.lowercased().hasSuffix(".gguf") }) {
                throw OcrUnavailable("\(spec.repo) is a GGUF model, which runs in the desktop app only. Choose an ONNX line recognizer.")
            }
            throw OcrUnavailable("\(spec.repo) has no ONNX line recognizer with its character list, so it cannot be used for OCR.")
        }
        var chosen = spec
        chosen.model = model
        chosen.dict = dicts.first
        chosen.characters = dicts.isEmpty ? characters.first : nil
        return chosen
    }

    /// The recognizer's characters: index 0 is the CTC blank; a space comes last.
    private func characters(_ spec: OcrModels.Spec, folder: URL, listing: [HubFile],
                            log: @escaping @Sendable (String) -> Void) async throws -> [String] {
        if let dict = spec.dict {
            let file = try await download(repo: spec.repo, path: dict, folder: folder, listing: listing, log: log)
            let text = String(decoding: (try? Data(contentsOf: file)) ?? Data(), as: UTF8.self)
            return ["blank"] + Self.readLines(text) + [" "]
        }
        guard let characters = spec.characters else { throw OcrUnavailable("\(spec.repo) has no character list.") }
        let file = try await download(repo: spec.repo, path: characters, folder: folder, listing: listing, log: log)
        let config = (try? JSONSerialization.jsonObject(with: Data(contentsOf: file))) as? [String: Any]
        let list = (config?["character_list"] as? [String]) ?? []
        if list.count < 3 { throw OcrUnavailable("\(spec.repo) has no character list.") }
        return list.last == " " ? list : list + [" "]
    }

    /// The lines of a text file as a line reader gives them: no empty line for a final newline.
    private static func readLines(_ text: String) -> [String] {
        if text.isEmpty { return [] }
        var lines = text.replacingOccurrences(of: "\r\n", with: "\n").replacingOccurrences(of: "\r", with: "\n")
            .components(separatedBy: "\n")
        if lines.last == "" { lines.removeLast() }
        return lines
    }

    // MARK: Download

    private static func get(_ url: URL) async throws -> (Data, URLResponse) {
        var request = URLRequest(url: url)
        request.timeoutInterval = 60
        request.setValue("NovelDB", forHTTPHeaderField: "User-Agent")
        do {
            return try await URLSession.shared.data(for: request)
        } catch is CancellationError {
            throw CancellationError()
        } catch {
            throw OcrUnavailable("Hugging Face could not be reached: \(error.localizedDescription)")
        }
    }

    private func download(repo: String, path: String, folder: URL, listing: [HubFile],
                          log: @escaping @Sendable (String) -> Void) async throws -> URL {
        let item = listing.first { $0.path == path }
        let size = item?.size
        let name = path.replacingOccurrences(of: "[^A-Za-z0-9._-]+", with: "_", options: .regularExpression)
            .trimmingCharacters(in: CharacterSet(charactersIn: "._"))
        let target = folder.appendingPathComponent(name)
        let manager = FileManager.default
        if let have = Self.fileSize(target), size == nil || have == size { return target }
        let label = "\(repo)/\(path)"
        let megabytes = size.map { " (\($0 / 1_048_576) MB)" } ?? ""
        log("[kpage] Downloading OCR model file \(label)\(megabytes) (first use only)...")
        let escaped = path.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? path
        let escapedRepo = repo.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? repo
        guard let url = URL(string: "https://huggingface.co/\(escapedRepo)/resolve/main/\(escaped)") else {
            throw OcrUnavailable("\(label) could not be downloaded (bad address).")
        }
        var request = URLRequest(url: url)
        request.timeoutInterval = 60
        request.setValue("NovelDB", forHTTPHeaderField: "User-Agent")
        let downloaded: (URL, URLResponse)
        do {
            downloaded = try await URLSession.shared.download(for: request)
        } catch is CancellationError {
            throw CancellationError()
        } catch {
            throw OcrUnavailable("\(label) could not be downloaded: \(error.localizedDescription)")
        }
        let temp = downloaded.0
        let response = downloaded.1
        defer { try? manager.removeItem(at: temp) }
        let status = (response as? HTTPURLResponse)?.statusCode ?? 0
        if !(200..<300).contains(status) { throw OcrUnavailable("\(label) could not be downloaded (HTTP \(status)).") }
        if let size, Self.fileSize(temp) != size { throw OcrUnavailable("\(label) did not download completely.") }
        if let sha = item?.sha256, Self.sha256(of: temp) != sha {
            throw OcrUnavailable("\(label) did not match the expected file.")
        }
        do {
            try? manager.removeItem(at: target)
            try manager.moveItem(at: temp, to: target)
        } catch {
            throw OcrUnavailable("\(label) could not be saved: \(error.localizedDescription)")
        }
        return target
    }

    private static func fileSize(_ url: URL) -> Int64? {
        guard let attributes = try? FileManager.default.attributesOfItem(atPath: url.path),
              let size = attributes[.size] as? NSNumber else { return nil }
        return size.int64Value
    }

    /// The file's SHA-256 as lower-case hex, read in 1 MB pieces; nil when it cannot be read.
    private static func sha256(of url: URL) -> String? {
        guard let handle = try? FileHandle(forReadingFrom: url) else { return nil }
        defer { try? handle.close() }
        var hasher = SHA256()
        while let chunk = try? handle.read(upToCount: 1 << 20), !chunk.isEmpty {
            hasher.update(data: chunk)
        }
        return hasher.finalize().map { String(format: "%02x", $0) }.joined()
    }
}

/// A CTC line recognizer of the PaddleOCR family, as RapidOCR runs it: each line resized to 48
/// pixels high (BGR, scaled to -1..1), padded to the batch's widest, best character per step.
final class CtcRecognizer: LineRecognizer, @unchecked Sendable {
    static let height = 48
    static let width = 320
    static let batchSize = 6

    private let environment: ORTEnv
    private let session: ORTSession
    private let inputName: String
    private let outputName: String
    private let characters: [String]
    private let lock = NSLock()

    init(modelPath: String, characters: [String]) throws {
        let env = try ORTEnv(loggingLevel: .warning)
        let session = try ORTSession(env: env, modelPath: modelPath, sessionOptions: nil)
        environment = env
        self.session = session
        inputName = (try? session.inputNames())?.first ?? "x"
        outputName = (try? session.outputNames())?.first ?? "output"
        self.characters = characters
    }

    func read(_ lines: [RgbImage]) throws -> [RecognizedLine] {
        lock.lock()
        defer { lock.unlock() }
        func ratio(_ line: RgbImage) -> Double { Double(line.width) / Double(max(1, line.height)) }
        var out = [RecognizedLine?](repeating: nil, count: lines.count)
        // Similar widths together, as RapidOCR batches them: less padding.
        let order = lines.indices.sorted { left, right in
            let a = ratio(lines[left])
            let b = ratio(lines[right])
            return a != b ? a < b : left < right
        }
        var start = 0
        while start < order.count {
            let batch = Array(order[start..<min(start + Self.batchSize, order.count)])
            start += batch.count
            let widest = batch.map { ratio(lines[$0]) }.max() ?? 0
            let width = Int(Double(Self.height) * max(Double(Self.width) / Double(Self.height), widest))
            let plane = Self.height * width
            var data = [Float](repeating: 0, count: batch.count * 3 * plane)
            for (slot, index) in batch.enumerated() {
                Self.fill(lines[index], width: width, into: &data, offset: slot * 3 * plane)
            }
            let buffer = NSMutableData(bytes: data, length: data.count * MemoryLayout<Float>.stride)
            let tensor = try ORTValue(tensorData: buffer, elementType: .float,
                                      shape: [NSNumber(value: batch.count), 3, NSNumber(value: Self.height), NSNumber(value: width)])
            let results = try session.run(withInputs: [inputName: tensor], outputNames: [outputName], runOptions: nil)
            guard let value = results[outputName] else { throw OcrUnavailable("The OCR model gave no output.") }
            let shape = try value.tensorTypeAndShapeInfo().shape.map { $0.intValue }
            guard shape.count == 3, shape[0] == batch.count else { throw OcrUnavailable("The OCR model's output has an unexpected shape.") }
            let raw = try value.tensorData() as Data
            let probabilities: [Float] = raw.withUnsafeBytes { Array($0.bindMemory(to: Float.self)) }
            guard probabilities.count >= shape[0] * shape[1] * shape[2] else { throw OcrUnavailable("The OCR model's output is short.") }
            withExtendedLifetime(buffer) {}
            for (slot, index) in batch.enumerated() {
                out[index] = decode(probabilities, from: slot * shape[1] * shape[2], steps: shape[1], classes: shape[2])
            }
        }
        return out.map { $0 ?? RecognizedLine(text: "", score: 0) }
    }

    /// Greedy CTC: the best class per step; the blank (0) and repeats are dropped.
    private func decode(_ values: [Float], from offset: Int, steps: Int, classes: Int) -> RecognizedLine {
        var text = ""
        var total: Float = 0
        var kept = 0
        var previous = -1
        for step in 0..<steps {
            let base = offset + step * classes
            var best = 0
            for k in 0..<classes where values[base + k] > values[base + best] { best = k }
            if best != 0 && best != previous && best < characters.count {
                text += characters[best]
                total += values[base + best]
                kept += 1
            }
            previous = best
        }
        return RecognizedLine(text: text, score: kept == 0 ? 0 : total / Float(kept))
    }

    /// `line` resized to `height` high (bilinear), as planes B, G, R scaled to -1..1, zero-padded to `width`.
    private static func fill(_ line: RgbImage, width: Int, into data: inout [Float], offset: Int) {
        let resized = max(1, min(width, Int((Double(height) * Double(line.width) / Double(max(1, line.height))).rounded(.up))))
        let plane = height * width
        let scaleX = Double(line.width) / Double(resized)
        let scaleY = Double(line.height) / Double(height)
        let lastX = Double(line.width - 1)
        let lastY = Double(line.height - 1)
        for y in 0..<height {
            let sy = min(max((Double(y) + 0.5) * scaleY - 0.5, 0), lastY)
            let y0 = Int(sy)
            let y1 = min(y0 + 1, line.height - 1)
            let fy = sy - Double(y0)
            for x in 0..<resized {
                let sx = min(max((Double(x) + 0.5) * scaleX - 0.5, 0), lastX)
                let x0 = Int(sx)
                let x1 = min(x0 + 1, line.width - 1)
                let fx = sx - Double(x0)
                let p00 = line.pixels[y0 * line.width + x0]
                let p01 = line.pixels[y0 * line.width + x1]
                let p10 = line.pixels[y1 * line.width + x0]
                let p11 = line.pixels[y1 * line.width + x1]
                for (channel, shift) in [UInt32(0), 8, 16].enumerated() {  // B, G, R
                    func c(_ p: UInt32) -> Double { Double((p >> shift) & 0xFF) }
                    let value = (c(p00) * (1 - fx) + c(p01) * fx) * (1 - fy) + (c(p10) * (1 - fx) + c(p11) * fx) * fy
                    data[offset + channel * plane + y * width + x] = Float((value / 255.0 - 0.5) / 0.5)
                }
            }
        }
    }
}
