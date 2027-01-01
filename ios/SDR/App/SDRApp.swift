import SwiftUI
import UserNotifications

@main
struct SDRApp: App {
    @State private var model: AppModel
    @Environment(\.scenePhase) private var phase
    @UIApplicationDelegateAdaptor(AppDelegate.self) private var delegate

    init() {
        let arguments = ProcessInfo.processInfo.arguments
        if let index = arguments.firstIndex(of: "-uitest-server"), arguments.indices.contains(index + 1),
           let url = URL(string: arguments[index + 1]) {
            // UI tests start from a known single server and never touch the real settings.
            let defaults = UserDefaults(suiteName: "uitest")!
            defaults.removePersistentDomain(forName: "uitest")
            let store = ServerStore(defaults: defaults)
            if url.host() != "none" { try? store.save(Server(name: "Test station", url: url, allowsChanges: arguments.contains("-changes")), auth: .none) }
            _model = State(initialValue: AppModel(servers: store))
        } else { _model = State(initialValue: AppModel()) }
    }

    var body: some Scene {
        WindowGroup {
            RootView()
                .environment(model)
                .onOpenURL { model.open($0) }
                .onAppear { delegate.model = model }
        }
        .onChange(of: phase) { old, new in
            if new == .active, old != .active { model.becameActive() }
            if new == .background { model.wentToBackground() }
        }
        .backgroundTask(.appRefresh(AlertWatcher.taskID)) {
            AlertWatcher.schedule()
            if let client = await model.client { try? await AlertWatcher.check(client) }
        }
    }
}

/// Only here to receive taps on notifications.
final class AppDelegate: NSObject, UIApplicationDelegate, UNUserNotificationCenterDelegate {
    weak var model: AppModel? { didSet { deliver() } }
    private var pending: (recording: Int, server: String?)?

    func application(_ application: UIApplication, didFinishLaunchingWithOptions options: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        UNUserNotificationCenter.current().delegate = self
        return true
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification) async -> UNNotificationPresentationOptions {
        [.banner, .sound]
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse) async {
        let info = response.notification.request.content.userInfo
        guard let id = info["recording"] as? Int else { return }
        let server = info["server"] as? String
        await MainActor.run { pending = (id, server); deliver() }
    }

    @MainActor private func deliver() {
        guard let model, let pending else { return }
        self.pending = nil
        if let server = model.servers.servers.first(where: { $0.id.uuidString == pending.server }) { model.select(server) }
        model.opened = RecordingLink(id: pending.recording)
    }
}
