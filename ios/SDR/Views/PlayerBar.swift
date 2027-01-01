import SwiftUI

extension View {
    /// The mini player above the tab bar.
    func playerBar() -> some View { modifier(PlayerBarModifier()) }
}

private struct PlayerBarModifier: ViewModifier {
    @Environment(AppModel.self) private var model
    @State private var expanded = false

    func body(content: Content) -> some View {
        content.safeAreaInset(edge: .bottom, spacing: 0) {
            if let recording = model.player.current {
                PlayerBar(recording: recording) { expanded = true }
            }
        }
        .sheet(isPresented: $expanded) { NowPlaying() }
    }
}

private struct PlayerBar: View {
    @Environment(AppModel.self) private var model
    let recording: Recording
    let open: () -> Void

    var body: some View {
        let player = model.player
        HStack(spacing: 14) {
            Button(action: open) {
                VStack(alignment: .leading, spacing: 1) {
                    Text(recording.title).font(.subheadline.weight(.semibold)).lineLimit(1)
                    Text(player.problem ?? "\(Format.duration(player.position)) of \(Format.duration(player.duration))")
                        .font(.caption).foregroundStyle(player.problem == nil ? Color.secondary : .red).monospacedDigit().lineLimit(1)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .contentShape(.rect)
            }
            .buttonStyle(.plain)
            .accessibilityHint("Opens the player")
            PlayButton(recording: recording).font(.title2)
            Button("Next", systemImage: "forward.fill") { player.next() }.disabled(player.queue.isEmpty)
            Button("Close player", systemImage: "xmark") { player.stop() }.foregroundStyle(.secondary)
        }
        .labelStyle(.iconOnly)
        .padding(.horizontal, 16).padding(.vertical, 10)
        .background(alignment: .bottom) {
            GeometryReader { box in
                Rectangle().fill(.tint).frame(width: box.size.width * progress, height: 2).frame(maxHeight: .infinity, alignment: .top)
            }
        }
        .background(.bar)
        .accessibilityIdentifier("playerBar")
    }

    private var progress: Double { model.player.duration > 0 ? min(1, model.player.position / model.player.duration) : 0 }
}

/// Play or pause one recording, or start it if something else is on.
struct PlayButton: View {
    @Environment(AppModel.self) private var model
    let recording: Recording
    var list: [Recording] = []

    var body: some View {
        let player = model.player, mine = player.current?.id == recording.id
        Button {
            if mine { player.toggle() } else { player.play(recording, in: list) }
        } label: {
            if mine, player.isLoading { ProgressView() }
            else { Label(mine && player.isPlaying ? "Pause" : "Play", systemImage: mine && player.isPlaying ? "pause.fill" : "play.fill") }
        }
        .accessibilityIdentifier("play")
    }
}

struct SpeedMenu: View {
    @Environment(AppModel.self) private var model
    var body: some View {
        @Bindable var player = model.player
        Menu {
            Picker("Speed", selection: $player.rate) {
                ForEach([0.5, 0.75, 1, 1.25, 1.5, 2] as [Float], id: \.self) { Text("\($0.formatted())×") }
            }
        } label: { Text("\(player.rate.formatted())×").font(.subheadline.weight(.semibold)).monospacedDigit() }
            .accessibilityLabel("Speed \(player.rate.formatted())")
    }
}

private struct NowPlaying: View {
    @Environment(AppModel.self) private var model
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            List {
                if let recording = model.player.current {
                    Section {
                        VStack(alignment: .leading, spacing: 4) {
                            Text(recording.title).font(.title2.weight(.bold))
                            Text([Format.mode(recording.mode), Format.frequency(recording.frequencyHz), recording.date?.formatted(date: .abbreviated, time: .standard)]
                                .compactMap { $0 }.joined(separator: " · ")).font(.subheadline).foregroundStyle(.secondary)
                        }
                        AudioControls(recording: recording)
                        if let words = recording.snippet { Text(words) }
                        Button("Open recording", systemImage: "arrow.up.forward.square") {
                            dismiss()
                            model.opened = RecordingLink(id: recording.id)
                        }
                    }
                }
                if !model.player.queue.isEmpty {
                    Section("Up next") {
                        ForEach(model.player.queue) { item in
                            Button { model.player.play(item, in: model.player.queue) } label: { RecordingRow(recording: item) }.foregroundStyle(.primary)
                        }
                    }
                }
            }
            .navigationTitle("Now playing")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } } }
            .onChange(of: model.player.current == nil) { _, gone in if gone { dismiss() } }
        }
        .presentationDetents([.medium, .large])
    }
}

