// Only press the close button of a uniquely identified tab. Never send a
// keyboard shortcut, focus a window, or fall back to closing a window.
import ApplicationServices
import Foundation

func attribute(_ item: AXUIElement, _ name: String) -> CFTypeRef? {
    var value: CFTypeRef?
    let status = AXUIElementCopyAttributeValue(item, name as CFString, &value)
    return status == .success ? value : nil
}

func children(_ item: AXUIElement) -> [AXUIElement] {
    attribute(item, "AXChildren") as? [AXUIElement] ?? []
}

func matches(_ item: AXUIElement, _ id: String) -> Bool {
    let role = attribute(item, "AXRole") as? String
    guard role == "AXTab" || role == "AXRadioButton" ||
            attribute(item, "AXSubrole") as? String == "AXTabButton" else { return false }
    let url = "codex://threads/" + id
    let identifier = attribute(item, "AXIdentifier") as? String
    return identifier == id || identifier == url ||
        (attribute(item, "AXURL") as? URL)?.absoluteString == url ||
        attribute(item, "AXDocument") as? String == url
}

func target(_ app: AXUIElement, _ id: String) -> (AXUIElement, AXUIElement)? {
    var queue = [app]
    var tabs: [AXUIElement] = []
    var budget = 3000
    while let node = queue.popLast() {
        budget -= 1
        if budget < 0 { return nil }
        if matches(node, id) { tabs.append(node) }
        if attribute(node, "AXRole") as? String != "AXWebArea" {
            queue.append(contentsOf: children(node))
        }
    }
    guard tabs.count == 1 else { return nil }
    let buttons = children(tabs[0]).filter { button in
        guard attribute(button, "AXRole") as? String == "AXButton",
              attribute(button, "AXEnabled") as? Bool == true else { return false }
        let label = attribute(button, "AXDescription") as? String
        return attribute(button, "AXSubrole") as? String == "AXCloseButton" ||
            label == "Close tab" || label == "Close Tab"
    }
    guard buttons.count == 1 else { return nil }
    return (tabs[0], buttons[0])
}

guard CommandLine.arguments.count == 3, let pid = Int32(CommandLine.arguments[1]),
      pid > 0, AXIsProcessTrusted() else { exit(1) }
let id = CommandLine.arguments[2]
guard UUID(uuidString: id) != nil else { exit(1) }
let app = AXUIElementCreateApplication(pid)
AXUIElementSetMessagingTimeout(app, 0.5)
guard let original = target(app, id) else { exit(1) }
print("verified")
fflush(stdout)
guard readLine() == "close", let current = target(app, id),
      CFEqual(original.0, current.0), CFEqual(original.1, current.1),
      AXUIElementPerformAction(current.1, kAXPressAction as CFString) == .success else { exit(1) }
