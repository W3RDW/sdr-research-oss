import Charts
import SwiftUI

struct FrequencyView: View {
    @Environment(AppModel.self) private var model
    let hz: Double

    var body: some View {
        Loading(hz) {
            try await model.client!.get("/stats/frequency/\(Int(hz.rounded()))", as: FrequencyStats.self)
        } content: { stats in
            List {
                Section {
                    VStack(alignment: .leading, spacing: 4) {
                        Text(Format.frequency(hz)).font(.title.weight(.bold)).monospacedDigit()
                        let words = [stats.label.flatMap { $0.contains("MHz") ? nil : $0 }, BandPlan.describe(hz), BandPlan.landmark(hz), stats.frequencyGroupLabel].compactMap { $0 }
                        if !words.isEmpty { Text(words.joined(separator: " · ")).foregroundStyle(.secondary) }
                    }
                    LabeledContent("Recordings", value: stats.recordingsTotal.formatted())
                    Button(model.isBookmarked(hz) ? "Forget this frequency" : "Save this frequency", systemImage: model.isBookmarked(hz) ? "bookmark.fill" : "bookmark") {
                        model.toggleBookmark(hz, label: stats.label ?? Format.frequency(hz))
                    }
                    Button("Show its recordings", systemImage: "waveform") { model.opened = nil; model.show(.near(hz, tolerance: stats.toleranceHz ?? 10_000)) }
                }
                if stats.dailyLast30.contains(where: { $0.count > 0 }) { Section("Last 30 days") { DayChart(days: stats.dailyLast30) } }
                if stats.byHour.contains(where: { $0.count > 0 }) { Section("By hour of the day") { HourChart(hours: stats.byHour) } }
                if !stats.repeaters.items.isEmpty { Section("Repeaters") { ForEach(stats.repeaters.items) { RepeaterRow(repeater: $0) } } }
                if !stats.topCallsigns.isEmpty { Section("Callsigns") { CallsignRows(list: stats.topCallsigns) } }
                if !stats.recentRecordings.items.isEmpty {
                    Section("Latest") { ForEach(stats.recentRecordings.items) { RecordingLinkRow(recording: $0, list: stats.recentRecordings.items) } }
                }
            }
        }
        .navigationTitle("Frequency")
        .navigationBarTitleDisplayMode(.inline)
    }
}

struct DayChart: View {
    let days: [DayCount]
    var body: some View {
        Chart(days, id: \.date) { day in
            if let date = day.day { BarMark(x: .value("Day", date, unit: .day), y: .value("Recordings", day.count)) }
        }
        // The server leaves out days without recordings, so the range is fixed here.
        .chartXScale(domain: Calendar.current.startOfDay(for: .now.addingTimeInterval(-30 * 86_400))...Date.now.addingTimeInterval(86_400))
        .frame(height: 140).padding(.vertical, 4)
    }
}

/// The server counts hours in UTC; this shows them in the device's time zone.
struct HourChart: View {
    let hours: [HourCount]
    private var shift: Int { Int((Double(TimeZone.current.secondsFromGMT()) / 3600).rounded()) }
    var body: some View {
        Chart(hours, id: \.hour) { hour in
            BarMark(x: .value("Hour", (hour.hour + shift + 48) % 24), y: .value("Recordings", hour.count), width: .automatic)
        }
        .chartXScale(domain: -0.5...23.5)
        .chartXAxis { AxisMarks(values: [0, 6, 12, 18, 23]) { AxisGridLine(); AxisValueLabel() } }
        .frame(height: 120).padding(.vertical, 4)
    }
}

struct CallsignRows: View {
    let list: [CallsignCount]
    var body: some View {
        ForEach(list) { item in
            NavigationLink(value: Route.callsign(item.callsign)) { LabeledContent(item.callsign, value: item.count.formatted()) }
        }
    }
}