/// The waveform you can drag through, with transport buttons underneath.
struct AudioControls: View {
    @Environment(AppModel.self) private var model
    let recording: Recording
    var list: [Recording] = []
    @State private var peaks: [Float] = []
    @State private var width: CGFloat = 1

    private var mine: Bool { model.player.current?.id == recording.id }
    private var length: Double { mine && model.player.duration > 0 ? model.player.duration : recording.durationSeconds ?? 0 }
    private var position: Double { mine ? model.player.position : 0 }

    var body: some View {
        VStack(spacing: 10) {
            WaveformShape(peaks: peaks, progress: length > 0 ? position / length : 0)
                .frame(height: 64)
                .contentShape(.rect)
                .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { width = $0 }
                .gesture(scrub)
                .accessibilityElement()
                .accessibilityLabel("Position")
                .accessibilityValue("\(Format.duration(position)) of \(Format.duration(length))")
                .accessibilityAdjustableAction { model.player.skip($0 == .increment ? 5 : -5) }
            HStack {
                Text(Format.duration(position))
                Spacer()
                Text(Format.duration(length))
            }
            .font(.caption).monospacedDigit().foregroundStyle(.secondary)
            HStack {
                SpeedMenu().frame(width: 52, alignment: .leading)
                Spacer()
                Button("Back 5 seconds", systemImage: "gobackward.5") { model.player.skip(-5) }.disabled(!mine)
                Spacer()
                PlayButton(recording: recording, list: list).font(.largeTitle).frame(width: 52, height: 44)
                Spacer()
                Button("Forward 5 seconds", systemImage: "goforward.5") { model.player.skip(5) }.disabled(!mine)
                Spacer()
                Button("Next", systemImage: "forward.end.fill") { model.player.next() }
                    .disabled(model.player.queue.isEmpty).frame(width: 52, alignment: .trailing)
            }
            .labelStyle(.iconOnly).buttonStyle(.borderless).font(.title2)
            if mine, let problem = model.player.problem { Text(problem).font(.footnote).foregroundStyle(.red) }
        }
        .padding(.vertical, 4)
        .task(id: recording.id) {
            peaks = []
            guard let wave: Waveform = try? await model.client?.get("/waveform/\(recording.id)") else { return }
            peaks = WaveformShape.reduce(wave.peaks.map { max(abs($0.first ?? 0), abs($0.last ?? 0)) }, to: 120)
        }
    }

    private var scrub: some Gesture {
        DragGesture(minimumDistance: 0, coordinateSpace: .local).onChanged { touch in
            guard mine, length > 0, width > 1 else { return }
            model.player.seek(to: length * min(max(touch.location.x / width, 0), 1))
        }
    }
}

struct WaveformShape: View {
    let peaks: [Float]
    let progress: Double

    /// Squeezes any number of peaks into `count` bars and stretches quiet recordings to full height.
    static func reduce(_ values: [Float], to count: Int) -> [Float] {
        guard !values.isEmpty, let top = values.max(), top > 0 else { return [] }
        let bars = min(count, values.count)
        return (0..<bars).map { i in
            let low = i * values.count / bars, high = max(low + 1, (i + 1) * values.count / bars)
            return values[low..<high].max()! / top
        }
    }

    var body: some View {
        Canvas { context, size in
            let bars = peaks.isEmpty ? [Float](repeating: 0.04, count: 120) : peaks
            let step = size.width / CGFloat(bars.count)
            for (i, peak) in bars.enumerated() {
                let height = max(2, CGFloat(peak) * size.height)
                let box = CGRect(x: CGFloat(i) * step, y: (size.height - height) / 2, width: max(1, step - 1.5), height: height)
                let played = Double(i) / Double(bars.count) < progress
                context.fill(Path(roundedRect: box, cornerRadius: 1), with: .color(played ? .accentColor : .secondary.opacity(0.4)))
            }
        }
    }
}
