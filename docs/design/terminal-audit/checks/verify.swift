// Runs isolated JavaScript checks with a minimal DOM, not browser geometry.
import Foundation
import JavaScriptCore
let here = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
let root = here.deletingLastPathComponent()
let context = JSContext()!
context.exceptionHandler = { _, exception in
    fputs("JavaScript error: \(exception?.toString() ?? "unknown")\n", stderr)
    exit(1)
}
for url in [here.appendingPathComponent("dom.js"),
            root.appendingPathComponent("inventory.js"),
            root.appendingPathComponent("preview.js"),
            root.appendingPathComponent("gallery.js"),
            here.appendingPathComponent("behavior.js"),
            here.appendingPathComponent("layout.js"),
            here.appendingPathComponent("cycling.js")] {
    let source = try String(contentsOf: url, encoding: .utf8)
    context.evaluateScript(source, withSourceURL: url)
}
print(context.objectForKeyedSubscript("verificationResult")?.toString() ?? "Scripts evaluated")
