import SwiftUI

@MainActor @Observable
final class RecordingsList {
    private(set) var items: [Recording] = []
    private(set) var total: Int?
    private(set) var hasMore = true
    private(set) var isLoading = false
    private(set) var failure: String?
    @ObservationIgnored private var page = 1
    @ObservationIgnored private var generation = 0

    func reload(_ client: APIClient, _ filter: RecordingFilter) async {
        generation += 1
        page = 1
        hasMore = true
        isLoading = false
        await more(client, filter)
    }

    func more(_ client: APIClient, _ filter: RecordingFilter) async {
        guard hasMore, !isLoading else { return }
        isLoading = true
        failure = nil
        let mine = generation, wanted = page
        defer { if mine == generation { isLoading = false } }
        do {
            var query = filter.query()
            query["page"] = wanted
            query["limit"] = 50
            query["include_preview"] = true
            query["include_total"] = wanted == 1
            let result: RecordingPage = try await client.get("/files/browse", query)
            guard mine == generation else { return }
            if wanted == 1 { items = []; total = result.total }
            // New recordings push older ones onto the next page, so drop repeats.
            let known = Set(items.map(\.id))
            items += result.items.items.filter { !known.contains($0.id) }
            hasMore = result.hasMore ?? (result.items.items.count == 50)
            page = wanted + 1
        } catch {
            if mine == generation, !(error is CancellationError) { failure = error.localizedDescription }
        }
    }

    func remove(_ ids: Set<Int>) {
        items.removeAll { ids.contains($0.id) }
        total = total.map { max(0, $0 - ids.count) }
    }
}

struct RecordingsView: View {
    @Environment(AppModel.self) private var model
    @State private var list = RecordingsList()
    @State private var filter = RecordingFilter()
    @State private var search = ""
    @State private var filtering = false
    @State private var selection = Set<Int>()
    @State private var editing = EditMode.inactive
    @State private var confirming = false
    @State private var failure: String?
    @State private var export: URL?
    @State private var exporting = false

    private var canChange: Bool { model.servers.selected?.allowsChanges == true }

    var body: some View {
        NavigationStack {
            List(selection: $selection) {
                ForEach(list.items) { recording in
                    RecordingLinkRow(recording: recording, list: list.items)
                        .swipeActions(edge: .trailing) {
                            if canChange { Button("Delete", systemImage: "trash", role: .destructive) { selection = [recording.id]; confirming = true } }
                        }
                        .onAppear {
                            if recording.id == list.items.suffix(10).first?.id { Task { await list.more(model.client!, filter) } }
                        }
                }
                if let failure = list.failure, !list.items.isEmpty {
                    Button("\(failure) Tap to try again.") { Task { await list.more(model.client!, filter) } }.font(.footnote)
                } else if list.hasMore, !list.items.isEmpty { HStack { Spacer(); ProgressView(); Spacer() } }
            }
            .listStyle(.plain)
            .overlay { placeholder }
            .safeAreaInset(edge: .top, spacing: 0) { modes }
            .navigationTitle(title)
            .navigationBarTitleDisplayMode(.inline)
            .searchable(text: $search, prompt: "Words, callsigns, file names")
            .onSubmit(of: .search) { filter.text = search }
            .onChange(of: search) { if search.isEmpty { filter.text = "" } }
            .environment(\.editMode, $editing)
            .toolbar { toolbar }
            .task(id: filter) { await list.reload(model.client!, filter) }
            .refreshable { await list.reload(model.client!, filter) }
            .sheet(isPresented: $filtering) { FilterSheet(filter: filter) { filter = $0; search = $0.text } }
            .sheet(isPresented: Binding { export != nil } set: { if !$0 { export = nil } }) { if let export { ShareSheet(items: [export]) } }
            .confirmationDialog("Delete \(selection.count) recording\(selection.count == 1 ? "" : "s") from the server? This can't be undone.",
                                isPresented: $confirming, titleVisibility: .visible) {
                Button("Delete", role: .destructive, action: delete)
            }
            .failureAlert($failure)
            .onAppear(perform: takeRequest)
            .onChange(of: model.requestedFilter) { takeRequest() }
            .routes()
        }
    }

    private var title: String { list.total.map { "\($0.formatted()) recordings" } ?? "Recordings" }

    private var modes: some View {
        Picker("Mode", selection: $filter.mode) {
            Text("All").tag(String?.none)
            Text("Voice").tag(String?("voice"))
            Text("Morse").tag(String?("cw"))
            Text("APRS").tag(String?("aprs"))
            Text("SSTV").tag(String?("sstv"))
        }
        .pickerStyle(.segmented)
        .padding(.horizontal).padding(.vertical, 8)
        .background(.bar)
    }

