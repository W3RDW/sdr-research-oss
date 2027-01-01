import Charts
import SwiftUI

struct MoreView: View {
    enum Page: String, Hashable, CaseIterable {
        case frequencies = "Saved frequencies", repeaters = "Repeaters", lookup = "Look up a callsign", tags = "Tags"
        case spots = "FT8 and WSPR", propagation = "Propagation", passes = "Satellite passes", packets = "APRS packets", pictures = "Pictures (SSTV)", onAir = "On the air now", weather = "Weather"
        case stats = "Statistics", activity = "Activity by hour", logbook = "Logbook", compare = "Compare recordings"
        case alerts = "Alerts", station = "Station status", settings = "Settings"

        var icon: String {
            switch self {
            case .frequencies: "bookmark"
            case .repeaters: "antenna.radiowaves.left.and.right"
            case .lookup: "person.text.rectangle"
            case .tags: "tag"
            case .spots: "dot.radiowaves.forward"
            case .propagation: "sun.max"
            case .passes: "sparkles"
            case .packets: "mappin.and.ellipse"
            case .pictures: "photo.on.rectangle"
            case .onAir: "figure.hiking"
            case .weather: "cloud.bolt.rain"
            case .stats: "chart.bar"
            case .activity: "square.grid.3x3.fill"
            case .logbook: "book"
            case .compare: "rectangle.split.1x2"
            case .alerts: "bell"
            case .station: "stethoscope"
            case .settings: "gearshape"
            }
        }
    }

    var body: some View {
        NavigationStack {
            List {
                group("Listening", [.frequencies, .repeaters, .lookup, .tags, .compare])
                group("On the air", [.onAir, .spots, .propagation, .passes, .packets, .pictures, .weather])
                group("History", [.stats, .activity, .logbook])
                group("This server", [.alerts, .station, .settings])
            }
            .navigationTitle("More")
            .toolbar { ToolbarItem(placement: .topBarTrailing) { ServerMenu() } }
            .navigationDestination(for: Page.self) { page in
                switch page {
                case .frequencies: FrequenciesView()
                case .repeaters: RepeatersView()
                case .lookup: LookupView()
                case .tags: TagsView()
                case .spots: SpotsView()
                case .propagation: PropagationView()
                case .passes: PassesView()
                case .packets: PacketsView()
                case .pictures: PicturesView()
                case .onAir: OnAirView()
                case .weather: WeatherView()
                case .stats: StatsView()
                case .activity: ActivityView()
                case .logbook: LogbookView()
                case .compare: CompareView()
                case .alerts: AlertsView()
                case .station: StationView()
                case .settings: SettingsView()
                }
            }
            .routes()
        }
    }

    private func group(_ title: String, _ pages: [Page]) -> some View {
        Section(title) { ForEach(pages, id: \.self) { page in NavigationLink(value: page) { Label(page.rawValue, systemImage: page.icon) } } }
    }
}

struct LookupView: View {
    @Environment(AppModel.self) private var model
    @State private var search = ""
    @State private var query = ""

    var body: some View {
        Group {
            if query.isEmpty { ContentUnavailableView("Look up a callsign", systemImage: "person.text.rectangle", description: Text("Type a callsign or a person's name.")) }
            else {
                Loading(query) {
                    try await model.client!.get("/search/callsign", ["q": query], as: CallsignSearch.self).results.items
                } content: { results in
                    List {
                        ForEach(results) { person in
                            NavigationLink(value: Route.callsign(person.callsign)) {
                                LabeledContent { Text(person.status ?? "").foregroundStyle(.secondary) } label: { Text(person.callsign); Text(person.name ?? "") }
                            }
                        }
                        if results.isEmpty { NavigationLink("Open \(query.uppercased()) anyway", value: Route.callsign(query.uppercased())) }
                    }
                }
            }
        }
        .searchable(text: $search, placement: .navigationBarDrawer(displayMode: .always), prompt: "Callsign or name")
        .autocorrectionDisabled()
        .onSubmit(of: .search) { query = search.trimmingCharacters(in: .whitespaces) }
        .navigationTitle("Look up a callsign")
        .navigationBarTitleDisplayMode(.inline)
    }
}

struct TagsView: View {
    @Environment(AppModel.self) private var model
    @State private var search = ""

