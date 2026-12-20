import Foundation

/// A decoded picture: `pixels` are 0xRRGGBB, row by row.
public struct RgbImage: Sendable, Equatable {
    public let width: Int
    public let height: Int
    public let pixels: [UInt32]

    public init(width: Int, height: Int, pixels: [UInt32]) {
        self.width = width
        self.height = height
        self.pixels = pixels
    }

    public func red(_ x: Int, _ y: Int) -> Int { Int((pixels[y * width + x] >> 16) & 0xFF) }
    public func green(_ x: Int, _ y: Int) -> Int { Int((pixels[y * width + x] >> 8) & 0xFF) }
    public func blue(_ x: Int, _ y: Int) -> Int { Int(pixels[y * width + x] & 0xFF) }

    /// The rectangle from (`left`, `top`) up to, not including, (`right`, `bottom`).
    public func crop(left: Int, top: Int, right: Int, bottom: Int) -> RgbImage {
        let w = right - left
        let h = bottom - top
        var out = [UInt32]()
        out.reserveCapacity(max(0, w * h))
        for y in 0..<max(0, h) {
            let start = (top + y) * width + left
            out.append(contentsOf: pixels[start..<start + w])
        }
        return RgbImage(width: w, height: h, pixels: out)
    }
}

/// One line of text read by OCR, with how sure the model was (0 to 1).
public struct RecognizedLine: Sendable, Equatable {
    public var text: String
    public var score: Float

    public init(text: String, score: Float) {
        self.text = text
        self.score = score
    }
}

/// A line recognizer: reads cropped lines of text, in order.
public protocol LineRecognizer: Sendable {
    func read(_ lines: [RgbImage]) throws -> [RecognizedLine]
}

/// The chosen OCR model cannot run here (bad custom id, download failed, no runtime).
public struct OcrUnavailable: Error, LocalizedError, Sendable {
    public var message: String

    public init(_ message: String) {
        self.message = message
    }

    public var errorDescription: String? { message }
}

/// OCR for kpage novels served as page images, given by the platform: picture decoding and an
/// ONNX line recognizer (the models download on first use, the same files the desktop app uses).
public protocol PageOcrProviding: Sendable {
    /// The picture in `data` (JPEG, PNG, WebP), or nil when it cannot be decoded.
    func decode(_ data: Data) -> RgbImage?

    /// The recognizer for these settings (`model` is one of `OcrModels.keys`; `customID`, a
    /// Hugging Face id, replaces it when set), downloading its files on first use.
    /// Throws `OcrUnavailable` when it cannot be had.
    func recognizer(model: String, customID: String, log: @escaping @Sendable (String) -> Void) async throws -> any LineRecognizer
}

/// The OCR models on offer: the desktop app's line recognizers (its 1.8 GB PaddleOCR-VL is desktop only).
public enum OcrModels {
    public static let defaultKey = "qota"
    public static let keys = ["qota", "ppocrv5"]

    public static func label(_ key: String) -> String {
        switch key {
        case "ppocrv5": return "PP-OCRv5 Korean (about 13 MB)"
        default: return "Qota-OCR (Korean + CJK, about 27 MB)"
        }
    }

    /// Hugging Face repository and files: the ONNX recognizer and its character list.
    public struct Spec: Sendable, Equatable {
        public var key: String
        public var repo: String
        public var model: String
        public var dict: String?
        public var characters: String?

        public init(key: String, repo: String, model: String, dict: String?, characters: String?) {
            self.key = key
            self.repo = repo
            self.model = model
            self.dict = dict
            self.characters = characters
        }
    }

    /// The model to use: the custom id when one is given, else the chosen one. Nil for a malformed id.
    public static func resolve(model: String, customID: String) -> Spec? {
        let slashes = CharacterSet(charactersIn: "/")
        var custom = customID.trimmingCharacters(in: .whitespacesAndNewlines).trimmingCharacters(in: slashes)
        let prefix = "https://huggingface.co/"
        if custom.hasPrefix(prefix) { custom = String(custom.dropFirst(prefix.count)) }
        custom = custom.trimmingCharacters(in: slashes)
        if !custom.isEmpty {
            let parts = custom.split(separator: "/", omittingEmptySubsequences: false).map(String.init)
            if parts.count < 2 { return nil }
            let safe = custom.replacingOccurrences(of: "[^A-Za-z0-9._-]+", with: "_", options: .regularExpression)
                .trimmingCharacters(in: CharacterSet(charactersIn: "._"))
            return Spec(key: "custom-" + safe, repo: parts.prefix(2).joined(separator: "/"),
                        model: parts.dropFirst(2).joined(separator: "/"), dict: nil, characters: nil)
        }
        switch model {
        case "ppocrv5":
            return Spec(key: "ppocrv5", repo: "monkt/paddleocr-onnx", model: "languages/korean/rec.onnx",
                        dict: "languages/korean/dict.txt", characters: nil)
        default:
            return Spec(key: "qota", repo: "atonlee/Qota-OCR", model: "onnx/model.onnx",
                        dict: nil, characters: "preprocessor_config.json")
        }
    }
}
