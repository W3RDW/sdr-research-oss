import SwiftUI

struct RecordingView: View {
    @State var id: Int
    @Environment(AppModel.self) private var model
    @State private var neighbors: Neighbors?
    @State private var reload = 0

    var body: some View {
        Loading([id, reload]) {
            try await model.client!.get("/files/\(id)", as: Recording.self)
        } content: { recording in
            RecordingDetail(recording: recording) { reload += 1 }.id(recording.id)
        }
        .navigationTitle("Recording")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItemGroup(placement: .topBarTrailing) {
                Button("Earlier", systemImage: "chevron.up") { neighbors?.prevId.map { id = $0 } }.disabled(neighbors?.prevId == nil)
                Button("Later", systemImage: "chevron.down") { neighbors?.nextId.map { id = $0 } }.disabled(neighbors?.nextId == nil)
            }
        }
        .task(id: id) { neighbors = try? await model.client!.get("/files/\(id)/neighbors") }
    }
}

private struct RecordingDetail: View {
    @Environment(AppModel.self) private var model
    @Environment(\.dismiss) private var dismiss
    let recording: Recording
    let reload: () -> Void

    @State private var related: [Recording] = []
    @State private var similar: [Recording] = []
    @State private var editor: Editor?
    @State private var confirming = false
    @State private var failure: String?
    @State private var notice: String?
    @State private var audioFile: URL?

    private enum Editor: String, Identifiable { case transcript = "Transcript", tags = "Tags", notes = "Notes"; var id: Self { self } }
    private var canChange: Bool { model.servers.selected?.allowsChanges == true }

