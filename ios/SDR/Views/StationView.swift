import SwiftUI

struct StationView: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        List {
            Part("Receivers") { try await $0.get("/admin/sdr-health", as: SdrHealth.self) } content: { (health: SdrHealth) in
                Label(health.healthy ? "Hearing signals" : "Quiet", systemImage: health.healthy ? "checkmark.circle.fill" : "exclamationmark.triangle.fill").foregroundStyle(health.healthy ? .green : .orange)
                LabeledContent("Last recording", value: Format.ago(health.lastSeenAt.flatMap(Stamp.date)))
            }
            Part("Radios") { try await $0.get("/admin/radio-status", as: RadioStatus.self) } content: { (status: RadioStatus) in
                ForEach(status.radios.sorted { ($0.lastSeenSeconds ?? .infinity) < ($1.lastSeenSeconds ?? .infinity) }) { radio in
                    LabeledContent(radio.source, value: radio.lastSeenSeconds.map { Format.span($0) + " ago" } ?? "never")
                }
            }
            Part("Waiting work") { try await $0.get("/admin/status", as: AdminStatus.self) } content: { (status: AdminStatus) in
                LabeledContent("Recordings", value: status.totalRecordings?.formatted() ?? "–")
                LabeledContent("To transcribe", value: status.pendingTranscripts?.formatted() ?? "–")
                LabeledContent("To tag", value: status.pendingAiTags?.formatted() ?? "–")
                LabeledContent("To name", value: status.pendingFreqLabel?.formatted() ?? "–")
            }
            Part("Storage") { try await $0.get("/admin/storage", as: Storage.self) } content: { (storage: Storage) in
                if let free = storage.freeBytes, let total = storage.totalBytes, total > 0 {
                    ProgressView(value: Double(total - free), total: Double(total))
                    LabeledContent("Free", value: "\(Format.bytes(free)) of \(Format.bytes(total))")
                }
                LabeledContent("Audio", value: "\(Format.bytes(storage.audioBytes)), \(storage.audioFiles?.formatted() ?? "–") files")
            }
            Part("Repeater list") { try await $0.get("/admin/repeaterbook/status", as: RepeaterBookStatus.self) } content: { (status: RepeaterBookStatus) in
                LabeledContent("Last updated", value: Format.ago(status.lastSuccessAt.flatMap(Stamp.date)))
                if status.blocked == true { Label("RepeaterBook has blocked this server", systemImage: "hand.raised").foregroundStyle(.orange) }
                if let error = status.lastError { Text(error).font(.footnote).foregroundStyle(.secondary) }
            }
            if model.servers.selected?.allowsChanges == true {
                NavigationLink("Frequency names") { LabelsView() }
                Maintenance()
            }
        }
        .navigationTitle("Station status")
    }

    /// One section that loads on its own, since some of these are slow.
    private struct Part<Value, Content: View>: View {
        @Environment(AppModel.self) private var model
        let title: String
        let load: (APIClient) async throws -> Value
        @ViewBuilder let content: (Value) -> Content
        @State private var value: Value?
        @State private var failure: String?
        @State private var attempt = 0

        init(_ title: String, load: @escaping (APIClient) async throws -> Value, @ViewBuilder content: @escaping (Value) -> Content) {
            self.title = title
            self.load = load
            self.content = content
        }

        var body: some View {
            Section(title) {
                if let value { content(value) }
                else if let failure { Button("\(failure) Tap to try again.") { self.failure = nil; attempt += 1 }.font(.footnote) }
                else { ProgressView() }
            }
            .task(id: attempt) {
                guard value == nil else { return }
                do { value = try await load(model.client!) } catch is CancellationError {} catch { failure = error.localizedDescription }
            }
        }
    }
}

private struct Maintenance: View {
    struct Job: Identifiable { let title, question, path: String; var query: [String: Any?] = [:]; var danger = false; var id: String { title } }

    @Environment(AppModel.self) private var model
    @State private var asking: Job?
    @State private var result: String?
    @State private var failure: String?
    @State private var busy = false
    @State private var days = 90

    private let jobs = [
        Job(title: "Update repeater list", question: "Fetch the repeater list from RepeaterBook now?", path: "/admin/sync-repeaters"),
        Job(title: "Retry recordings without words", question: "Transcribe every recording where no words were found again? This can keep the server busy for a long time.", path: "/admin/bulk-retranscribe", query: ["clear_no_speech_only": true]),
        Job(title: "Name unnamed frequencies", question: "Look up names for up to 500 recordings?", path: "/admin/backfill-frequency", query: ["limit": 500]),
        Job(title: "Send daily digest now", question: "Send the digest to everyone who gets it?", path: "/admin/send-digest"),
        Job(title: "Send a test alert", question: "Send a test message through the server's alert channel?", path: "/admin/test-webhook"),
    ]

