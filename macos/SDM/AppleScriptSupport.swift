import AppKit
import Foundation

private func fourCC(_ text: String) -> FourCharCode {
    var code: FourCharCode = 0
    for byte in text.utf8.prefix(4) {
        code = (code << 8) | FourCharCode(byte)
    }
    return code
}

/// 四个 AppleScript 命令（superdownloadmanager.sdef）的处理器。
/// 事件走本机 HTTP API，跟界面一样落到同一个引擎上。
final class AppleScriptSupport: NSObject {
    private let client = APIClient()
    private let suiteCode = fourCC("SDMD")
    private let directObject = fourCC("----")
    private let propName = fourCC("pnam")
    private let propState = fourCC("cSta")

    func install() {
        let manager = NSAppleEventManager.shared()
        manager.setEventHandler(
            self,
            andSelector: #selector(handleAddDownload(_:withReplyEvent:)),
            forEventClass: suiteCode,
            andEventID: fourCC("ADdl")
        )
        manager.setEventHandler(
            self,
            andSelector: #selector(handlePauseAll(_:withReplyEvent:)),
            forEventClass: suiteCode,
            andEventID: fourCC("APau")
        )
        manager.setEventHandler(
            self,
            andSelector: #selector(handleResumeAll(_:withReplyEvent:)),
            forEventClass: suiteCode,
            andEventID: fourCC("ARes")
        )
        manager.setEventHandler(
            self,
            andSelector: #selector(handleGetDownloadList(_:withReplyEvent:)),
            forEventClass: suiteCode,
            andEventID: fourCC("AGet")
        )
    }

    private func reply(_ reply: NSAppleEventDescriptor, _ descriptor: NSAppleEventDescriptor) {
        reply.setDescriptor(descriptor, forKeyword: directObject)
    }

    @objc func handleAddDownload(_ event: NSAppleEventDescriptor, withReplyEvent replyEvent: NSAppleEventDescriptor) {
        let url = event.paramDescriptor(forKeyword: directObject)?.stringValue?
            .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        guard !url.isEmpty else {
            reply(replyEvent, NSAppleEventDescriptor(string: ""))
            return
        }
        let result = client.callSync("add_url", [url]) as? [String: Any] ?? [:]
        let ok = (result["ok"] as? Bool) ?? ((result["ok"] as? NSNumber)?.boolValue ?? false)
        reply(replyEvent, NSAppleEventDescriptor(string: ok ? stringVal(result["task_id"]) : ""))
    }

    @objc func handlePauseAll(_ event: NSAppleEventDescriptor, withReplyEvent replyEvent: NSAppleEventDescriptor) {
        let result = client.callSync("pause_all", []) as? [String: Any] ?? [:]
        reply(replyEvent, NSAppleEventDescriptor(boolean: boolVal(result["ok"])))
    }

    @objc func handleResumeAll(_ event: NSAppleEventDescriptor, withReplyEvent replyEvent: NSAppleEventDescriptor) {
        let result = client.callSync("resume_all", []) as? [String: Any] ?? [:]
        reply(replyEvent, NSAppleEventDescriptor(boolean: boolVal(result["ok"])))
    }

    @objc func handleGetDownloadList(_ event: NSAppleEventDescriptor, withReplyEvent replyEvent: NSAppleEventDescriptor) {
        let tasks = client.callSync("get_tasks", []) as? [[String: Any]] ?? []
        let list = NSAppleEventDescriptor.list()
        for task in tasks {
            let filename = stringVal(task["filename"])
            let name = filename.isEmpty ? stringVal(task["url"]) : filename
            let state = stringVal(task["state"])
            let record = NSAppleEventDescriptor.record()
            record.setDescriptor(NSAppleEventDescriptor(string: name), forKeyword: propName)
            record.setDescriptor(NSAppleEventDescriptor(string: state), forKeyword: propState)
            list.insert(record, at: 0)
        }
        reply(replyEvent, list)
    }
}
