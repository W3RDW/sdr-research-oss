import AVFoundation
import MediaPlayer
import Observation

/// Plays recordings one after another and keeps going with the screen locked.
@MainActor @Observable
final class Player: NSObject {
    private(set) var current: Recording?
    private(set) var isPlaying = false
    private(set) var isLoading = false
    private(set) var problem: String?
    private(set) var duration = 0.0
    private(set) var queue: [Recording] = []
    var position = 0.0
    var rate: Float = UserDefaults.standard.object(forKey: "playbackRate") as? Float ?? 1 {
        didSet {
            UserDefaults.standard.set(rate, forKey: "playbackRate")
            audio?.rate = rate
            publish()
        }
    }

    /// The live scanner keeps the audio session open between transmissions so iOS doesn't suspend the app.
    var scannerIsOn = false { didSet { scannerChanged() } }

    @ObservationIgnored private var client: APIClient?
    @ObservationIgnored private var audio: AVAudioPlayer?
    @ObservationIgnored private var silence: AVAudioPlayer?
    @ObservationIgnored private var history: [Recording] = []
    @ObservationIgnored private var loading: Task<Void, Never>?
    @ObservationIgnored private var ticker: Task<Void, Never>?
    @ObservationIgnored private var commandsReady = false
    @ObservationIgnored private var resumeAfterInterruption = false

    func use(_ client: APIClient?) {
        stop()
        history = []
        scannerIsOn = false
        self.client = client
    }

    /// Plays one recording; whatever follows it in `list` plays afterwards.
    func play(_ recording: Recording, in list: [Recording] = []) {
        if let index = list.firstIndex(where: { $0.id == recording.id }) {
            queue = Array(list[(index + 1)...].filter(\.isPlayable).prefix(50))
        } else { queue = [] }
        start(recording)
    }

    /// Adds a fresh transmission for the scanner; plays at once when nothing else is on.
    func enqueue(_ recording: Recording) {
        guard recording.isPlayable, recording.id != current?.id, !queue.contains(where: { $0.id == recording.id }) else { return }
        if current == nil || (!isPlaying && !isLoading && position >= duration) { start(recording) }
        else {
            queue.append(recording)
            if queue.count > 20 { queue.removeFirst() } // stay close to live
        }
    }

    func toggle() {
        guard let audio else {
            if let current { start(current) }
            return
        }
        if audio.isPlaying { audio.pause() } else {
            if audio.currentTime >= audio.duration - 0.05 { audio.currentTime = 0 }
            activateSession()
            audio.play()
        }
        sync()
    }

    func seek(to seconds: Double) {
        guard let audio else { return }
        audio.currentTime = min(max(0, seconds), audio.duration)
        sync()
    }

    func skip(_ seconds: Double) { seek(to: (audio?.currentTime ?? 0) + seconds) }

    func next() {
        guard !queue.isEmpty else { return }
        start(queue.removeFirst())
    }

    func previous() {
        if position > 3 || history.count < 2 { seek(to: 0); return }
        history.removeLast()
        if let current { queue.insert(current, at: 0) }
        start(history.removeLast())
    }

