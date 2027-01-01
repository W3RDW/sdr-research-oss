import CoreLocation
import XCTest
@testable import SDR

final class ModelTests: XCTestCase {
    private func load<T: Decodable>(_ name: String, as type: T.Type = T.self) throws -> T {
        try APIClient.decoder.decode(T.self, from: Fixture.data(name))
    }

    /// Every answer here came from a real server, so a model that can't read one is a bug in the app.
    func testReadsEveryAnswer() throws {
        let file: Recording = try load("file")
        XCTAssertEqual(file.transcript, "Sample text")
        XCTAssertNotNil(file.repeater)
        XCTAssertNotNil(file.date)
        let page: RecordingPage = try load("browse")
        XCTAssertEqual(page.items.items.count, 3)
        XCTAssertEqual(page.hasMore, true)
        let day: RecentDay = try load("recent")
        XCTAssertFalse(day.feeds.voice!.items.isEmpty)
        XCTAssertFalse(try load("search", as: RecordingPage.self).items.items.isEmpty)
        _ = try load("related", as: RecordingList.self)
        _ = try load("similar", as: RecordingList.self)
        XCTAssertNotNil(try load("neighbors", as: Neighbors.self).prevId)
        XCTAssertEqual(try load("waveform", as: Waveform.self).peaks.first?.count, 2)

        XCTAssertEqual(try load("repeaters", as: RepeaterPage.self).items.items.count, 3)
        let stats: FrequencyStats = try load("freqstats")
        XCTAssertFalse(stats.dailyLast30.isEmpty)
        XCTAssertNotNil(stats.dailyLast30.first?.day)
        XCTAssertEqual(try load("activity", as: Activity.self).series.first?.data.count, 24)
        XCTAssertFalse(try load("tags", as: TagList.self).tags.isEmpty)
        _ = try load("freq_labels", as: FrequencyLabelList.self)
        _ = try load("lookup", as: CallsignSearch.self)

        XCTAssertNotNil(try load("aprs_stations", as: AprsStations.self).stations.items.first?.latitude)
        XCTAssertFalse(try load("aprs_packets", as: AprsPackets.self).packets.items.isEmpty)
        XCTAssertFalse(try load("aprs_tracks", as: AprsTracks.self).tracks.items.isEmpty)
        _ = try load("aprs_voice", as: VoiceStations.self)
        XCTAssertFalse(try load("aircraft", as: AircraftList.self).aircraft.items.isEmpty)
        XCTAssertEqual(try load("ais", as: VesselList.self).available, false)
        XCTAssertNotNil(try load("station", as: StationCenter.self).latitude)

        XCTAssertFalse(try load("spectrum", as: Spectrum.self).captures[0].detections.items.isEmpty)
        _ = try load("spots_stats", as: SpotStats.self)
        _ = try load("spots_browse", as: SpotPage.self)
        _ = try load("spots_map", as: SpotMap.self)
        let conditions = try XCTUnwrap(load("propagation", as: Propagation.self).bandConditions)
        XCTAssertEqual(conditions.sunspots?.text, "74")
        XCTAssertEqual(conditions.bands?["80m-40m"]?.night, "Good")
        XCTAssertEqual(try load("satpasses", as: SatellitePasses.self).satellites.items.count, 9)
        XCTAssertFalse(try load("feeds", as: ActivityFeeds.self).pota!.items.isEmpty)

        _ = try load("wx_alerts", as: WeatherAlerts.self)
        XCTAssertNotNil(try load("wx_metars", as: Metars.self).metars.items.first?.tempF)
        XCTAssertNotNil(try load("wx_forecast", as: Forecast.self).periods.items.first?.temp)
        XCTAssertFalse(try load("wx_reports", as: StormReports.self).reports.items.isEmpty)
        _ = try load("wx_md", as: Discussions.self)

        XCTAssertFalse(try load("alerts", as: AlertList.self).items.items.isEmpty)
        XCTAssertFalse(try load("alert_rules", as: AlertRuleList.self).items.isEmpty)
        XCTAssertFalse(try load("dryrun", as: AlertDryRun.self).matches.items.isEmpty)
        _ = try load("admin_status", as: AdminStatus.self)
        _ = try load("sdr_health", as: SdrHealth.self)
        XCTAssertEqual(try load("radio_status", as: RadioStatus.self).radios.count, 2)
        XCTAssertNotNil(try load("storage", as: Storage.self).freeBytes)
        _ = try load("rb_status", as: RepeaterBookStatus.self)
    }

