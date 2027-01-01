import Foundation
import Observation

/// What the scanner listens for.
struct ScannerFilter: Codable, Equatable {
    var modes: Set<String> = ["voice"]
    var bands: Set<String> = []
    var skipWeatherRadio = true
    var minimumSeconds = 1.0

    func accepts(_ recording: Recording) -> Bool {
        guard recording.isPlayable, modes.contains(recording.mode) else { return false }
        if let length = recording.durationSeconds, length < minimumSeconds { return false }
        if skipWeatherRadio && recording.isWeatherRadio { return false }
        return bands.isEmpty || BandPlan.band(recording.frequencyHz).map { bands.contains($0.name) } ?? false
    }
}

/// The server's stream of new recordings.
@MainActor @Observable
final class Live {
    enum Status: Equatable { case connecting, connected, waiting(String) }

    private(set) var status = Status.connecting
    private(set) var events: [Recording] = []
    private(set) var count = 0
    var filter: ScannerFilter {
        didSet { UserDefaults.standard.set(try? JSONEncoder().encode(filter), forKey: "scannerFilter") }
    }

    @ObservationIgnored private var task: Task<Void, Never>?
    @ObservationIgnored private let player: Player

    init(player: Player) {
        self.player = player
        filter = UserDefaults.standard.data(forKey: "scannerFilter")
            .flatMap { try? JSONDecoder().decode(ScannerFilter.self, from: $0) } ?? ScannerFilter()
    }

    func start(_ client: APIClient) {
        stop()
        status = .connecting
        task = Task {
            var delay = 2.0
            while !Task.isCancelled {
                do {
                    for try await data in client.events(["include_weather": true]) {
                        if status != .connected { status = .connected }
                        delay = 2
                        guard let data, let recording = try? APIClient.decoder.decode(Recording.self, from: data) else { continue }
                        receive(recording)
                    }
                    if Task.isCancelled { return }
                    status = .waiting("The live connection closed.")
                } catch is CancellationError { return }
                catch { status = .waiting(error.localizedDescription) }
                try? await Task.sleep(for: .seconds(delay))
                delay = min(delay * 2, 60)
                if !Task.isCancelled, case .waiting = status {} else { return }
            }
        }
    }

    func stop() {
        task?.cancel()
        task = nil
    }

    func reset() {
        stop()
        events = []
        count = 0
        status = .connecting
    }

    func receive(_ recording: Recording) {
        // The scanner can opt into broadcasts without filling the Live list.
        if player.scannerIsOn, filter.accepts(recording) { player.enqueue(recording) }
        guard !recording.isWeatherRadio else { return }
        count += 1
        // Updates to a recording already in the list replace it.
        if let index = events.firstIndex(where: { $0.id == recording.id }) { events[index] = recording }
        else { events.insert(recording, at: 0) }
        if events.count > 200 { events.removeLast(events.count - 200) }
    }
}