    var body: some View {
        Loading {
            try await model.client!.get("/files/tags/list", ["limit": 500], as: TagList.self).tags
        } content: { tags in
            List(tags.filter { search.isEmpty || $0.tag.localizedCaseInsensitiveContains(search) }) { tag in
                Button {
                    var filter = RecordingFilter()
                    filter.tag = tag.tag
                    model.show(filter)
                } label: { LabeledContent(Format.tag(tag.tag), value: tag.count.formatted()) }.foregroundStyle(.primary)
            }
        }
        .searchable(text: $search)
        .navigationTitle("Tags")
    }
}

// MARK: - History

struct StatsView: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        Loading {
            try await model.client!.get("/stats", as: Stats.self)
        } content: { stats in
            List {
                Section {
                    TileGrid {
                        Tile(title: "Recordings", value: stats.totalRecordings.formatted(.number.notation(.compactName)))
                        if let air = stats.totalDurationSeconds { Tile(title: "Recorded audio", value: Format.span(air)) }
                        if let words = stats.withTranscript { Tile(title: "With words", value: words.formatted(.number.notation(.compactName))) }
                        if let known = stats.totalRepeatersKnown { Tile(title: "Repeaters known", value: known.formatted()) }
                    }
                }.listRowInsets(EdgeInsets()).listRowBackground(Color.clear)
                Section("Last 30 days") { DayChart(days: stats.dailyLast30) }
                Section("By hour of the day") { HourChart(hours: stats.byHour) }
                Section("By kind") { ForEach(stats.byMode.sorted { $0.value > $1.value }, id: \.key) { LabeledContent(Format.mode($0.key), value: $0.value.formatted()) } }
                Section("Busiest frequencies") {
                    ForEach(stats.topFrequencies, id: \.self) { f in
                        let row = LabeledContent(f.label ?? Format.frequency(f.frequencyHz), value: f.count.formatted())
                        if let hz = f.frequencyHz, f.isGrouped != true { NavigationLink(value: Route.frequency(hz)) { row } } else { row }
                    }
                }
                if !stats.topCallsigns.isEmpty { Section("Most heard") { CallsignRows(list: stats.topCallsigns) } }
                if !stats.topTags.isEmpty { Section("Top tags") { ForEach(stats.topTags.prefix(15)) { LabeledContent(Format.tag($0.tag), value: $0.count.formatted()) } } }
            }
        }
        .navigationTitle("Statistics")
    }
}

struct ActivityView: View {
    @Environment(AppModel.self) private var model
    @State private var days = 30

    var body: some View {
        Loading(days) {
            try await model.client!.get("/stats/activity", ["days": days], as: Activity.self)
        } content: { data in
            let shift = Int((Double(TimeZone.current.secondsFromGMT()) / 3600).rounded())
            List {
                Picker("Period", selection: $days) { ForEach([1, 7, 30, 90], id: \.self) { Text($0 == 1 ? "1 day" : "\($0) days") } }.pickerStyle(.segmented)
                Section {
                    ForEach(data.series) { series in
                        VStack(alignment: .leading, spacing: 4) {
                            LabeledContent(series.label, value: series.total.formatted()).font(.footnote)
                            // Each row is scaled to its own busiest hour; APRS would drown out the rest otherwise.
                            let top = max(series.data.max() ?? 1, 1)
                            HStack(spacing: 2) {
                                ForEach(0..<24, id: \.self) { hour in
                                    let source = ((hour - shift) % 24 + 24) % 24
                                    let count = series.data.indices.contains(source) ? series.data[source] : 0
                                    RoundedRectangle(cornerRadius: 2).fill(count == 0 ? Color.secondary.opacity(0.12) : .accentColor.opacity(0.2 + 0.8 * Double(count) / Double(top))).frame(height: 18)
                                }
                            }
                            .accessibilityHidden(true)
                        }
                    }
                } footer: { Text("Left is midnight, right is 11 PM, in your time zone. Darker means busier for that row.") }
            }
        }
        .navigationTitle("Activity by hour")
    }
}

struct LogbookView: View {
    struct Entry: Identifiable, Hashable {
        let callsign: String
        var count: Int
        var last: Date
        var bands: Set<String>
        var modes: Set<String>
        var id: String { callsign }
    }