    var body: some View {
        List {
            Section {
                VStack(alignment: .leading, spacing: 4) {
                    Text(recording.title).font(.title2.weight(.bold))
                    Text([Format.mode(recording.mode), BandPlan.describe(recording.frequencyHz), BandPlan.landmark(recording.frequencyHz)]
                        .compactMap { $0 }.joined(separator: " · ")).foregroundStyle(.secondary)
                }
                if recording.isPlayable { AudioControls(recording: recording) }
                if recording.mode == "sstv" { ServerImage(path: "/files/\(recording.id)/image").frame(maxWidth: .infinity) }
            }
            transcript
            if recording.hasSpectrogram == true {
                Section("Spectrogram") { ServerImage(path: "/waveform/\(recording.id)/spectrogram", height: 180).listRowInsets(EdgeInsets()) }
            }
            if !recording.allTags.isEmpty || canChange { tags }
            if recording.notes?.isEmpty == false || canChange {
                Section("Notes") {
                    if let notes = recording.notes, !notes.isEmpty { Text(notes).textSelection(.enabled) }
                    if canChange { Button(recording.notes?.isEmpty == false ? "Edit notes" : "Add notes") { editor = .notes } }
                }
            }
            details
            if let operators = recording.operators, !operators.isEmpty { people(operators) }
            if let repeater = recording.repeater { Section("Repeater") { RepeaterRow(repeater: repeater) } }
            others("Around the same time", related)
            others("Similar words", similar)
            if canChange { maintenance }
        }
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                Menu("Share", systemImage: "square.and.arrow.up") {
                    if let audioFile { ShareLink("Audio", item: audioFile) }
                    else if recording.isPlayable { Button("Audio (loads first)") { Task { await loadAudio() } } }
                    if let words = recording.transcript, !words.isEmpty { ShareLink("Transcript", item: words) }
                    if let link = webLink { ShareLink("Link to the web viewer", item: link) }
                }
            }
        }
        .task {
            audioFile = model.client?.cachedDownload(named: "\(recording.id).wav")
            if let list: RecordingList = try? await model.client!.get("/files/\(recording.id)/related") { related = list.items.items }
            if recording.transcript?.isEmpty == false, let list: RecordingList = try? await model.client!.get("/search/similar/\(recording.id)", ["limit": 10]) {
                similar = list.items.items
            }
        }
        .onChange(of: model.player.isPlaying) { audioFile = model.client?.cachedDownload(named: "\(recording.id).wav") }
        .sheet(item: $editor) { TextEditorSheet(title: $0.rawValue, text: startText($0), save: saver($0)) }
        .confirmationDialog("Delete this recording from the server? This can't be undone.", isPresented: $confirming, titleVisibility: .visible) {
            Button("Delete", role: .destructive) { change { try await $0.send("DELETE", "/files/\(recording.id)", as: Ignored.self); dismiss() } }
        }
        .failureAlert($failure)
        .alert(notice ?? "", isPresented: Binding { notice != nil } set: { if !$0 { notice = nil } }) { Button("OK") {} }
    }

    private var webLink: URL? { model.servers.selected.map { $0.url.appending(path: "player/\(recording.id)") } }

    @ViewBuilder private var transcript: some View {
        Section("Transcript") {
            if let words = recording.transcript, !words.isEmpty { Text(words).textSelection(.enabled) }
            else {
                Text(recording.transcriptReason ?? (recording.transcriptStatus == "pending" ? "Waiting to be transcribed." : "No words were found."))
                    .foregroundStyle(.secondary)
            }
            if let tones = recording.dtmfTones, !tones.isEmpty { LabeledContent("Touch tones", value: tones) }
            if canChange { Button("Edit transcript") { editor = .transcript } }
        }
    }

    private var tags: some View {
        Section("Tags") {
            if !recording.allTags.isEmpty {
                Flow {
                    ForEach(recording.allTags, id: \.self) { tag in
                        let isCall = recording.callsignTags?.contains(tag) == true
                        Button {
                            var filter = RecordingFilter()
                            if isCall { filter.callsign = tag } else { filter.tag = tag }
                            model.opened = nil
                            model.show(filter)
                        } label: { Chip(text: Format.tag(tag), color: isCall ? .blue : .accentColor) }
                            .buttonStyle(.plain)
                    }
                }
            }
            if canChange { Button("Edit tags") { editor = .tags } }
        }
    }

    private var details: some View {
        Section("Details") {
            if let date = recording.date { LabeledContent("Heard", value: date.formatted(date: .abbreviated, time: .standard)) }
            if let hz = recording.frequencyHz {
                NavigationLink(value: Route.frequency(hz)) { LabeledContent("Frequency", value: Format.frequency(hz)) }
                Button(model.isBookmarked(hz) ? "Forget this frequency" : "Save this frequency", systemImage: model.isBookmarked(hz) ? "bookmark.fill" : "bookmark") {
                    model.toggleBookmark(hz, label: recording.title)
                }
            }
            if let signal = recording.signalDb { LabeledContent("Signal", value: "\(signal.formatted(.number.precision(.fractionLength(1)))) dB") }
            if let group = recording.frequencyGroupLabel { LabeledContent("Kind", value: group) }
            if let radio = recording.sourceSdr { LabeledContent("Radio", value: radio) }
            if let name = recording.filename { LabeledContent("File") { Text(name).font(.footnote.monospaced()).textSelection(.enabled) } }
        }
    }

    private func people(_ list: [Operator]) -> some View {
        Section("Operators") {
            ForEach(list, id: \.self) { person in
                if let call = person.callsign {
                    NavigationLink(value: Route.callsign(call)) {
                        VStack(alignment: .leading) {
                            Text(call).font(.subheadline.weight(.semibold))
                            Text([person.name, person.place].compactMap { $0 }.joined(separator: " · ")).font(.caption).foregroundStyle(.secondary)
                        }
                    }
                }
            }
        }
    }

    @ViewBuilder private func others(_ title: String, _ items: [Recording]) -> some View {
        if !items.isEmpty { Section(title) { ForEach(items.prefix(10)) { RecordingLinkRow(recording: $0, list: items) } } }
    }

    private var maintenance: some View {
        Section("Maintenance") {
            Button("Transcribe again") { change(say: "The server will transcribe this again.") { try await $0.send("POST", "/files/\(recording.id)/retranscribe", as: Ignored.self) } }
            Button("Tag again") { change(say: "The server will tag this again.") { try await $0.send("POST", "/files/\(recording.id)/retag", as: Ignored.self) } }
            if recording.mode == "voice" || recording.mode == "cw" {
                let other = recording.mode == "voice" ? "cw" : "voice"
                Button("This is really \(Format.mode(other).lowercased() == "voice" ? "voice" : "Morse")") {
                    change { try await $0.send("PATCH", "/files/\(recording.id)/mode", body: ["mode": other], as: Ignored.self) }
                }
            }
            Button("Delete recording", role: .destructive) { confirming = true }
        }
    }

    private func change(say: String? = nil, _ work: @escaping (APIClient) async throws -> Void) {
        Task {
            do { try await work(model.client!); notice = say; if say == nil { reload() } }
            catch { failure = error.localizedDescription }
        }
    }

    private func loadAudio() async {
        do { audioFile = try await Player.audioFile(for: recording, client: model.client!); notice = "The audio is ready to share." }
        catch { failure = error.localizedDescription }
    }

    private func startText(_ editor: Editor) -> String {
        switch editor {
        case .transcript: recording.transcript ?? ""
        case .tags: (recording.aiTags ?? []).joined(separator: ", ")
        case .notes: recording.notes ?? ""
        }
    }

    private func saver(_ editor: Editor) -> (String) async throws -> Void {
        { text in
            let client = model.client!
            switch editor {
            case .transcript: try await client.send("PATCH", "/files/\(recording.id)", body: ["transcript": text], as: Ignored.self)
            case .tags:
                let tags = text.split(whereSeparator: { $0 == "," || $0 == "\n" }).map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
                try await client.send("PATCH", "/files/\(recording.id)", body: ["ai_tags": tags], as: Ignored.self)
            case .notes: try await client.send("PATCH", "/files/\(recording.id)/notes", body: ["notes": text.isEmpty ? NSNull() : text], as: Ignored.self)
            }
            reload()
        }
    }
}

