import AppKit
import RnnrCore
import SwiftUI

@MainActor
@main
struct CompactPaneCheck {
    static func render(height: CGFloat, warning: [String: Any], title: String, slot: String) throws -> [UInt8] {
        let session: [String: Any] = [
            "slot": "demo-" + slot, "title": title + ", a long synthetic session title that wraps",
            "live": true, "state": "detached", "agent": "codex", "cwd": "/synthetic", "sid": "fixture"
        ]
        let data = try JSONSerialization.data(withJSONObject: [
            "sessions": [session], "freshness": ["hosts": [warning]]
        ])
        let model = SessionModel()
        model.apply(try JSONDecoder().decode(SessionSnapshot.self, from: data))
        let view = NSHostingView(rootView: SessionPopover(model: model, height: height))
        let size = NSRect(x: 0, y: 0, width: 392, height: height)
        let window = NSWindow(contentRect: size, styleMask: .borderless, backing: .buffered, defer: true)
        window.isReleasedWhenClosed = false
        window.appearance = NSAppearance(named: .aqua)
        window.contentView = view
        defer { window.close() }
        view.frame = size
        view.layoutSubtreeIfNeeded()
        let bitmap = view.bitmapImageRepForCachingDisplay(in: size)!
        view.cacheDisplay(in: size, to: bitmap)
        precondition(!window.isVisible)
        // Compare rendered ink at one pixel per point, independent of display scale.
        let width = Int(size.width), rows = Int(height)
        var pixels = [UInt8](repeating: 0, count: width * rows)
        pixels.withUnsafeMutableBytes { bytes in
            let context = CGContext(data: bytes.baseAddress!, width: width, height: rows,
                                    bitsPerComponent: 8, bytesPerRow: width, space: CGColorSpaceCreateDeviceGray(),
                                    bitmapInfo: CGImageAlphaInfo.none.rawValue)!
            context.draw(bitmap.cgImage!, in: size)
        }
        return pixels
    }

    static func differences(_ first: [UInt8], _ second: [UInt8]) -> Int {
        zip(first, second).filter { abs(Int($0.0) - Int($0.1)) > 20 }.count
    }

    static func main() throws {
        NSApplication.shared.setActivationPolicy(.prohibited)
        for (name, warning) in [("stale", ["stale": true] as [String: Any]),
                                ("unavailable host", ["error": "offline"])] {
            var changes: [[Int]] = []
            for height: CGFloat in [560, 220] {
                let base = try render(height: height, warning: warning, title: "11111", slot: "11111")
                let title = try render(height: height, warning: warning, title: "88888", slot: "11111")
                let metadata = try render(height: height, warning: warning, title: "11111", slot: "88888")
                changes.append([differences(base, title), differences(base, metadata)])
            }
            for (i, field) in ["title", "slot"].enumerated() {
                let full = changes[0][i], short = changes[1][i]
                guard full > 20, short >= full * 3 / 4 else {
                    print("\(name) at 392×220 obscures session \(field): \(short) changed pixels; full pane \(full)")
                    exit(1)
                }
            }
        }
    }
}