    @Environment(AppModel.self) private var model
    @State private var days = 7
    @State private var search = ""

    var body: some View {
        Loading(days) { try await collect() } content: { entries in
            let shown = entries.filter { search.isEmpty || $0.callsign.localizedCaseInsensitiveContains(search) }
            List {
                Picker("Period", selection: $days) { ForEach([1, 7, 30], id: \.self) { Text($0 == 1 ? "1 day" : "\($0) days") } }.pickerStyle(.segmented)
                Section {
                    if shown.isEmpty { Text("No callsigns were heard in this period.").foregroundStyle(.secondary) }
                    ForEach(shown) { entry in
                        NavigationLink(value: Route.callsign(entry.callsign)) {
                            LabeledContent { Text("\(entry.count)×").monospacedDigit() } label: {
                                Text(entry.callsign).font(.subheadline.weight(.semibold))
                                Text((entry.modes.sorted().map(Format.mode) + entry.bands.sorted()).joined(separator: " · ") + " · " + Format.ago(entry.last))
                            }
                        }
                    }
                } header: { Text(Format.count(shown.count, "callsign")) } footer: { Text("Callsigns from voice and Morse transcripts, APRS, and FT8 or WSPR. Counts cover the latest few hundred of each.") }
            }
            .toolbar { ShareLink(item: csv(shown), preview: SharePreview("Logbook.csv")) }
        }
        .searchable(text: $search, prompt: "Callsign").autocorrectionDisabled()
        .navigationTitle("Logbook")
    }

    private func collect() async throws -> [Entry] {
        let client = model.client!, since = Stamp.text(.now.addingTimeInterval(-Double(days) * 86_400))
        async let voice: RecordingPage = client.get("/files/browse", ["has_transcript": true, "date_from": since, "limit": 200, "include_total": false])
        async let aprs: AprsStations = client.get("/aprs/stations", ["hours": min(days * 24, 168)])
        async let spots: SpotPage = client.get("/stats/spots/browse", ["hours": min(days * 24, 168), "limit": 200])
        var heard: [(String, Date, String?, String)] = []
        for r in try await voice.items.items { for call in r.callsignTags ?? [] { if let date = r.date { heard.append((call, date, BandPlan.band(r.frequencyHz)?.name, r.mode)) } } }
        // One slow part shouldn't lose the rest.
        for s in (try? await aprs)?.stations.items ?? [] { if let date = s.lastHeard.flatMap(Stamp.date) { heard.append((s.callsign, date, s.overRadio ? "2m" : nil, "aprs")) } }
        for s in (try? await spots)?.items.items ?? [] { if let call = s.callsign, let date = s.timestamp.flatMap(Stamp.date) { heard.append((call, date, s.band, s.mode)) } }
        return Self.merge(heard)
    }

    static func merge(_ heard: [(String, Date, String?, String)]) -> [Entry] {
        var book: [String: Entry] = [:]
        for (call, date, band, mode) in heard {
            var entry = book[call] ?? Entry(callsign: call, count: 0, last: date, bands: [], modes: [])
            entry.count += 1
            entry.last = max(entry.last, date)
            if let band { entry.bands.insert(band) }
            entry.modes.insert(mode)
            book[call] = entry
        }
        return book.values.sorted { $0.last > $1.last }
    }

    private func csv(_ entries: [Entry]) -> String {
        "callsign,count,last_heard_utc,bands,modes\n" + entries.map {
            // Callsigns come off the air, so keep a spreadsheet from reading one as a formula.
            let call = $0.callsign.filter { $0.isLetter || $0.isNumber || $0 == "-" || $0 == "/" }.drop { $0 == "-" }
            return "\(call),\($0.count),\(Stamp.text($0.last)),\($0.bands.sorted().joined(separator: " ")),\($0.modes.sorted().joined(separator: " "))"
        }.joined(separator: "\n")
    }
}

struct CompareView: View {
    @Environment(AppModel.self) private var model
    @State private var chosen: [Recording?] = [nil, nil]
    @State private var picking: Int?

