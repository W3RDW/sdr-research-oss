import SwiftUI

/// Loads something from the server and shows it, with loading, failure, pull to refresh and optional polling.
/// Once something has loaded it stays on screen; a later failure only adds a banner.
struct Loading<Value, Content: View>: View {
    let key: AnyHashable
    var every: Double?
    let load: () async throws -> Value
    @ViewBuilder let content: (Value) -> Content

    @State private var value: Value?
    @State private var failure: String?
    @State private var attempt = 0

    init(_ key: AnyHashable = 0, every: Double? = nil, load: @escaping () async throws -> Value, @ViewBuilder content: @escaping (Value) -> Content) {
        self.key = key
        self.every = every
        self.load = load
        self.content = content
    }

    var body: some View {
        Group {
            if let value { content(value) }
            else if let failure {
                ContentUnavailableView {
                    Label("Couldn't load this", systemImage: "exclamationmark.triangle")
                } description: { Text(failure) } actions: {
                    Button("Try again") { self.failure = nil; attempt += 1 }.buttonStyle(.borderedProminent)
                }
            } else { ProgressView().frame(maxWidth: .infinity, maxHeight: .infinity) }
        }
        .safeAreaInset(edge: .top, spacing: 0) {
            if value != nil, let failure { Banner(text: failure) }
        }
        .task(id: [key, AnyHashable(attempt)]) {
            var wait = every ?? 0
            while !Task.isCancelled {
                let ok = await run()
                guard let every else { return }
                // Everyone using the server shares one request allowance, so back off when it pushes back.
                wait = ok ? every : min(max(wait, every) * 2, 120)
                try? await Task.sleep(for: .seconds(wait))
            }
        }
        .onChange(of: key) { value = nil; failure = nil }
        .refreshable { await run() }
    }

    @discardableResult
    private func run() async -> Bool {
        do {
            let fresh = try await load()
            guard !Task.isCancelled else { return true }
            value = fresh
            failure = nil
            return true
        } catch {
            if !(error is CancellationError), !Task.isCancelled { failure = error.localizedDescription }
            return false
        }
    }
}

struct Banner: View {
    let text: String
    var body: some View {
        Label(text, systemImage: "exclamationmark.triangle.fill")
            .font(.footnote)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal).padding(.vertical, 8)
            .background(.orange.opacity(0.18))
            .background(.bar)
    }
}

struct Chip: View {
    let text: String
    var color: Color = .secondary
    var body: some View {
        Text(text).font(.caption2.weight(.medium)).lineLimit(1)
            .padding(.horizontal, 7).padding(.vertical, 3)
            .background(color.opacity(0.16), in: .capsule)
            .foregroundStyle(color == .secondary ? .secondary : color)
    }
}

/// Lays chips out in rows, wrapping like text.
struct Flow: Layout {
    var spacing: CGFloat = 6

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        arrange(subviews, width: proposal.width ?? .infinity).size
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        for (view, point) in zip(subviews, arrange(subviews, width: bounds.width).points) {
            view.place(at: CGPoint(x: bounds.minX + point.x, y: bounds.minY + point.y), proposal: ProposedViewSize(width: bounds.width, height: nil))
        }
    }

    private func arrange(_ views: Subviews, width: CGFloat) -> (points: [CGPoint], size: CGSize) {
        var points: [CGPoint] = [], x: CGFloat = 0, y: CGFloat = 0, row: CGFloat = 0, widest: CGFloat = 0
        for view in views {
            let size = view.sizeThatFits(ProposedViewSize(width: width, height: nil))
            if x > 0, x + size.width > width { x = 0; y += row + spacing; row = 0 }
            points.append(CGPoint(x: x, y: y))
            x += size.width + spacing
            row = max(row, size.height)
            widest = max(widest, x - spacing)
        }
        return (points, CGSize(width: widest, height: y + row))
    }
}

struct Tile: View {
    let title: String
    let value: String
    var detail: String?
    var color: Color = .primary

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(title).font(.caption).foregroundStyle(.secondary).lineLimit(1).minimumScaleFactor(0.7)
            Text(value).font(.title3.weight(.semibold)).monospacedDigit().foregroundStyle(color).lineLimit(1).minimumScaleFactor(0.6)
            if let detail { Text(detail).font(.caption2).foregroundStyle(.secondary).lineLimit(1) }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(10)
        .background(Color(.secondarySystemGroupedBackground), in: .rect(cornerRadius: 12))
        .accessibilityElement(children: .combine)
    }
}