    func testOneBadRowDoesNotLoseTheRest() throws {
        let json = #"{"items":[{"id":1,"mode":"voice"},{"id":"broken"},{"id":2,"mode":"cw"}]}"#
        XCTAssertEqual(try APIClient.decoder.decode(RecordingPage.self, from: Data(json.utf8)).items.items.map(\.id), [1, 2])
    }

    func testAltitudeCanBeWords() throws {
        let json = #"{"aircraft":[{"hex":"a1","alt_baro":"ground"},{"hex":"a2","alt_baro":35000}]}"#
        let list = try APIClient.decoder.decode(AircraftList.self, from: Data(json.utf8)).aircraft.items
        XCTAssertNil(list[0].altBaro?.number)
        XCTAssertEqual(list[1].altBaro?.number, 35000)
    }
}

final class FormatTests: XCTestCase {
    func testTimestampsWithoutAZoneAreUTC() {
        let expected = Date(timeIntervalSince1970: 1_798_781_295)
        XCTAssertEqual(Stamp.date("2027-01-01T05:28:15"), expected)
        XCTAssertEqual(Stamp.date("2027-01-01T05:28:15Z"), expected)
        XCTAssertEqual(Stamp.date("2027-01-01T00:28:15-05:00"), expected)
        XCTAssertEqual(Stamp.date("2027-01-01T05:28:15.250000+00:00")!.timeIntervalSince(expected), 0.25, accuracy: 0.001)
        XCTAssertEqual(Stamp.text(expected), "2027-01-01T05:28:15")
        XCTAssertNil(Stamp.date("yesterday"))
    }

    func testFrequencies() {
        XCTAssertEqual(Format.frequency(146_520_000), "146.520 MHz")
        XCTAssertEqual(Format.frequency(446_012_500), "446.0125 MHz")
        XCTAssertEqual(Format.frequency(nil), "Unknown frequency")
        XCTAssertEqual(Format.parseFrequency("146.52"), 146_520_000)
        XCTAssertEqual(Format.parseFrequency("7074 kHz"), 7_074_000)
        XCTAssertEqual(Format.parseFrequency("14,074"), 14_074_000)
        XCTAssertNil(Format.parseFrequency("channel 5"))
    }

    func testBandPlan() {
        XCTAssertEqual(BandPlan.describe(146_520_000), "2m National Calling Freq")
        XCTAssertEqual(BandPlan.describe(7_200_000), "40m Phone")
        XCTAssertNil(BandPlan.describe(162_475_000))
        XCTAssertEqual(BandPlan.landmark(14_074_000), "FT8")
    }

    func testWaveformFillsTheHeight() {
        let bars = WaveformShape.reduce([0, 0.1, 0.05, 0.2], to: 2)
        XCTAssertEqual(bars.count, 2)
        XCTAssertEqual(bars.max(), 1)
        XCTAssertEqual(WaveformShape.reduce([0, 0], to: 2), [])
    }
}

final class ServerTests: XCTestCase {
    private func addresses(_ text: String) -> [String] { Server.candidates(for: text).map(\.absoluteString) }