    @ViewBuilder private var placeholder: some View {
        if list.items.isEmpty {
            if let failure = list.failure {
                ContentUnavailableView {
                    Label("Couldn't load recordings", systemImage: "exclamationmark.triangle")
                } description: { Text(failure) } actions: {
                    Button("Try again") { Task { await list.reload(model.client!, filter) } }.buttonStyle(.borderedProminent)
                }
            } else if list.hasMore { ProgressView() }
            else {
                ContentUnavailableView {
                    Label("No recordings", systemImage: "waveform.slash")
                } description: { Text("Nothing matches these filters.") } actions: {
                    if filter != RecordingFilter() { Button("Clear filters") { filter = RecordingFilter(); search = "" } }
                }
            }
        }
    }

    @ToolbarContentBuilder private var toolbar: some ToolbarContent {
        ToolbarItem(placement: .topBarLeading) {
            if editing.isEditing { Button("Done") { editing = .inactive; selection = [] } }
            else { ServerMenu() }
        }
        ToolbarItemGroup(placement: .topBarTrailing) {
            if editing.isEditing {
                Button("Delete", systemImage: "trash", role: .destructive) { confirming = true }.disabled(selection.isEmpty)
            } else {
                Button("Filters", systemImage: filter.count > 0 ? "line.3.horizontal.decrease.circle.fill" : "line.3.horizontal.decrease.circle") { filtering = true }
                    .accessibilityValue("\(filter.count) on")
                Menu("Actions", systemImage: "ellipsis.circle") {
                    Button("Play all", systemImage: "play.fill") {
                        if let first = list.items.first(where: \.isPlayable) { model.player.play(first, in: list.items) }
                    }
                    Button("Export as ZIP", systemImage: "square.and.arrow.up", action: exportZip).disabled(exporting)
                    if canChange { Button("Select", systemImage: "checkmark.circle") { editing = .active } }
                }
            }
        }
    }

    private func takeRequest() {
        guard let wanted = model.requestedFilter else { return }
        model.requestedFilter = nil
        filter = wanted
        search = wanted.text
    }

    private func delete() {
        let ids = selection
        Task {
            do {
                if ids.count == 1, let id = ids.first { try await model.client!.send("DELETE", "/files/\(id)", as: Ignored.self) }
                else { try await model.client!.send("POST", "/files/bulk-delete", body: ["ids": Array(ids)], as: Ignored.self) }
                list.remove(ids)
                editing = .inactive
            } catch { failure = error.localizedDescription }
            selection = []
        }
    }

    /// The server's export knows fewer filters than browsing does, so refuse rather than hand over the wrong set.
    private func exportZip() {
        let query = filter.query().filter { $0.value != nil }
        let supported: Set = ["mode", "frequency_min", "frequency_max", "date_from", "date_to", "tag"]
        guard Set(query.keys).isSubset(of: supported) else {
            failure = "The server can only export by mode, frequency, date and tag. Clear the other filters first."
            return
        }
        exporting = true
        Task {
            defer { exporting = false }
            do { export = try await model.client!.download("/files/export-zip", query.merging(["limit": 200]) { $1 }, to: "recordings.zip", timeout: 300) }
            catch { failure = error.localizedDescription }
        }
    }
}

struct ShareSheet: UIViewControllerRepresentable {
    let items: [Any]
    func makeUIViewController(context: Context) -> UIActivityViewController { UIActivityViewController(activityItems: items, applicationActivities: nil) }
    func updateUIViewController(_ controller: UIActivityViewController, context: Context) {}
}

struct FilterSheet: View {
    @Environment(\.dismiss) private var dismiss
    @State var filter: RecordingFilter
    let apply: (RecordingFilter) -> Void

    var body: some View {
        NavigationStack {
            Form {
                Section("When") {
                    Picker("Period", selection: $filter.period) { ForEach(RecordingFilter.Period.allCases) { Text($0.rawValue) } }
                    if filter.period == .custom {
                        DatePicker("From", selection: $filter.from)
                        DatePicker("To", selection: $filter.to, in: filter.from...)
                    }
                }
                Section("Frequency") {
                    Picker("Band", selection: $filter.band) {
                        Text("Any").tag(String?.none)
                        ForEach(BandPlan.bands) { Text($0.name).tag(String?($0.name)) }
                    }
                    HStack {
                        TextField("From, MHz", text: $filter.lowMHz)
                        Text("–").foregroundStyle(.secondary)
                        TextField("To, MHz", text: $filter.highMHz)
                    }
                    .keyboardType(.decimalPad)
                }
                Section("Contents") {
                    TextField("Callsign", text: $filter.callsign).textInputAutocapitalization(.characters).autocorrectionDisabled()
                    TextField("Tag", text: $filter.tag).textInputAutocapitalization(.never).autocorrectionDisabled()
                    Picker("Transcript", selection: $filter.transcript) { ForEach(RecordingFilter.Transcript.allCases) { Text($0.rawValue) } }
                    Stepper(filter.minimumSeconds == 0 ? "Any length" : "At least \(filter.minimumSeconds) s", value: $filter.minimumSeconds, in: 0...120, step: 5)
                    Toggle("Only with audio", isOn: $filter.audioOnly)
                }
                Button("Clear filters", role: .destructive) { filter = RecordingFilter() }
            }
            .navigationTitle("Filters")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) { Button("Show") { apply(filter); dismiss() } }
            }
        }
    }
}