    var body: some View {
        List {
            ForEach(0..<2, id: \.self) { slot in
                Section(slot == 0 ? "First" : "Second") {
                    if let recording = chosen[slot] {
                        RecordingRow(recording: recording)
                        AudioControls(recording: recording)
                        if recording.isPlayable { ServerImage(path: "/waveform/\(recording.id)/spectrogram", height: 140).id(recording.id).listRowInsets(EdgeInsets()) }
                    }
                    Button(chosen[slot] == nil ? "Choose a recording" : "Choose another") { picking = slot }
                }
            }
            if let a = chosen[0], let b = chosen[1] {
                Section("Difference") {
                    if let x = a.frequencyHz, let y = b.frequencyHz { LabeledContent("Frequency", value: String(format: "%+.0f Hz", y - x)) }
                    if let x = a.signalDb, let y = b.signalDb { LabeledContent("Signal", value: String(format: "%+.1f dB", y - x)) }
                    if let x = a.durationSeconds, let y = b.durationSeconds { LabeledContent("Length", value: String(format: "%+.1f s", y - x)) }
                    if let x = a.date, let y = b.date { LabeledContent("Time apart", value: Format.span(abs(y.timeIntervalSince(x)))) }
                }
            }
        }
        .navigationTitle("Compare recordings")
        .navigationBarTitleDisplayMode(.inline)
        .sheet(item: Binding { picking.map { Slot(id: $0) } } set: { picking = $0?.id }) { slot in
            RecordingPicker { chosen[slot.id] = $0; picking = nil }
        }
    }

    private struct Slot: Identifiable { let id: Int }
}

private struct RecordingPicker: View {
    @Environment(AppModel.self) private var model
    @Environment(\.dismiss) private var dismiss
    let pick: (Recording) -> Void
    @State private var list = RecordingsList()
    @State private var filter = RecordingFilter()
    @State private var search = ""

    var body: some View {
        NavigationStack {
            List {
                ForEach(list.items) { item in Button { pick(item) } label: { RecordingRow(recording: item) }.foregroundStyle(.primary) }
                if list.hasMore, !list.items.isEmpty { Button("Show more") { Task { await list.more(model.client!, filter) } } }
                if let failure = list.failure { Text(failure).foregroundStyle(.secondary) }
            }
            .overlay { if list.items.isEmpty, list.isLoading { ProgressView() } }
            .searchable(text: $search)
            .onSubmit(of: .search) { filter.text = search }
            .task(id: filter) { filter.audioOnly = true; await list.reload(model.client!, filter) }
            .navigationTitle("Choose a recording")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } } }
        }
    }
}

// MARK: - Alerts

struct AlertsView: View {
    enum Page: String, CaseIterable { case history = "History", rules = "Rules", test = "Would match" }
    @State private var page = Page.history

    var body: some View {
        Group {
            switch page {
            case .history: AlertHistory()
            case .rules: AlertRules()
            case .test: AlertTest()
            }
        }
        .safeAreaInset(edge: .top, spacing: 0) {
            Picker("Page", selection: $page) { ForEach(Page.allCases, id: \.self) { Text($0.rawValue) } }.pickerStyle(.segmented).padding(.horizontal).padding(.vertical, 8).background(.bar)
        }
        .navigationTitle("Alerts")
        .navigationBarTitleDisplayMode(.inline)
    }
}

private struct AlertHistory: View {
    @Environment(AppModel.self) private var model
    @State private var notifies = AlertWatcher.isEnabled
    @State private var failure: String?

    var body: some View {
        Loading(every: 60) {
            try await model.client!.get("/admin/alerts", ["limit": 100], as: AlertList.self).items.items
        } content: { alerts in
            List {
                Section {
                    Toggle("Notify me on this device", isOn: $notifies)
                } footer: { Text("The app checks in the background for the server you have selected. iOS decides how often, so a notification can come minutes or hours late.") }
                Section {
                    if alerts.isEmpty { Text("No alerts yet.").foregroundStyle(.secondary) }
                    ForEach(alerts) { alert in
                        if let id = alert.recordingId { NavigationLink(value: Route.recording(id)) { row(alert) } } else { row(alert) }
                    }
                }
            }
        }
        .onChange(of: notifies) { _, on in
            guard on != AlertWatcher.isEnabled else { return }
            Task {
                let result = await AlertWatcher.setEnabled(on)
                if on, !result { failure = "Notifications are turned off for this app in iOS Settings."; notifies = false }
                if result, let client = model.client { try? await AlertWatcher.check(client) }
            }
        }
        .failureAlert($failure)
    }