    func testTypedAddresses() {
        XCTAssertEqual(addresses("sdr.example.org"), ["https://sdr.example.org"])
        XCTAssertEqual(addresses(" https://SDR.example.com/api/v1/files?x=1 "), ["https://SDR.example.com"])
        XCTAssertEqual(addresses("10.0.0.5:8080"), ["https://10.0.0.5:8080", "http://10.0.0.5:8080"])
        XCTAssertEqual(addresses("http://radio.local/viewer/"), ["http://radio.local/viewer"])
        XCTAssertEqual(addresses("ftp://x"), [])
        XCTAssertEqual(addresses("not an address"), [])
        // A password typed into the address must not be saved in plain text.
        XCTAssertEqual(addresses("https://me:secret@sdr.example.com"), ["https://sdr.example.com"])
    }

    func testPrivateAddresses() {
        for host in ["10.1.2.3", "172.16.0.1", "192.168.1.1", "100.64.0.1", "localhost", "pi", "pi.local"] { XCTAssertTrue(Server.isPrivate(host: host), host) }
        for host in ["172.32.0.1", "100.128.0.1", "8.8.8.8", "sdr.example.org", "10.1.2.3.example.com"] { XCTAssertFalse(Server.isPrivate(host: host), host) }
    }

    func testStoreKeepsServersAndSecretsApart() throws {
        let defaults = UserDefaults(suiteName: "store-test")!
        defaults.removePersistentDomain(forName: "store-test")
        let vault = MemoryVault()
        let store = ServerStore(defaults: defaults, vault: vault)
        let a = Server(name: "A", url: URL(string: "https://a.example")!), b = Server(name: "B", url: URL(string: "https://b.example")!)
        try store.save(a, auth: .bearer("top-secret"))
        try store.save(b, auth: .none)
        XCTAssertEqual(store.selectedID, a.id)
        store.select(b)
        XCTAssertFalse(String(decoding: defaults.data(forKey: "servers")!, as: UTF8.self).contains("top-secret"))
        let again = ServerStore(defaults: defaults, vault: vault)
        XCTAssertEqual(again.selected?.name, "B")
        XCTAssertEqual(again.auth(for: a), .bearer("top-secret"))
        again.remove(b)
        XCTAssertEqual(again.selectedID, a.id)
        again.remove(a)
        XCTAssertNil(again.selected)
        XCTAssertTrue(vault.items.isEmpty)
    }

    func testFilterParameters() {
        var filter = RecordingFilter.near(146_520_000)
        filter.mode = "voice"
        filter.callsign = " w1aw "
        filter.transcript = .pending
        filter.period = .hour
        let query = filter.query(now: Date(timeIntervalSince1970: 1_798_781_295)).compactMapValues { $0 }
        XCTAssertEqual(query["frequency_min"] as? Int, 146_515_000)
        XCTAssertEqual(query["frequency_max"] as? Int, 146_525_000)
        XCTAssertEqual(query["callsign"] as? String, "W1AW")
        XCTAssertEqual(query["transcript_pending"] as? Bool, true)
        XCTAssertEqual(query["date_from"] as? String, "2027-01-01T04:28:15")
        XCTAssertNil(query["has_transcript"])
        XCTAssertNil(query["q"])
    }

    func testScannerFilter() {
        var filter = ScannerFilter()
        func r(_ mode: String, _ hz: Double, _ seconds: Double = 5) -> Recording { Recording(id: 1, mode: mode, frequencyHz: hz, durationSeconds: seconds) }
        XCTAssertTrue(filter.accepts(r("voice", 146_520_000)))
        XCTAssertFalse(filter.accepts(r("voice", 162_475_000)), "weather radio")
        XCTAssertFalse(filter.accepts(r("voice", 146_520_000, 0.4)), "too short")
        XCTAssertFalse(filter.accepts(r("cw", 7_010_000)))
        filter.bands = ["70cm"]
        XCTAssertFalse(filter.accepts(r("voice", 146_520_000)))
    }