struct RepeaterRow: View {
    let repeater: Repeater
    var body: some View {
        NavigationLink(value: Route.frequency(repeater.frequencyHz)) {
            VStack(alignment: .leading, spacing: 2) {
                HStack {
                    Text(repeater.callsign).font(.subheadline.weight(.semibold))
                    Spacer()
                    Text(Format.frequency(repeater.frequencyHz)).font(.subheadline).monospacedDigit()
                }
                Text([repeater.place, offset, repeater.plTone.map { "tone \($0.formatted())" }, repeater.use?.capitalized].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · "))
                    .font(.caption).foregroundStyle(.secondary)
                if let modes = repeater.digitalModes, !modes.isEmpty { Text(modes.joined(separator: ", ")).font(.caption).foregroundStyle(.secondary) }
                if let links = repeater.links { Text(links).font(.caption).foregroundStyle(.secondary) }
            }
        }
    }

    private var offset: String? {
        guard let input = repeater.inputHz, input > 0 else { return nil }
        let gap = (input - repeater.frequencyHz) / 1e6
        return abs(gap) < 0.0001 ? "simplex" : String(format: "%+.1f MHz", gap)
    }
}

struct FrequenciesView: View {
    @Environment(AppModel.self) private var model
    @State private var editing: Bookmark?

    var body: some View {
        List {
            Section {
                ForEach(model.bookmarks) { mark in
                    NavigationLink(value: Route.frequency(mark.frequencyHz)) {
                        VStack(alignment: .leading) {
                            HStack {
                                Text(mark.label).font(.subheadline.weight(.semibold))
                                Spacer()
                                Text(Format.frequency(mark.frequencyHz)).font(.subheadline).monospacedDigit()
                            }
                            Text(mark.notes?.isEmpty == false ? mark.notes! : BandPlan.describe(mark.frequencyHz) ?? "").font(.caption).foregroundStyle(.secondary)
                        }
                    }
                    .swipeActions {
                        Button("Delete", role: .destructive) { model.removeBookmarks([mark.id]) }
                        Button("Edit") { editing = mark }
                    }
                }
                Button("Save a frequency", systemImage: "plus") { editing = Bookmark(id: 0, frequencyHz: 0, label: "") }
            } footer: { Text("Kept on this device, separately for each server.") }
            Section("Well-known frequencies") {
                ForEach(BandPlan.landmarks, id: \.hz) { mark in
                    NavigationLink(value: Route.frequency(mark.hz)) { LabeledContent(mark.label, value: Format.frequency(mark.hz)) }
                }
            }
        }
        .navigationTitle("Saved frequencies")
        .sheet(item: $editing) { BookmarkEditor(bookmark: $0) }
    }
}

private struct BookmarkEditor: View {
    @Environment(AppModel.self) private var model
    @Environment(\.dismiss) private var dismiss
    @State var bookmark: Bookmark
    @State private var text = ""
    private var hz: Double? { Format.parseFrequency(text) }

    var body: some View {
        NavigationStack {
            Form {
                Section { TextField("146.520", text: $text).keyboardType(.numbersAndPunctuation) } header: { Text("Frequency") } footer: {
                    if let hz { Text([Format.frequency(hz), BandPlan.describe(hz)].compactMap { $0 }.joined(separator: " · ")) } else { Text("MHz unless you add kHz or Hz.") }
                }
                TextField("Name", text: $bookmark.label)
                TextField("Notes", text: Binding { bookmark.notes ?? "" } set: { bookmark.notes = $0 }, axis: .vertical)
            }
            .navigationTitle(bookmark.id == 0 ? "Save a frequency" : "Edit frequency")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Save") {
                        bookmark.frequencyHz = hz ?? 0
                        if bookmark.label.isEmpty { bookmark.label = Format.frequency(hz) }
                        model.save(bookmark)
                        dismiss()
                    }.disabled(hz == nil)
                }
            }
            .onAppear { if text.isEmpty, bookmark.frequencyHz > 0 { text = (bookmark.frequencyHz / 1e6).formatted(.number.precision(.fractionLength(3...6)).grouping(.never).locale(Locale(identifier: "en_US_POSIX"))) } }
        }
    }
}

struct RepeatersView: View {
    @Environment(AppModel.self) private var model
    @State private var search = ""
    @State private var band: String?
    @State private var digital = false