    private func row(_ alert: AlertEntry) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack {
                ForEach(alert.matched ?? [], id: \.self) { Chip(text: $0.split(separator: ":", maxSplits: 1).last.map(String.init) ?? $0, color: .red) }
                Spacer()
                Text(Format.ago(alert.timestamp.flatMap(Stamp.date))).font(.caption).foregroundStyle(.secondary)
            }
            Text(alert.frequencyLabel ?? Format.frequency(alert.frequencyHz)).font(.subheadline.weight(.semibold))
            if let words = alert.transcriptExcerpt { Text(words).font(.footnote).foregroundStyle(.secondary).lineLimit(4) }
        }
        .swipeActions {
            if model.servers.selected?.allowsChanges == true {
                Button("Send again") {
                    Task { do { try await model.client!.send("POST", "/admin/alerts/\(alert.id)/resend", as: Ignored.self) } catch { failure = error.localizedDescription } }
                }
            }
        }
    }
}

private struct AlertRules: View {
    @Environment(AppModel.self) private var model
    @State private var reload = 0
    @State private var kind = "keyword"
    @State private var value = ""
    @State private var failure: String?
    private var canChange: Bool { model.servers.selected?.allowsChanges == true }

    var body: some View {
        Loading(reload) {
            try await model.client!.get("/admin/alert-rules", as: AlertRuleList.self).items
        } content: { rules in
            List {
                if canChange {
                    Section("New rule") {
                        Picker("Look for", selection: $kind) { Text("Word or phrase").tag("keyword"); Text("Callsign").tag("callsign") }.pickerStyle(.segmented)
                        HStack {
                            TextField(kind == "keyword" ? "Word or phrase" : "W1AW", text: $value)
                                .autocorrectionDisabled().textInputAutocapitalization(kind == "keyword" ? .never : .characters)
                            Button("Add") { change { try await $0.send("POST", "/admin/alert-rules", body: ["rule_type": kind, "value": value], as: Ignored.self); value = "" } }
                                .disabled(value.trimmingCharacters(in: .whitespaces).isEmpty)
                        }
                    }
                }
                Section {
                    if rules.isEmpty { Text("No rules yet.").foregroundStyle(.secondary) }
                    ForEach(rules) { rule in
                        Toggle(isOn: Binding { rule.enabled } set: { on in
                            change { try await $0.send("PATCH", "/admin/alert-rules/\(rule.id)", ["enabled": on], as: Ignored.self) }
                        }) { Text(rule.value); Text(rule.ruleType == "callsign" ? "Callsign" : "Word or phrase") }
                            .disabled(!canChange)
                            .swipeActions { if canChange { Button("Delete", role: .destructive) { change { try await $0.send("DELETE", "/admin/alert-rules/\(rule.id)", as: Ignored.self) } } } }
                    }
                } footer: { Text(canChange ? "These rules belong to the server, so changes affect everyone who uses it." : "Turn on \"Allow changes\" for this server to edit its rules.") }
            }
        }
        .failureAlert($failure)
    }

    private func change(_ work: @escaping (APIClient) async throws -> Void) {
        Task { do { try await work(model.client!) } catch { failure = error.localizedDescription }; reload += 1 }
    }
}

private struct AlertTest: View {
    @Environment(AppModel.self) private var model
    var body: some View {
        Loading {
            try await model.client!.get("/admin/alert-dryrun", ["limit": 500], as: AlertDryRun.self).matches.items
        } content: { matches in
            List {
                Section {
                    if matches.isEmpty { Text("None of the latest 500 recordings would match.").foregroundStyle(.secondary) }
                    ForEach(matches) { m in
                        NavigationLink(value: Route.recording(m.id)) {
                            VStack(alignment: .leading, spacing: 4) {
                                HStack { ForEach(m.matchedRules ?? [], id: \.self) { Chip(text: $0, color: .red) } }
                                Text(m.frequencyLabel ?? Format.frequency(m.frequencyHz)).font(.subheadline.weight(.semibold))
                                if let words = m.transcriptExcerpt { Text(words).font(.footnote).foregroundStyle(.secondary).lineLimit(3) }
                            }
                        }
                    }
                } footer: { Text("What the current rules would match among the latest 500 recordings. Nothing is sent.") }
            }
        }
    }
}