    var body: some View {
        Section {
            ForEach(jobs) { job in Button(job.title) { asking = job } }
        } header: { HStack { Text("Maintenance"); if busy { ProgressView() } } }
        .disabled(busy)
        .confirmationDialog(asking?.question ?? "", isPresented: Binding { asking != nil } set: { if !$0 { asking = nil } }, titleVisibility: .visible, presenting: asking) { job in
            Button(job.danger ? "Delete" : "Continue", role: job.danger ? .destructive : nil) { run(job) }
        }
        .alert(result ?? "", isPresented: Binding { result != nil } set: { if !$0 { result = nil } }) { Button("OK") {} }
        .failureAlert($failure)
        Section {
            Stepper("Older than \(days) days", value: $days, in: 7...3650, step: days >= 90 ? 30 : 7)
            Button("Delete old recordings", role: .destructive, action: countOld)
        } footer: { Text("Counts them first and asks before deleting.") }
        .disabled(busy)
    }

    private func run(_ job: Job) {
        busy = true
        Task {
            defer { busy = false }
            do {
                let reply: StatusReply = try await model.client!.send("POST", job.path, job.query)
                let count = reply.deleted.map { "\($0.formatted()) recordings were deleted." } ?? reply.cleared.map { "\($0.formatted()) recordings will be tried again." } ?? reply.updated.map { "\($0.formatted()) were named." }
                result = count ?? reply.message ?? "The server accepted this."
            } catch { failure = error.localizedDescription }
        }
    }

    private func countOld() {
        busy = true
        Task {
            defer { busy = false }
            do {
                let reply: StatusReply = try await model.client!.send("POST", "/admin/retention", ["days": days, "dry_run": true])
                let count = reply.matched ?? 0
                if count == 0 { result = "Nothing is older than \(days) days." }
                else { asking = Job(title: "Retention", question: "Delete \(Format.count(count, "recording")) older than \(days) days from the server? This can't be undone.", path: "/admin/retention", query: ["days": days, "dry_run": false], danger: true) }
            } catch { failure = error.localizedDescription }
        }
    }
}

private struct LabelsView: View {
    @Environment(AppModel.self) private var model
    @State private var reload = 0
    @State private var frequency = ""
    @State private var name = ""
    @State private var failure: String?

    var body: some View {
        Loading(reload) {
            try await model.client!.get("/admin/frequency-labels", as: FrequencyLabelList.self).items
        } content: { labels in
            List {
                Section("New name") {
                    TextField("Frequency, MHz", text: $frequency).keyboardType(.decimalPad)
                    TextField("Name", text: $name)
                    Button("Add") {
                        guard let hz = Format.parseFrequency(frequency) else { return }
                        change { try await $0.send("POST", "/admin/frequency-labels", body: ["frequency_hz": Int(hz), "label": name], as: Ignored.self); frequency = ""; name = "" }
                    }.disabled(Format.parseFrequency(frequency) == nil || name.isEmpty)
                }
                Section {
                    if labels.isEmpty { Text("No names yet.").foregroundStyle(.secondary) }
                    ForEach(labels) { label in
                        LabeledContent(label.label, value: Format.frequency(label.frequencyHz))
                            .swipeActions { Button("Delete", role: .destructive) { change { try await $0.send("DELETE", "/admin/frequency-labels/\(label.id)", as: Ignored.self) } } }
                    }
                } footer: { Text("The server uses these names for every new recording on the frequency.") }
            }
        }
        .navigationTitle("Frequency names")
        .failureAlert($failure)
    }

    private func change(_ work: @escaping (APIClient) async throws -> Void) {
        Task { do { try await work(model.client!) } catch { failure = error.localizedDescription }; reload += 1 }
    }
}

struct SettingsView: View {
    @State private var size = 0

    var body: some View {
        List {
            Section { NavigationLink { ServersView() } label: { Label("Servers", systemImage: "server.rack") } }
            Section {
                LabeledContent("Downloaded audio", value: Format.bytes(Int64(size)))
                Button("Clear downloads") { try? FileManager.default.removeItem(at: Self.folder); size = 0 }.disabled(size == 0)
            } footer: { Text("Recordings you play are kept until you clear them or iOS needs the space.") }
            Section { LabeledContent("Version", value: Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "–") }
        }
        .navigationTitle("Settings")
        .task { size = Self.measure() }
    }

    private static let folder = FileManager.default.temporaryDirectory.appending(path: "downloads")
    private static func measure() -> Int {
        let files = FileManager.default.enumerator(at: folder, includingPropertiesForKeys: [.fileSizeKey])
        return (files?.allObjects as? [URL] ?? []).reduce(0) { $0 + ((try? $1.resourceValues(forKeys: [.fileSizeKey]))?.fileSize ?? 0) }
    }
}