struct TileGrid<Content: View>: View {
    @ViewBuilder let content: Content
    var body: some View {
        LazyVGrid(columns: [GridItem(.adaptive(minimum: 104), spacing: 8)], spacing: 8) { content }
    }
}

struct RecordingRow: View {
    @Environment(AppModel.self) private var model
    let recording: Recording

    private var isCurrent: Bool { model.player.current?.id == recording.id }

    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            Image(systemName: isCurrent && model.player.isPlaying ? "speaker.wave.2.fill" : Format.modeIcon(recording.mode))
                .font(.subheadline)
                .foregroundStyle(Format.modeColor(recording.mode))
                .frame(width: 32, height: 32)
                .background(Format.modeColor(recording.mode).opacity(0.15), in: .circle)
            VStack(alignment: .leading, spacing: 3) {
                HStack(alignment: .firstTextBaseline) {
                    Text(recording.title).font(.subheadline.weight(.semibold)).lineLimit(1)
                    Spacer(minLength: 8)
                    if let date = recording.date {
                        Text(Calendar.current.isDateInToday(date) ? date.formatted(date: .omitted, time: .shortened)
                             : date.formatted(.dateTime.month(.abbreviated).day().hour().minute()))
                            .font(.caption).foregroundStyle(.secondary).monospacedDigit().lineLimit(1).layoutPriority(1)
                    }
                }
                Text(details).font(.caption).foregroundStyle(.secondary).lineLimit(1)
                if let words = recording.snippet { Text(words).font(.footnote).lineLimit(2) }
                let tags = recording.allTags.prefix(3)
                if !tags.isEmpty {
                    HStack(spacing: 4) { ForEach(Array(tags), id: \.self) { Chip(text: Format.tag($0)) } }
                }
            }
        }
        .contentShape(.rect)
        .accessibilityElement(children: .combine)
    }

    private var details: String {
        var parts = [Format.mode(recording.mode)]
        if recording.frequencyLabel?.contains("MHz") == false, recording.frequencyHz != nil { parts.append(Format.frequency(recording.frequencyHz)) }
        if let length = recording.durationSeconds { parts.append(Format.duration(length)) }
        if let signal = recording.signalDb { parts.append("\(Int(signal.rounded())) dB") }
        if recording.transcriptStatus == "pending" { parts.append("waiting for words") }
        return parts.joined(separator: " · ")
    }
}

/// A recording in a list: tap opens it, swipe or hold plays it.
struct RecordingLinkRow: View {
    @Environment(AppModel.self) private var model
    let recording: Recording
    var list: [Recording] = []

    var body: some View {
        NavigationLink(value: Route.recording(recording.id)) { RecordingRow(recording: recording) }
            .swipeActions(edge: .leading) { if recording.isPlayable { playButton.tint(.green) } }
            .contextMenu {
                if recording.isPlayable { playButton }
                if let hz = recording.frequencyHz {
                    Button("More on this frequency", systemImage: "line.3.horizontal.decrease") { model.show(.near(hz)) }
                    Button(model.isBookmarked(hz) ? "Forget frequency" : "Save frequency", systemImage: "bookmark") {
                        model.toggleBookmark(hz, label: recording.title)
                    }
                }
            }
    }

    private var playButton: some View {
        Button("Play", systemImage: "play.fill") { model.player.play(recording, in: list) }
    }
}

/// Places any screen can push.
enum Route: Hashable {
    case recording(Int), frequency(Double), callsign(String)
}

extension View {
    func routes() -> some View {
        navigationDestination(for: Route.self) { route in
            switch route {
            case let .recording(id): RecordingView(id: id)
            case let .frequency(hz): FrequencyView(hz: hz)
            case let .callsign(name): CallsignView(callsign: name)
            }
        }
    }

    /// Runs a change on the server and shows what went wrong, if anything.
    func failureAlert(_ text: Binding<String?>) -> some View {
        alert("That didn't work", isPresented: Binding(get: { text.wrappedValue != nil }, set: { if !$0 { text.wrappedValue = nil } })) {
            Button("OK") {}
        } message: { Text(text.wrappedValue ?? "") }
    }
}
