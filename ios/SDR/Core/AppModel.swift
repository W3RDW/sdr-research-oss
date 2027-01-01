import Foundation
import Observation

@MainActor @Observable
final class AppModel {
    enum Tab: Hashable { case live, recordings, map, spectrum, more }

    let servers: ServerStore
    let player = Player()
    let live: Live
    private(set) var client: APIClient?
    var tab = Tab.live
    /// A recording opened from a notification or link.
    var opened: RecordingLink?
    /// A filter another screen wants the Recordings tab to show.
    var requestedFilter: RecordingFilter?
    var bookmarks: [Bookmark] = []

    init(servers: ServerStore = ServerStore()) {
        self.servers = servers
        live = Live(player: player)
        connect()
    }

    /// Rebuilds everything that belongs to one server.
    func connect() {
        live.reset()
        player.use(nil)
        opened = nil
        requestedFilter = nil
        guard let server = servers.selected else { client = nil; bookmarks = []; return }
        let client = APIClient(server: server, auth: servers.auth(for: server))
        self.client = client
        player.use(client)
        loadBookmarks()
        live.start(client)
    }

    func select(_ server: Server) {
        guard server.id != servers.selectedID else { return }
        servers.select(server)
        connect()
    }

    func save(_ server: Server, auth: ServerAuth) throws {
        let isNew = !servers.servers.contains { $0.id == server.id }
        try servers.save(server, auth: auth)
        if isNew { servers.select(server) }
        if server.id == servers.selectedID { connect() }
    }

    func remove(_ server: Server) {
        let wasSelected = server.id == servers.selectedID
        servers.remove(server)
        UserDefaults.standard.removeObject(forKey: "bookmarks-\(server.id.uuidString)")
        if wasSelected { connect() }
    }

    func becameActive() {
        guard let client else { return }
        live.start(client)
    }

    /// The scanner needs the stream in the background; otherwise it would only waste battery.
    func wentToBackground() {
        if !player.scannerIsOn { live.stop() }
        AlertWatcher.schedule()
    }

    func show(_ filter: RecordingFilter) {
        requestedFilter = filter
        tab = .recordings
    }

    /// sdrviewer://recording/123
    func open(_ url: URL) {
        guard url.scheme == "sdrviewer", url.host() == "recording", let id = Int(url.lastPathComponent) else { return }
        opened = RecordingLink(id: id)
    }

    // MARK: Saved frequencies, kept on this device for each server

    private var bookmarkKey: String? { servers.selected.map { "bookmarks-\($0.id.uuidString)" } }

    private func loadBookmarks() {
        bookmarks = bookmarkKey.flatMap { UserDefaults.standard.data(forKey: $0) }
            .flatMap { try? JSONDecoder().decode([Bookmark].self, from: $0) } ?? []
    }

    func isBookmarked(_ hz: Double?) -> Bool {
        guard let hz else { return false }
        return bookmarks.contains { abs($0.frequencyHz - hz) < 1000 }
    }

    func save(_ bookmark: Bookmark) {
        if let index = bookmarks.firstIndex(where: { $0.id == bookmark.id }) { bookmarks[index] = bookmark }
        else {
            var bookmark = bookmark
            bookmark.id = (bookmarks.map(\.id).max() ?? 0) + 1
            bookmarks.append(bookmark)
        }
        bookmarks.sort { $0.frequencyHz < $1.frequencyHz }
        storeBookmarks()
    }

    func toggleBookmark(_ hz: Double, label: String) {
        if isBookmarked(hz) {
            bookmarks.removeAll { abs($0.frequencyHz - hz) < 1000 }
            storeBookmarks()
        } else { save(Bookmark(id: 0, frequencyHz: hz, label: label)) }
    }

    func removeBookmarks(_ ids: Set<Int>) {
        bookmarks.removeAll { ids.contains($0.id) }
        storeBookmarks()
    }

    private func storeBookmarks() {
        if let bookmarkKey { UserDefaults.standard.set(try? JSONEncoder().encode(bookmarks), forKey: bookmarkKey) }
    }
}

struct RecordingLink: Identifiable, Hashable { let id: Int }

/// Everything the Recordings tab can filter on; maps straight onto the server's browse parameters.
struct RecordingFilter: Equatable, Hashable {
    enum Transcript: String, CaseIterable, Identifiable { case any = "Any", yes = "Has words", no = "No words", pending = "Waiting"; var id: Self { self } }
    enum Period: String, CaseIterable, Identifiable {
        case any = "Any time", hour = "Last hour", day = "Last 24 hours", week = "Last 7 days", month = "Last 30 days", custom = "Custom"
        var id: Self { self }
        var seconds: Double? { switch self { case .hour: 3600; case .day: 86_400; case .week: 604_800; case .month: 2_592_000; default: nil } }
    }

    var text = ""
    var mode: String?
    var band: String?
    var lowMHz = ""
    var highMHz = ""
    var callsign = ""
    var tag = ""
    var period = Period.any
    var from = Date.now.addingTimeInterval(-86_400)
    var to = Date.now
    var minimumSeconds = 0
    var transcript = Transcript.any
    var audioOnly = false

    /// How many filters are set, leaving out the search text and the mode, which show on their own.
    var count: Int {
        [band != nil, !lowMHz.isEmpty || !highMHz.isEmpty, !callsign.isEmpty, !tag.isEmpty, period != .any,
         minimumSeconds > 0, transcript != .any, audioOnly].count { $0 }
    }

    static func near(_ hz: Double, tolerance: Double = 5000) -> RecordingFilter {
        var filter = RecordingFilter()
        filter.lowMHz = String(format: "%.4f", (hz - tolerance) / 1e6)
        filter.highMHz = String(format: "%.4f", (hz + tolerance) / 1e6)
        return filter
    }

    func query(now: Date = .now) -> [String: Any?] {
        var low = Format.parseFrequency(lowMHz), high = Format.parseFrequency(highMHz)
        if low == nil, high == nil, let band = BandPlan.bands.first(where: { $0.name == band }) { low = band.low; high = band.high }
        func clean(_ text: String) -> String? {
            let text = text.trimmingCharacters(in: .whitespacesAndNewlines)
            return text.isEmpty ? nil : text
        }
        // A channel-specific link from the Weather player stays in its archive.
        let weatherOnly = (mode == nil || mode == "voice") && low.flatMap { start in
            high.map { end in end >= start && end - start <= 10_000 && Recording.weatherChannel((start + end) / 2) }
        } == true
        return [
            "weather_only": weatherOnly ? true : nil,
            "q": clean(text), "mode": mode, "callsign": clean(callsign)?.uppercased(), "tag": clean(tag),
            "frequency_min": low.map { Int($0.rounded()) }, "frequency_max": high.map { Int($0.rounded()) },
            "date_from": period == .custom ? Stamp.text(from) : period.seconds.map { Stamp.text(now.addingTimeInterval(-$0)) },
            "date_to": period == .custom ? Stamp.text(to) : nil,
            "duration_min": minimumSeconds > 0 ? minimumSeconds : nil,
            "has_transcript": transcript == .yes ? true : transcript == .no ? false : nil,
            "transcript_pending": transcript == .pending ? true : nil,
            "audio_only": audioOnly ? true : nil,
        ]
    }
}
