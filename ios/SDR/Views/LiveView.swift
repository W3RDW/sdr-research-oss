import SwiftUI

struct LiveView: View {
    @Environment(AppModel.self) private var model
    @State private var tuning = false

    var body: some View {
        NavigationStack {
            Loading(every: 60) {
                try await model.client!.get("/files/recent", ["tz": TimeZone.current.identifier], as: RecentDay.self)
            } content: { day in
                List {
                    Section { scanner }
                    Section { tiles(day) }.listRowInsets(EdgeInsets()).listRowBackground(Color.clear)
                    if !model.live.events.isEmpty {
                        Section("Just in") { rows(Array(model.live.events.prefix(8))) }
                    }
                    feed("Voice", day.feeds.voice)
                    feed("Morse", day.feeds.cw)
                    feed("With words", day.feeds.text)
                }
            }
            .navigationTitle(model.servers.selected?.name ?? "Live")
            .toolbar { ToolbarItem(placement: .topBarTrailing) { ServerMenu() } }
            .sheet(isPresented: $tuning) { ScannerSettings() }
            .routes()
        }
    }

    @ViewBuilder private var scanner: some View {
        @Bindable var player = model.player
        HStack(spacing: 10) {
            Circle().fill(statusColor).frame(width: 9, height: 9)
            VStack(alignment: .leading, spacing: 1) {
                Text(statusText).font(.subheadline)
                if case let .waiting(reason) = model.live.status { Text(reason).font(.caption).foregroundStyle(.secondary) }
            }
            Spacer()
            if model.live.count > 0 { Text("\(model.live.count) heard").font(.caption).foregroundStyle(.secondary).monospacedDigit() }
        }
        .accessibilityElement(children: .combine)
        Toggle(isOn: $player.scannerIsOn) {
            VStack(alignment: .leading, spacing: 1) {
                Text("Scanner")
                Text(player.scannerIsOn ? "Playing new transmissions as they arrive" : "Plays new transmissions as they arrive, even with the screen locked")
                    .font(.caption).foregroundStyle(.secondary)
            }
        }
        Button { tuning = true } label: {
            LabeledContent("Listening for") { Text(summary).lineLimit(1) }
        }
        .foregroundStyle(.primary)
    }

    private var summary: String {
        let filter = model.live.filter
        let modes = filter.modes.sorted().map(Format.mode).joined(separator: ", ")
        return (modes.isEmpty ? "Nothing" : modes) + (filter.bands.isEmpty ? "" : " on " + filter.bands.sorted().joined(separator: ", "))
    }

    private var statusText: String {
        switch model.live.status {
        case .connecting: "Connecting…"
        case .connected: "Live"
        case .waiting: "Reconnecting…"
        }
    }

    private var statusColor: Color {
        switch model.live.status {
        case .connecting: .yellow
        case .connected: .green
        case .waiting: .orange
        }
    }

    private func tiles(_ day: RecentDay) -> some View {
        TileGrid {
            Tile(title: "Today", value: day.total.formatted())
            ForEach(day.byMode.sorted { $0.value > $1.value }.prefix(4), id: \.key) { mode, count in
                Tile(title: Format.mode(mode), value: count.formatted())
            }
            if let pending = day.pending { Tile(title: "To transcribe", value: pending.formatted()) }
        }
        .padding(.vertical, 4)
    }

    private func rows(_ items: [Recording]) -> some View {
        ForEach(items) { RecordingLinkRow(recording: $0, list: items) }
    }

    @ViewBuilder private func feed(_ title: String, _ list: Lossy<Recording>?) -> some View {
        if let items = list?.items.filter({ !$0.isWeatherRadio }), !items.isEmpty { Section(title) { rows(Array(items.prefix(8))) } }
    }
}

struct ScannerSettings: View {
    @Environment(AppModel.self) private var model
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        @Bindable var live = model.live
        NavigationStack {
            Form {
                Section("Modes") {
                    ForEach(["voice", "cw"], id: \.self) { mode in
                        Toggle(Format.mode(mode), isOn: member(mode, \.modes))
                    }
                }
                Section {
                    ForEach(BandPlan.bands) { band in Toggle(band.name, isOn: member(band.name, \.bands)) }
                } header: { Text("Bands") } footer: { Text("With no band picked, the scanner listens to all of them.") }
                Section {
                    Toggle("Skip weather radio", isOn: $live.filter.skipWeatherRadio)
                    Stepper("At least \(Int(live.filter.minimumSeconds)) s long", value: $live.filter.minimumSeconds, in: 0...30)
                }
            }
            .navigationTitle("Scanner")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } } }
        }
    }

    private func member(_ name: String, _ path: WritableKeyPath<ScannerFilter, Set<String>>) -> Binding<Bool> {
        Binding { model.live.filter[keyPath: path].contains(name) } set: { on in
            if on { model.live.filter[keyPath: path].insert(name) } else { model.live.filter[keyPath: path].remove(name) }
        }
    }
}
