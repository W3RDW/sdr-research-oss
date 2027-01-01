import SwiftUI

struct SpectrumView: View {
    @Environment(AppModel.self) private var model
    @State private var picked: String?
    @State private var history: [String: [Spectrum.Capture]] = [:]

    var body: some View {
        NavigationStack {
            Loading(every: 5) {
                let spectrum: Spectrum = try await model.client!.get("/admin/spectrum")
                if spectrum.captures.isEmpty { throw APIError.server(0, spectrum.error ?? "No radio is sending spectrum data right now.") }
                for capture in spectrum.captures where history[capture.id]?.last?.timestamp != capture.timestamp {
                    history[capture.id, default: []].append(capture)
                    if history[capture.id]!.count > 120 { history[capture.id]!.removeFirst() }
                }
                // Open on the busiest radio; after that the choice stays put.
                if picked == nil { picked = spectrum.captures.max { $0.detections.items.count < $1.detections.items.count }?.id }
                return spectrum
            } content: { spectrum in
                let capture = spectrum.captures.first { $0.id == picked } ?? spectrum.captures[0]
                List {
                    if spectrum.captures.count > 1 {
                        Picker("Radio", selection: Binding { capture.id } set: { picked = $0 }) { ForEach(spectrum.captures.sorted { $0.id < $1.id }) { Text($0.id) } }
                            .pickerStyle(.segmented).listRowBackground(Color.clear).listRowInsets(EdgeInsets())
                    }
                    Section {
                        SpectrumPlot(capture: capture).frame(height: 190)
                        Waterfall(history: history[capture.id] ?? [], range: capture.range).frame(height: 190)
                            .overlay {
                                if !(history[capture.id] ?? []).contains(where: { $0.detections.items.contains { capture.range.contains($0.frequencyHz) } }) {
                                    Text("Nothing heard here yet").font(.footnote).foregroundStyle(.white.opacity(0.7))
                                }
                            }
                    } header: {
                        Text("\(Format.frequency(capture.range.lowerBound)) – \(Format.frequency(capture.range.upperBound))")
                    } footer: {
                        Text(capture.stale == true ? "This radio last reported \(Format.span(capture.ageSeconds ?? 0)) ago."
                             : "The server reports the signals it detects, not the raw spectrum. The lower chart builds up while this screen is open.")
                    }
                    signals(capture)
                }
            }
            .navigationTitle("Spectrum")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .topBarLeading) { ServerMenu() } }
            .routes()
        }
    }

    private func signals(_ capture: Spectrum.Capture) -> some View {
        let sorted = capture.detections.items.sorted { $0.powerDb > $1.powerDb }
        return Section(Format.count(sorted.count, "signal") + " now") {
            ForEach(sorted.prefix(40), id: \.self) { signal in
                NavigationLink(value: Route.frequency(signal.frequencyHz)) {
                    HStack {
                        VStack(alignment: .leading) {
                            Text(Format.frequency(signal.frequencyHz)).monospacedDigit()
                            Text([signal.mode, BandPlan.describe(signal.frequencyHz), BandPlan.landmark(signal.frequencyHz)].compactMap { $0 }.joined(separator: " · "))
                                .font(.caption).foregroundStyle(.secondary)
                        }
                        Spacer()
                        if signal.recording == true { Image(systemName: "record.circle").foregroundStyle(.red).accessibilityLabel("Recording") }
                        Text("\(Int(signal.powerDb.rounded())) dB").font(.footnote).monospacedDigit().foregroundStyle(.secondary)
                    }
                }
            }
        }
    }
}

private struct SpectrumPlot: View {
    let capture: Spectrum.Capture

    var body: some View {
        Canvas { context, size in
            let range = capture.range, width = range.upperBound - range.lowerBound
            func x(_ hz: Double) -> CGFloat { CGFloat((hz - range.lowerBound) / width) * size.width }
            let bottom = size.height - 18, powers = capture.detections.items.map(\.powerDb)
            let floor = min(0, powers.min() ?? 0), top = max(30, (powers.max() ?? 30) + 5)
            for segment in BandPlan.segments(in: range) {
                let left = max(0, x(segment.low)), right = min(size.width, x(segment.high))
                context.fill(Path(CGRect(x: left, y: 0, width: right - left, height: bottom)), with: .color(segment.kind.color.opacity(0.09)))
                if right - left > 46 {
                    context.draw(Text(segment.label).font(.system(size: 9)).foregroundStyle(.secondary), in: CGRect(x: left + 3, y: 2, width: right - left - 6, height: 12))
                }
            }
            for step in 0...4 {
                let hz = range.lowerBound + width * Double(step) / 4
                let anchor: UnitPoint = step == 0 ? .bottomLeading : step == 4 ? .bottomTrailing : .bottom
                context.draw(Text(String(format: "%.2f", hz / 1e6)).font(.system(size: 9)).foregroundStyle(.secondary), at: CGPoint(x: x(hz), y: size.height), anchor: anchor)
            }
            context.stroke(Path { $0.move(to: CGPoint(x: 0, y: bottom)); $0.addLine(to: CGPoint(x: size.width, y: bottom)) }, with: .color(.secondary.opacity(0.4)))
            for signal in capture.detections.items {
                let height = CGFloat((signal.powerDb - floor) / (top - floor)) * (bottom - 16)
                let w = max(2, CGFloat((signal.bandwidthHz ?? 0) / width) * size.width)
                context.fill(Path(CGRect(x: x(signal.frequencyHz) - w / 2, y: bottom - height, width: w, height: height)), with: .color(signal.recording == true ? .red : .accentColor))
            }
        }
        .accessibilityLabel("\(Format.count(capture.detections.items.count, "signal")) between \(Format.frequency(capture.range.lowerBound)) and \(Format.frequency(capture.range.upperBound))")
    }
}

private struct Waterfall: View {
    let history: [Spectrum.Capture]
    let range: ClosedRange<Double>

    var body: some View {
        Canvas { context, size in
            context.fill(Path(CGRect(origin: .zero, size: size)), with: .color(Color(white: 0.06)))
            let row: CGFloat = 4, width = range.upperBound - range.lowerBound
            for (age, capture) in history.reversed().enumerated() {
                let y = CGFloat(age) * row
                if y > size.height { break }
                for signal in capture.detections.items where range.contains(signal.frequencyHz) {
                    let w = max(2, CGFloat((signal.bandwidthHz ?? 0) / width) * size.width)
                    let x = CGFloat((signal.frequencyHz - range.lowerBound) / width) * size.width
                    context.fill(Path(CGRect(x: x - w / 2, y: y, width: w, height: row)), with: .color(Self.color(signal.powerDb)))
                }
            }
        }
        .clipShape(.rect(cornerRadius: 6))
        .accessibilityLabel("Signals over the last few minutes")
    }

    /// Dark blue through yellow to white, 5 to 40 dB.
    static func color(_ db: Double) -> Color {
        let t = min(max((db - 5) / 35, 0), 1)
        return Color(hue: 0.62 - 0.5 * t, saturation: t > 0.85 ? 0.4 : 0.9, brightness: 0.45 + 0.55 * t)
    }
}
