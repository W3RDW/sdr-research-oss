import BackgroundTasks
import Foundation
import UserNotifications

/// Checks the server's alert history now and then and posts a notification for anything new.
enum AlertWatcher {
    static let taskID = (Bundle.main.bundleIdentifier ?? "sdr") + ".refresh"
    private static let enabledKey = "alertNotifications"

    static var isEnabled: Bool { UserDefaults.standard.bool(forKey: enabledKey) }

    static func setEnabled(_ on: Bool) async -> Bool {
        guard on else {
            UserDefaults.standard.set(false, forKey: enabledKey)
            BGTaskScheduler.shared.cancel(taskRequestWithIdentifier: taskID)
            return false
        }
        let allowed = (try? await UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound])) ?? false
        UserDefaults.standard.set(allowed, forKey: enabledKey)
        if allowed { schedule() }
        return allowed
    }

    static func schedule() {
        guard isEnabled else { return }
        let request = BGAppRefreshTaskRequest(identifier: taskID)
        request.earliestBeginDate = .now.addingTimeInterval(15 * 60)
        try? BGTaskScheduler.shared.submit(request)
    }

    private static func lastSeenKey(_ server: Server) -> String { "lastAlert-\(server.id.uuidString)" }

    /// The first check only remembers where the history ends, so old alerts never notify.
    static func unseen(_ alerts: [AlertEntry], lastSeen: Int?) -> [AlertEntry] {
        guard let lastSeen else { return [] }
        return alerts.filter { $0.id > lastSeen }.sorted { $0.id < $1.id }
    }

    static func check(_ client: APIClient) async throws {
        let list: AlertList = try await client.get("/admin/alerts", ["limit": 20])
        let key = lastSeenKey(client.server)
        let fresh = unseen(list.items.items, lastSeen: UserDefaults.standard.object(forKey: key) as? Int)
        if let newest = list.items.items.map(\.id).max() { UserDefaults.standard.set(newest, forKey: key) }
        else if UserDefaults.standard.object(forKey: key) == nil { UserDefaults.standard.set(0, forKey: key) }
        guard isEnabled else { return }
        for alert in fresh.suffix(5) {
            let content = UNMutableNotificationContent()
            content.title = (alert.matched ?? []).map { $0.split(separator: ":").last.map(String.init) ?? $0 }.joined(separator: ", ")
            content.subtitle = alert.frequencyLabel ?? Format.frequency(alert.frequencyHz)
            content.body = alert.transcriptExcerpt ?? "New alert from \(client.server.name)"
            content.sound = .default
            if let id = alert.recordingId { content.userInfo = ["recording": id, "server": client.server.id.uuidString] }
            try await UNUserNotificationCenter.current().add(.init(identifier: "alert-\(client.server.id)-\(alert.id)", content: content, trigger: nil))
        }
    }
}