    var body: some View {
        // The server holds a few hundred at most, so searching here saves requests.
        Loading {
            try await model.client!.get("/repeaters", ["limit": 2000], as: RepeaterPage.self)
        } content: { page in
            let shown = page.items.items.filter(matches)
            List {
                Section {
                    Picker("Band", selection: $band) {
                        Text("All").tag(String?.none)
                        ForEach(["10m", "6m", "2m", "70cm"], id: \.self) { Text($0).tag(String?($0)) }
                    }.pickerStyle(.segmented)
                    Toggle("Only digital", isOn: $digital)
                }
                Section("\(shown.count) of \(page.total)") { ForEach(shown) { RepeaterRow(repeater: $0) } }
            }
        }
        .searchable(text: $search, prompt: "Callsign, town, frequency or tone")
        .autocorrectionDisabled()
        .navigationTitle("Repeaters")
    }

    private func matches(_ r: Repeater) -> Bool {
        if let band, BandPlan.band(r.frequencyHz)?.name != band { return false }
        if digital, r.digitalModes?.isEmpty != false { return false }
        guard !search.isEmpty else { return true }
        let text = [r.callsign, r.location, r.county, r.state, String(format: "%.4f", r.frequencyHz / 1e6), r.plTone.map { "\($0)" }, r.digitalModes?.joined(separator: " ")]
            .compactMap { $0 }.joined(separator: " ")
        return search.split(separator: " ").allSatisfy { text.localizedCaseInsensitiveContains($0) }
    }
}

struct CallsignView: View {
    @Environment(AppModel.self) private var model
    let callsign: String

    var body: some View {
        // The summary is slow on a busy server, so the recordings load on their own.
        List {
            Section {
                Summary(callsign: callsign)
                Link(destination: URL(string: "https://www.qrz.com/db/\(callsign.addingPercentEncoding(withAllowedCharacters: .alphanumerics) ?? "")")!) { Label("Look up on QRZ", systemImage: "safari") }
            }
            Latest(callsign: callsign)
        }
        .navigationTitle(callsign)
        .navigationBarTitleDisplayMode(.inline)
    }

    private struct Summary: View {
        @Environment(AppModel.self) private var model
        let callsign: String
        @State private var info: CallsignInfo?
        @State private var failure: String?

        var body: some View {
            Group {
                if let info {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(info.callsign).font(.title.weight(.bold))
                        if let person = info.operator { Text([person.name, person.place, person.grid].compactMap { $0 }.joined(separator: " · ")).foregroundStyle(.secondary) }
                    }
                    LabeledContent("Recordings", value: info.totalRecordings.formatted())
                    if let air = info.totalAirtimeSeconds, air > 0 { LabeledContent("Time on the air", value: Format.span(air)) }
                    if let first = info.firstHeard.flatMap(Stamp.date) { LabeledContent("First heard", value: first.formatted(date: .abbreviated, time: .shortened)) }
                    if let last = info.lastHeard.flatMap(Stamp.date) { LabeledContent("Last heard", value: last.formatted(date: .abbreviated, time: .shortened)) }
                } else if let failure { Text("No summary: \(failure)").font(.footnote).foregroundStyle(.secondary) }
                else { ProgressView() }
            }
            .task {
                do { info = try await model.client!.get("/files/callsign/\(callsign)") }
                catch is CancellationError {} catch { failure = error.localizedDescription }
            }
        }
    }

    private struct Latest: View {
        @Environment(AppModel.self) private var model
        let callsign: String
        @State private var items: [Recording]?
        @State private var failure: String?

        var body: some View {
            Section("Recordings") {
                if let items {
                    if items.isEmpty { Text("None yet.").foregroundStyle(.secondary) }
                    ForEach(items) { RecordingLinkRow(recording: $0, list: items) }
                    if items.count == 50 { Button("Show all") { var f = RecordingFilter(); f.callsign = callsign; model.opened = nil; model.show(f) } }
                } else if let failure { Text(failure).foregroundStyle(.secondary) } else { ProgressView() }
            }
            .task {
                do {
                    let page: RecordingPage = try await model.client!.get("/files/browse", ["callsign": callsign, "limit": 50, "include_preview": true, "include_total": false])
                    items = page.items.items
                } catch is CancellationError {} catch { failure = error.localizedDescription }
            }
        }
    }
}