    @MainActor func testWeatherRadioIsSeparateFromLiveAndScannerChoice() async {
        let live = Live(player: Player())
        var scanner = ScannerFilter()
        for hz in stride(from: 162_400_000.0, through: 162_550_000, by: 25_000) {
            let clip = Recording(id: Int(hz), mode: "voice", frequencyHz: hz)
            XCTAssertTrue(clip.isWeatherRadio)
            XCTAssertTrue(Recording.weatherChannel(hz + 3000))
            XCTAssertFalse(Recording.weatherChannel(hz + 3001))
            XCTAssertFalse(Recording(id: 1, mode: "eas", frequencyHz: hz).isWeatherRadio)
            XCTAssertFalse(scanner.accepts(clip))
            live.receive(clip)
            XCTAssertEqual(RecordingFilter.near(hz).query().compactMapValues { $0 }["weather_only"] as? Bool, true)
        }
        XCTAssertTrue(live.events.isEmpty)
        XCTAssertEqual(live.count, 0)
        scanner.skipWeatherRadio = false
        XCTAssertTrue(scanner.accepts(Recording(id: 8, mode: "voice", frequencyHz: 162_475_000)))
        live.receive(Recording(id: 9, mode: "voice", frequencyHz: 146_520_000))
        XCTAssertEqual(live.events.map(\.id), [9])
        XCTAssertNil(RecordingFilter().query().compactMapValues { $0 }["weather_only"])
        var alerts = RecordingFilter.near(162_475_000)
        alerts.mode = "eas"
        XCTAssertNil(alerts.query().compactMapValues { $0 }["weather_only"])
    }

    func testOnlyNewAlertsNotify() {
        let alerts = [3, 1, 2].map { AlertEntry(id: $0) }
        XCTAssertEqual(AlertWatcher.unseen(alerts, lastSeen: nil).count, 0)
        XCTAssertEqual(AlertWatcher.unseen(alerts, lastSeen: 1).map(\.id), [2, 3])
    }
}

final class ClientTests: XCTestCase {
    override func tearDown() { Stub.reply = nil }

    private func client(changes: Bool = false, auth: ServerAuth = .none) -> APIClient {
        APIClient(server: Server(name: "T", url: URL(string: "https://sdr.example")!, allowsChanges: changes), auth: auth, configuration: Stub.configuration)
    }

    private func failure(_ work: () async throws -> Void) async -> APIError? {
        do { try await work(); return nil } catch { return error as? APIError }
    }

    func testSendsQueryAndSignIn() async throws {
        Stub.reply = { request in
            XCTAssertEqual(request.url?.absoluteString, "https://sdr.example/api/v1/files/browse?limit=5&q=a%2Bb%20%26c")
            XCTAssertEqual(request.value(forHTTPHeaderField: "Authorization"), "Bearer t")
            return (200, "application/json", Fixture.data("browse"))
        }
        let _: RecordingPage = try await client(auth: .bearer("t")).get("/files/browse", ["limit": 5, "q": "a+b &c", "mode": nil])
    }

    func testRefusesChangesUnlessAllowed() async {
        Stub.reply = { _ in XCTFail("must not reach the server"); return (200, "application/json", Data("{}".utf8)) }
        let error = await failure { try await client().send("DELETE", "/files/1", as: Ignored.self) }
        XCTAssertNotNil(error)
        var methods: [String] = []
        Stub.reply = { methods.append($0.httpMethod!); return (200, "application/json", Data("{}".utf8)) }
        let allowed = await failure { try await client(changes: true).send("DELETE", "/files/1", as: Ignored.self) }
        XCTAssertNil(allowed)
        XCTAssertEqual(methods, ["DELETE"])
    }

    func testTriesAgainOnceWhenBusy() async throws {
        var calls = 0
        Stub.reply = { _ in calls += 1; return calls == 1 ? (502, "text/plain", Data()) : (200, "application/json", Fixture.data("browse")) }
        let _: RecordingPage = try await client().get("/files/browse")
        XCTAssertEqual(calls, 2)
    }

