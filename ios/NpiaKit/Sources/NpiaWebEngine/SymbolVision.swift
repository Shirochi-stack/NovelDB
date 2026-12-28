import Foundation
import OnnxRuntimeBindings

/// Scores image crops prepared by the shared hidden page script.
final class SymbolVision: @unchecked Sendable {
    static let shared = SymbolVision()
    private let lock = NSLock()
    private var environment: ORTEnv?
    private var session: ORTSession?
    private var prototypes: [Float]?
    private let dimensions = 512
    private let classes = 12
    private let side = 224

    private init() {}

    func score(data encoded: String, count: Int) -> String? {
        guard (1...9).contains(count), encoded.count <= 25_000_000,
              let input = Data(base64Encoded: encoded), input.count == count * 3 * side * side * 4
        else { return nil }
        lock.lock()
        defer { lock.unlock() }
        do {
            if session == nil {
                guard let model = Bundle.module.url(forResource: "reader_symbols", withExtension: "onnx", subdirectory: "Resources"),
                      let vectors = Bundle.module.url(forResource: "reader_symbols", withExtension: "f32", subdirectory: "Resources")
                else { return nil }
                let raw = try Data(contentsOf: vectors)
                guard raw.count == 2 * classes * dimensions * 4 else { return nil }
                prototypes = raw.withUnsafeBytes { Array($0.bindMemory(to: Float.self)) }
                let env = try ORTEnv(loggingLevel: .warning)
                session = try ORTSession(env: env, modelPath: model.path, sessionOptions: nil)
                environment = env
            }
            guard let session, let prototypes else { return nil }
            let tensor = try ORTValue(tensorData: NSMutableData(data: input), elementType: .float,
                                      shape: [NSNumber(value: count), 3, NSNumber(value: side), NSNumber(value: side)])
            let results = try session.run(withInputs: ["pixel_values": tensor], outputNames: ["image_embeds"], runOptions: nil)
            guard let value = results["image_embeds"] else { return nil }
            let output = try value.tensorData() as Data
            guard output.count == count * dimensions * 4 else { return nil }
            let embeddings: [Float] = output.withUnsafeBytes { Array($0.bindMemory(to: Float.self)) }
            var scores = [[Float]]()
            for image in 0..<count {
                let start = image * dimensions
                var norm: Float = 0
                for dimension in 0..<dimensions { norm += embeddings[start + dimension] * embeddings[start + dimension] }
                norm = sqrt(norm)
                guard norm > 0 else { return nil }
                var row = [Float]()
                for category in 0..<classes {
                    var text: Float = 0
                    var center: Float = 0
                    for dimension in 0..<dimensions {
                        let value = embeddings[start + dimension] / norm
                        text += value * prototypes[category * dimensions + dimension]
                        center += value * prototypes[(classes + category) * dimensions + dimension]
                    }
                    row.append(text * 0.6 + center * 0.4)
                }
                scores.append(row)
            }
            let json = try JSONSerialization.data(withJSONObject: ["scores": scores])
            return String(data: json, encoding: .utf8)
        } catch { return nil }
    }
}