struct TextEditorSheet: View {
    @Environment(\.dismiss) private var dismiss
    let title: String
    @State var text: String
    let save: (String) async throws -> Void
    @State private var saving = false
    @State private var failure: String?

    var body: some View {
        NavigationStack {
            Form {
                Section { TextEditor(text: $text).frame(minHeight: 160) } footer: { if title == "Tags" { Text("Separate tags with commas.") } }
            }
            .navigationTitle(title)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    if saving { ProgressView() } else {
                        Button("Save") {
                            saving = true
                            Task {
                                do { try await save(text); dismiss() } catch { failure = error.localizedDescription }
                                saving = false
                            }
                        }
                    }
                }
            }
            .failureAlert($failure)
        }
    }
}

/// An image from the server, fetched with the server's sign-in details. Tap to see it full screen.
struct ServerImage: View {
    @Environment(AppModel.self) private var model
    let path: String
    var height: CGFloat?
    @State private var image: UIImage?
    @State private var failure: String?
    @State private var zoomed = false

    var body: some View {
        Group {
            if let image {
                if let height { Image(uiImage: image).resizable().frame(height: height) }
                else { Image(uiImage: image).resizable().scaledToFit() }
            } else if let failure { Text(failure).font(.footnote).foregroundStyle(.secondary).padding() }
            else { ProgressView().frame(maxWidth: .infinity, minHeight: height ?? 120) }
        }
        .onTapGesture { zoomed = image != nil }
        .fullScreenCover(isPresented: $zoomed) { if let image { ZoomedImage(image: image) } }
        .task(id: path) {
            do {
                guard let loaded = UIImage(data: try await model.client!.data(path)) else { failure = "This picture can't be shown."; return }
                image = loaded
            } catch { failure = error.localizedDescription }
        }
    }
}

struct ZoomedImage: View {
    @Environment(\.dismiss) private var dismiss
    let image: UIImage
    @State private var scale = 1.0
    @State private var base = 1.0

    var body: some View {
        GeometryReader { box in
            ScrollView([.horizontal, .vertical]) {
                Image(uiImage: image).resizable().scaledToFit()
                    .frame(width: box.size.width * scale, height: box.size.height * scale)
            }
            .defaultScrollAnchor(.center)
        }
        .background(.black)
        .gesture(MagnifyGesture().onChanged { scale = min(max(base * $0.magnification, 1), 6) }.onEnded { _ in base = scale })
        .overlay(alignment: .topTrailing) {
            Button("Close", systemImage: "xmark.circle.fill") { dismiss() }.labelStyle(.iconOnly).font(.title).tint(.white).padding()
        }
        .overlay(alignment: .topLeading) { ShareLink(item: Image(uiImage: image), preview: SharePreview("Picture", image: Image(uiImage: image))).labelStyle(.iconOnly).font(.title2).tint(.white).padding() }
    }
}