    func testKeepsOrbitsWhenTheServerCannotGetThem() async throws {
        let client = client()
        var calls = 0
        Stub.reply = { _ in calls += 1; return (200, "application/json", Fixture.data("satpasses")) }
        let first = try await client.satellites()
        Stub.reply = { _ in calls += 1; return (504, "text/plain", Data()) }
        let second = try await client.satellites()
        XCTAssertEqual(calls, 1, "a recent copy needs no request")
        XCTAssertEqual(first.satellites.items.map(\.name), second.satellites.items.map(\.name))
        let later = await failure { _ = try await client.satellites(now: .now + 8 * 86_400) }
        XCTAssertEqual(later, .busy, "orbits over a week old are too old to use")
    }

    func testSpansUseNeighbouringUnits() {
        XCTAssertEqual([7, 65, 14_444, 5_099_340].map(Format.span), ["7s", "1m 5s", "4h 0m", "59d 0h"])
    }

    func testExplainsFailures() async {
        for (code, type, body, expected) in [
            (429, "application/json", "{}", APIError.rateLimited), (504, "text/plain", "upstream request timeout", .busy),
            (401, "text/html", "", .signInNeeded), (200, "text/html", "<html>", .notAnSDRServer),
            (404, "application/json", #"{"detail":"Recording not found"}"#, .server(404, "Recording not found")),
            (403, "application/json", #"{"detail":"Read-only"}"#, .server(403, "Read-only")),
        ] {
            Stub.reply = { _ in (code, type, Data(body.utf8)) }
            let error = await failure { let _: Recording = try await client().get("/files/1") }
            XCTAssertEqual(error, expected)
        }
    }

    func testProbeWantsARealServer() async throws {
        Stub.reply = { ($0.url!.path().hasSuffix("/health") ? 200 : 404, "application/json", Data(#"{"status":"ok"}"#.utf8)) }
        let error = await failure { _ = try await APIClient.probe("other.example", auth: .none, configuration: Stub.configuration) }
        XCTAssertNotNil(error)
        Stub.reply = { request in (200, "application/json", request.url!.path().hasSuffix("/health") ? Data(#"{"status":"ok"}"#.utf8) : Fixture.data("browse")) }
        let url = try await APIClient.probe("sdr.example/", auth: .none, configuration: Stub.configuration)
        XCTAssertEqual(url.absoluteString, "https://sdr.example")
    }

    func testStormAreasParse() throws {
        XCTAssertFalse(try StormAreas.parse(Fixture.data("wx_spc")).isEmpty)
    }
}

final class OrbitTests: XCTestCase {
    private struct State: Decodable { let line1, line2: String; let unix: Double; let position, velocity: [Double] }
    private struct Pass: Decodable { let name, line1, line2: String; let rise, peak, set, elevation: Double }

    /// Against the Python sgp4 library.
    func testMatchesReference() throws {
        for s in try JSONDecoder().decode([State].self, from: Fixture.data("orbits")) {
            let orbit = try XCTUnwrap(Orbit(line1: s.line1, line2: s.line2))
            let got = try XCTUnwrap(orbit.state(at: Date(timeIntervalSince1970: s.unix)))
            XCTAssertEqual(got.position.x, s.position[0], accuracy: 0.01)
            XCTAssertEqual(got.position.y, s.position[1], accuracy: 0.01)
            XCTAssertEqual(got.position.z, s.position[2], accuracy: 0.01)
            XCTAssertEqual(got.velocity.x, s.velocity[0], accuracy: 0.0001)
        }
    }

    /// Against Skyfield's pass finder, for an observer at 38.5, -98.5.
    func testFindsTheSamePasses() throws {
        let wanted = Dictionary(grouping: try JSONDecoder().decode([Pass].self, from: Fixture.data("passes")), by: \.name)
        for (name, passes) in wanted {
            let orbit = try XCTUnwrap(Orbit(line1: passes[0].line1, line2: passes[0].line2))
            let found = orbit.passes(named: name, latitude: 38.5, longitude: -98.5, from: Date(timeIntervalSince1970: 1_798_804_800), hours: 24, minimum: 10)
            XCTAssertEqual(found.count, passes.count, name)
            for (a, b) in zip(found, passes) {
                XCTAssertEqual(a.rise.timeIntervalSince1970, b.rise, accuracy: 3)
                XCTAssertEqual(a.set.timeIntervalSince1970, b.set, accuracy: 3)
                XCTAssertEqual(a.maxElevation, b.elevation, accuracy: 1)
            }
        }
    }

    /// A pass drawn on the map starts and ends at the edge of the area the station can see.
    func testPassRunsFromHorizonToHorizon() throws {
        let passes = try JSONDecoder().decode([Pass].self, from: Fixture.data("passes"))
        XCTAssertFalse(passes.isEmpty)
        for pass in passes {
            let orbit = try XCTUnwrap(Orbit(line1: pass.line1, line2: pass.line2))
            let path = orbit.groundPath(from: Date(timeIntervalSince1970: pass.rise), to: Date(timeIntervalSince1970: pass.set), steps: 40).flatMap { $0 }
            let high = try XCTUnwrap(orbit.ground(at: Date(timeIntervalSince1970: pass.peak))).altitude
            let edge = Orbit.horizon(latitude: 38.5, longitude: -98.5, altitude: high).map { CLLocation(latitude: $0.latitude, longitude: $0.longitude) }
            XCTAssertEqual(path.count, 41)
            for end in [path[0], path[40]] {
                let gap = edge.map { $0.distance(from: CLLocation(latitude: end.latitude, longitude: end.longitude)) }.min()!
                XCTAssertLessThan(gap, 130_000, pass.name) // the outline is thousands of km across
            }
        }
    }

    func testPathSplitsAtTheDateLine() throws {
        let iss = try XCTUnwrap(JSONDecoder().decode([Pass].self, from: Fixture.data("passes")).first)
        let start = Date(timeIntervalSince1970: iss.rise)
        let lines = try XCTUnwrap(Orbit(line1: iss.line1, line2: iss.line2)).groundPath(from: start, to: start.addingTimeInterval(95 * 60), steps: 95)
        XCTAssertEqual(lines.count, 2)
        for line in lines { for (a, b) in zip(line, line.dropFirst()) { XCTAssertLessThan(abs(a.longitude - b.longitude), 180) } }
    }

    func testRejectsNonsense() { XCTAssertNil(Orbit(line1: "1 hello", line2: "2 world")) }
}

// MARK: - Helpers

enum Fixture {
    static func data(_ name: String) -> Data {
        try! Data(contentsOf: Bundle(for: MemoryVault.self).url(forResource: name, withExtension: "json", subdirectory: "Fixtures")!)
    }
}

final class MemoryVault: SecretVault {
    var items: [String: Data] = [:]
    func read(_ key: String) -> Data? { items[key] }
    func write(_ key: String, _ data: Data) throws { items[key] = data }
    func delete(_ key: String) { items[key] = nil }
}

final class Stub: URLProtocol {
    nonisolated(unsafe) static var reply: ((URLRequest) -> (Int, String, Data))?
    static var configuration: URLSessionConfiguration {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [Stub.self]
        return configuration
    }
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func stopLoading() {}
    override func startLoading() {
        guard let (code, type, data) = Self.reply?(request) else { client?.urlProtocol(self, didFailWithError: URLError(.cannotConnectToHost)); return }
        client?.urlProtocol(self, didReceive: HTTPURLResponse(url: request.url!, statusCode: code, httpVersion: nil, headerFields: ["Content-Type": type])!, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: data)
        client?.urlProtocolDidFinishLoading(self)
    }
}