    func stop() {
        loading?.cancel()
        audio?.stop()
        audio = nil
        queue = []
        current = nil
        isPlaying = false
        isLoading = false
        problem = nil
        position = 0
        duration = 0
        ticker?.cancel()
        MPNowPlayingInfoCenter.default().nowPlayingInfo = nil
        if !scannerIsOn { try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation) }
    }

    private func start(_ recording: Recording) {
        guard let client else { return }
        loading?.cancel()
        audio?.stop()
        audio = nil
        current = recording
        problem = nil
        position = 0
        duration = recording.durationSeconds ?? 0
        isPlaying = false
        isLoading = true
        history.append(recording)
        if history.count > 50 { history.removeFirst() }
        loading = Task {
            do {
                let file = try await Self.audioFile(for: recording, client: client)
                try Task.checkCancellation()
                activateSession()
                let audio = try AVAudioPlayer(contentsOf: file)
                audio.delegate = self
                audio.enableRate = true
                audio.rate = rate
                audio.play()
                self.audio = audio
                duration = audio.duration
                isLoading = false
                sync()
            } catch is CancellationError {
            } catch {
                isLoading = false
                problem = error is APIError ? error.localizedDescription : "This recording can't be played."
                publish()
                if scannerIsOn { next() }
            }
        }
    }

    /// The server's stream is a complete WAV file, and a few hundred KB, so it's fetched whole.
    nonisolated static func audioFile(for recording: Recording, client: APIClient) async throws -> URL {
        let name = "\(recording.id).wav"
        if let ready = client.cachedDownload(named: name) { return ready }
        return try await client.download("/files/\(recording.id)/stream", to: name)
    }

    private func sync() {
        isPlaying = audio?.isPlaying ?? false
        position = audio?.currentTime ?? position
        ticker?.cancel()
        if isPlaying {
            ticker = Task { [weak self] in
                while !Task.isCancelled {
                    try? await Task.sleep(for: .milliseconds(100))
                    guard let self, !Task.isCancelled, let audio = self.audio, audio.isPlaying else { return }
                    self.position = audio.currentTime
                }
            }
        }
        publish()
    }

    // MARK: Session, lock screen and remote controls

    private func activateSession() {
        prepareCommands()
        let session = AVAudioSession.sharedInstance()
        try? session.setCategory(.playback, mode: .spokenAudio)
        try? session.setActive(true)
    }

    private func scannerChanged() {
        if scannerIsOn {
            activateSession()
            silence = try? AVAudioPlayer(data: Self.silentWAV)
            silence?.numberOfLoops = -1
            silence?.play()
        } else {
            silence?.stop()
            silence = nil
            if !isPlaying { try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation) }
        }
    }

    /// One second of silence, 8 kHz mono.
    private static let silentWAV: Data = {
        func bytes(_ value: UInt32) -> [UInt8] { (0..<4).map { UInt8(truncatingIfNeeded: value >> (8 * $0)) } }
        let count: UInt32 = 16_000
        var data = Data("RIFF".utf8) + bytes(36 + count) + Data("WAVEfmt ".utf8) + bytes(16)
        data += [1, 0, 1, 0] + bytes(8000) + bytes(16_000) + [2, 0, 16, 0]
        return data + Data("data".utf8) + bytes(count) + Data(count: Int(count))
    }()

    private func publish() {
        guard let current else { return }
        MPNowPlayingInfoCenter.default().nowPlayingInfo = [
            MPMediaItemPropertyTitle: current.title,
            MPMediaItemPropertyArtist: [Format.mode(current.mode), current.date?.formatted(date: .abbreviated, time: .shortened)]
                .compactMap { $0 }.joined(separator: " · "),
            MPMediaItemPropertyPlaybackDuration: duration,
            MPNowPlayingInfoPropertyElapsedPlaybackTime: audio?.currentTime ?? 0,
            MPNowPlayingInfoPropertyPlaybackRate: isPlaying ? Double(rate) : 0,
        ]
    }

    private func prepareCommands() {
        guard !commandsReady else { return }
        commandsReady = true
        let center = MPRemoteCommandCenter.shared()
        func on(_ command: MPRemoteCommand, _ action: @escaping @MainActor (Player) -> Void) {
            command.addTarget { [weak self] _ in
                Task { @MainActor in self.map(action) }
                return .success
            }
        }
        on(center.playCommand) { if !$0.isPlaying { $0.toggle() } }
        on(center.pauseCommand) { if $0.isPlaying { $0.toggle() } }
        on(center.togglePlayPauseCommand) { $0.toggle() }
        on(center.nextTrackCommand) { $0.next() }
        on(center.previousTrackCommand) { $0.previous() }
        center.changePlaybackPositionCommand.addTarget { [weak self] event in
            guard let time = (event as? MPChangePlaybackPositionCommandEvent)?.positionTime else { return .commandFailed }
            Task { @MainActor in self?.seek(to: time) }
            return .success
        }
        let notes = NotificationCenter.default
        notes.addObserver(forName: AVAudioSession.interruptionNotification, object: nil, queue: .main) { [weak self] note in
            let began = (note.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt) == AVAudioSession.InterruptionType.began.rawValue
            let resume = AVAudioSession.InterruptionOptions(rawValue: note.userInfo?[AVAudioSessionInterruptionOptionKey] as? UInt ?? 0).contains(.shouldResume)
            MainActor.assumeIsolated { self?.interrupted(began: began, resume: resume) }
        }
        notes.addObserver(forName: AVAudioSession.routeChangeNotification, object: nil, queue: .main) { [weak self] note in
            // Headphones came out: pause instead of blasting the speaker.
            guard (note.userInfo?[AVAudioSessionRouteChangeReasonKey] as? UInt) == AVAudioSession.RouteChangeReason.oldDeviceUnavailable.rawValue else { return }
            MainActor.assumeIsolated { self?.audio?.pause(); self?.sync() }
        }
    }

    private func interrupted(began: Bool, resume: Bool) {
        if began { resumeAfterInterruption = isPlaying; sync(); return }
        activateSession()
        silence?.play()
        if resume, resumeAfterInterruption { audio?.play() }
        sync()
    }
}

extension Player: AVAudioPlayerDelegate {
    nonisolated func audioPlayerDidFinishPlaying(_ player: AVAudioPlayer, successfully flag: Bool) {
        Task { @MainActor in
            guard player === self.audio else { return }
            self.sync()
            self.position = self.duration
            self.next()
        }
    }
}
