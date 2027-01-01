import Foundation

/// A value the server sends sometimes as text and sometimes as a number ("ground" or 35000).
struct Loose: Decodable, Hashable {
    let text: String
    var number: Double? { Double(text) }

    init(_ text: String) { self.text = text }

    init(from decoder: Decoder) throws {
        let box = try decoder.singleValueContainer()
        if let number = try? box.decode(Double.self) { text = number.rounded() == number && abs(number) < 1e15 ? String(Int(number)) : String(number) }
        else if let flag = try? box.decode(Bool.self) { text = flag ? "true" : "false" }
        else { text = try box.decode(String.self) }
    }
}

/// Decodes a list but skips entries the app can't read, so one odd row doesn't blank a whole screen.
struct Lossy<Element: Decodable>: Decodable {
    let items: [Element]
    private struct Skip: Decodable {}

    init(from decoder: Decoder) throws {
        var list = try decoder.unkeyedContainer()
        var items: [Element] = []
        while !list.isAtEnd {
            if let item = try? list.decode(Element.self) { items.append(item) } else { _ = try list.decode(Skip.self) }
        }
        self.items = items
    }
}

extension Lossy: Hashable, Equatable where Element: Hashable {}

// MARK: - Recordings

struct Recording: Decodable, Hashable, Identifiable {
    let id: Int
    var filename: String?
    var mode: String
    var frequencyHz: Double?
    var frequencyLabel: String?
    var frequencyGroup: String?
    var frequencyGroupLabel: String?
    var timestamp: String?
    var durationSeconds: Double?
    var hasAudio: Bool?
    var hasTranscript: Bool?
    var transcriptStatus: String?
    var transcriptReason: String?
    var transcript: String?
    var transcriptPreview: String?
    var headline: String?
    var callsignTags: [String]?
    var aiTags: [String]?
    var tags: [String]?
    var notes: String?
    var dtmfTones: String?
    var signalDb: Double?
    var sourceSdr: String?
    var hasWaveform: Bool?
    var hasSpectrogram: Bool?
    var repeater: Repeater?
    var operators: [Operator]?

    // Match the seven NOAA channels and the server's 3 kHz tuning tolerance.
    static func weatherChannel(_ hz: Double) -> Bool {
        stride(from: 162_400_000.0, through: 162_550_000, by: 25_000).contains { abs(hz - $0) <= 3_000 }
    }

    var isWeatherRadio: Bool {
        mode == "voice" && frequencyHz.map(Self.weatherChannel) == true
    }

    var date: Date? { timestamp.flatMap(Stamp.date) }
    var title: String { frequencyLabel ?? Format.frequency(frequencyHz) }
    var isPlayable: Bool { hasAudio ?? (mode != "aprs" && mode != "hfdl" && mode != "sstv") }
    var allTags: [String] { tags ?? (callsignTags ?? []) + (aiTags ?? []) }
    /// The best words we have for a list row.
    var snippet: String? {
        let text = [transcript, transcriptPreview, headline].compactMap { $0 }.first { !$0.isEmpty }
        return text?.replacingOccurrences(of: "</?(b|mark|em)>", with: "", options: .regularExpression)
    }
}

struct Operator: Decodable, Hashable {
    var callsign: String?
    var name: String?
    var qthCity: String?
    var qthState: String?
    var licenseClass: String?
    var grid: String?

    var place: String? {
        let parts = [qthCity, qthState].compactMap { $0 }.filter { !$0.isEmpty }
        return parts.isEmpty ? nil : parts.joined(separator: ", ")
    }
}

struct RecordingPage: Decodable {
    var total: Int?
    var hasMore: Bool?
    var page: Int?
    var limit: Int?
    var items: Lossy<Recording>
}

struct RecentDay: Decodable {
    struct Feeds: Decodable { var voice, cw, text: Lossy<Recording>? }
    var date: String?
    var asOf: String?
    var total: Int
    var byMode: [String: Int]
    var bySource: [String: [String: Int]]?
    var weather: Int?
    var pending: Int?
    var feeds: Feeds
}

struct Waveform: Decodable {
    var peaks: [[Float]]
    var duration: Double
}

struct Neighbors: Decodable { var prevId, nextId: Int? }
struct RecordingList: Decodable { var items: Lossy<Recording> }
struct StatusReply: Decodable {
    var status, message, transcript, mode: String?
    var deleted, matched, cleared, updated, scanned: Int?
}
struct Ignored: Decodable { init(from decoder: Decoder) throws {} }

// MARK: - Frequencies

struct Repeater: Decodable, Hashable, Identifiable {
    let id: Int
    var callsign: String
    var frequencyHz: Double
    var inputHz: Double?
    var plTone: Double?
    var location: String?
    var county: String?
    var state: String?
    var latitude: Double?
    var longitude: Double?
    var use: String?
    var digitalModes: [String]?
    var linkedNodes: String?
    var lastHeard: String?

    var place: String { [location, state].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: ", ") }
    /// "IRLP:0 AllStar:0" means not linked.
    var links: String? {
        let live = (linkedNodes ?? "").split(separator: " ").filter { !$0.hasSuffix(":0") }
        return live.isEmpty ? nil : live.joined(separator: ", ")
    }
}

struct RepeaterPage: Decodable { var total: Int; var items: Lossy<Repeater> }

struct Bookmark: Codable, Hashable, Identifiable {
    var id: Int
    var frequencyHz: Double
    var bandwidthHz: Double?
    var label: String
    var notes: String?
    var alertOnActivity: Bool?
}
struct BookmarkList: Decodable { var items: [Bookmark] }

struct FrequencyLabel: Decodable, Hashable, Identifiable {
    let id: Int
    var frequencyHz: Double
    var bandwidthHz: Double?
    var label: String
    var mode: String?
    var notes: String?
}
struct FrequencyLabelList: Decodable { var items: [FrequencyLabel] }

struct DayCount: Decodable, Hashable { var date: String; var count: Int; var day: Date? { Stamp.day(date) } }
struct HourCount: Decodable, Hashable { var hour: Int; var count: Int }
struct CallsignCount: Decodable, Hashable, Identifiable { var callsign: String; var count: Int; var id: String { callsign } }

struct FrequencyStats: Decodable {
    var frequencyHz: Double
    var toleranceHz: Double?
    var label: String?
    var frequencyGroupLabel: String?
    var recordingsTotal: Int
    var byMode: [String: Int]
    var dailyLast30: [DayCount]
    var byHour: [HourCount]
    var topCallsigns: [CallsignCount]
    var repeaters: Lossy<Repeater>
    var recentRecordings: Lossy<Recording>
}

// MARK: - Stats

struct Stats: Decodable {
    struct Tag: Decodable, Hashable, Identifiable { var tag: String; var count: Int; var id: String { tag } }
    struct Frequency: Decodable, Hashable { var frequencyHz: Double?; var label: String?; var count: Int; var isGrouped: Bool? }
    var totalRecordings: Int
    var totalDurationSeconds: Double?
    var byMode: [String: Int]
    var withTranscript: Int?
    var matchedToRepeater: Int?
    var totalRepeatersKnown: Int?
    var dailyLast30: [DayCount]
    var topTags: [Tag]
    var topFrequencies: [Frequency]
    var byHour: [HourCount]
    var topCallsigns: [CallsignCount]
}
struct TagList: Decodable { var tags: [Stats.Tag] }

struct Activity: Decodable {
    struct Series: Decodable, Hashable, Identifiable {
        var label: String
        var data: [Int]
        var total: Int
        var id: String { label }
    }
    var days: Int
    var hours: [Int]
    var series: [Series]
}

struct ActivityFeeds: Decodable {
    struct Spot: Decodable, Hashable {
        var callsign, reference, name: String?
        var frequencyKhz: Double?
        var mode, location, spottedAt, comments: String?
    }
    struct Contest: Decodable, Hashable { var title: String; var dates, url: String? }
    var pota, sota: Lossy<Spot>?
    var contests: Lossy<Contest>?
}

struct CallsignInfo: Decodable {
    var callsign: String
    var `operator`: Operator?
    var totalRecordings: Int
    var firstHeard, lastHeard: String?
    var totalAirtimeSeconds: Double?
}
struct CallsignSearch: Decodable {
    struct Result: Decodable, Hashable, Identifiable {
        var callsign: String
        var name, status, expiredDate: String?
        var id: String { callsign }
    }
    var results: Lossy<Result>
}

// MARK: - APRS and the map

struct AprsWeather: Decodable, Hashable {
    var windDirDeg, windSpeedMph, windGustMph, tempF: Double?
    var rain1hIn, rain24hIn, humidityPct, pressureMbar: Double?
}

struct AprsStation: Decodable, Hashable, Identifiable {
    var callsign: String
    var source, path: String?
    var latitude, longitude, speedKt, course, altitudeFt: Double?
    var comment, packet, lastHeard, timestamp: String?
    var isWeather: Bool?
    var weather: AprsWeather?
    var id: String { callsign + (timestamp ?? "") }
    var overRadio: Bool { source == "rf" }
}
struct AprsStations: Decodable { var stations: Lossy<AprsStation> }
struct AprsPackets: Decodable { var packets: Lossy<AprsStation>; var total: Int }
struct AprsTracks: Decodable {
    struct Point: Decodable, Hashable { var lat, lon: Double }
    struct Track: Decodable, Hashable, Identifiable { var callsign: String; var positions: [Point]; var id: String { callsign } }
    var tracks: Lossy<Track>
}
struct VoiceStations: Decodable {
    struct Station: Decodable, Hashable, Identifiable {
        var callsign: String
        var name: String?
        var latitude, longitude: Double
        var qthCity, qthState, grid, lastHeard: String?
        var id: String { callsign }
    }
    var stations: Lossy<Station>
}
struct StationCenter: Decodable { var latitude, longitude: Double? }

struct Aircraft: Decodable, Hashable, Identifiable {
    var hex: String
    var flight: String?
    var lat, lon, gs, track, seen: Double?
    var altBaro: Loose?
    var squawk, category: String?
    var id: String { hex }
    var name: String {
        let flight = flight?.trimmingCharacters(in: .whitespaces) ?? ""
        return flight.isEmpty ? hex.uppercased() : flight
    }
}
struct AircraftList: Decodable { var total: Int?; var aircraft: Lossy<Aircraft> }

struct Vessel: Decodable, Hashable, Identifiable {
    var mmsi: Int
    var name: String?
    var lat, lon, course, speed: Double?
    var id: Int { mmsi }
}
struct VesselList: Decodable { var vessels: Lossy<Vessel>; var available: Bool? }

// MARK: - Spectrum, spots, propagation, satellites

struct Spectrum: Decodable {
    struct Detection: Decodable, Hashable {
        var frequencyHz, powerDb: Double
        var bandwidthHz: Double?
        var mode: String?
        var recording: Bool?
    }
    struct Capture: Decodable, Hashable, Identifiable {
        var captureId: String
        var centerFreqHz, sampleRate: Double
        var noiseFloorDb: Double?
        var timestamp, ageSeconds: Double?
        var stale: Bool?
        var detections: Lossy<Detection>
        var id: String { captureId }
        var range: ClosedRange<Double> { (centerFreqHz - sampleRate / 2)...(centerFreqHz + sampleRate / 2) }
    }
    var captures: [Capture]
    var error: String?
}

struct Spot: Decodable, Hashable, Identifiable {
    let id: Int
    var timestamp: String?
    var mode: String
    var dialFrequencyHz, snrDb, distanceKm, powerDbm: Double?
    var callsign, grid, message, band: String?
    var txLatitude, txLongitude: Double?
}
struct SpotPage: Decodable { var total: Int; var items: Lossy<Spot> }
struct SpotMap: Decodable { var spots: Lossy<Spot> }
struct SpotStats: Decodable {
    struct Band: Decodable, Hashable { var band: String; var count: Int }
    var totalSpots, uniqueCallsigns: Int
    var byMode: [String: Int]
    var byBand: [Band]
    var topCallsigns: [CallsignCount]
    var farthest: Lossy<Spot>
}
struct BandActivity: Decodable {
    struct Band: Decodable, Hashable {
        var band: String
        var spotCount: Int
        var uniqueCallsigns: Int?
        var farthestKm, avgSnr: Double?
        var farthestCallsign, status: String?
    }
    var bands: Lossy<Band>
}

struct Propagation: Decodable {
    struct DayNight: Decodable, Hashable { var day, night: String? }
    struct Conditions: Decodable {
        var bands: [String: DayNight]?
        var vhf: [String: [String: String]]?
        var aIndex, sunspots, xray, signalNoise, geomagField, aurora, muf: Loose?
    }
    var solarFluxIndex, kIndex, bz, bt: Double?
    var fetchedAt: String?
    var bandConditions: Conditions?
    var imagery: [String: String]?
}

struct SatellitePasses: Decodable {
    struct Frequency: Decodable, Hashable { var mhz: Double; var mode, direction: String? }
    struct Satellite: Decodable, Hashable, Identifiable {
        var noradId: Int
        var name: String
        var tleLine1, tleLine2: String
        var frequencies: [Frequency]?
        var id: Int { noradId }
    }
    var station: StationCenter
    var satellites: Lossy<Satellite>
}

// MARK: - Weather

struct WeatherAlerts: Decodable {
    struct Alert: Decodable, Hashable, Identifiable {
        var id: String
        var event, severity, headline, description, instruction, areaDesc, expires, senderName: String?
    }
    var alerts: Lossy<Alert>
}
struct Metars: Decodable {
    struct Observation: Decodable, Hashable, Identifiable {
        var stationId: String
        var name: String?
        var distanceKm, tempF, dewpointF, humidityPct, windDirDeg, windSpeedMph, windGustMph: Double?
        var visibilityMi, ceilingFt, pressureMbar: Double?
        var rawMetar, textDescription, timestamp: String?
        var id: String { stationId }
    }
    var metars: Lossy<Observation>
}
struct Forecast: Decodable {
    struct Period: Decodable, Hashable {
        var name, start, tempUnit, windSpeed, windDir, shortForecast, detailedForecast: String?
        var isDaytime: Bool?
        var temp, precipChance: Double?
    }
    var city, state: String?
    var periods: Lossy<Period>
}
struct StormReports: Decodable {
    struct Report: Decodable, Hashable {
        var type: String
        var time, magnitude, location, county, state, comments: String?
        var lat, lon: Double?
    }
    var reports: Lossy<Report>
}
struct Discussions: Decodable {
    struct Item: Decodable, Hashable { var title, link, pubDate, description: String? }
    var items: Lossy<Item>
}

// MARK: - Alerts and administration

struct AlertEntry: Decodable, Hashable, Identifiable {
    let id: Int
    var timestamp: String?
    var recordingId: Int?
    var filename: String?
    var frequencyHz: Double?
    var frequencyLabel, transcriptExcerpt: String?
    var matched: [String]?
}
struct AlertList: Decodable { var total: Int?; var items: Lossy<AlertEntry> }
struct AlertRule: Decodable, Hashable, Identifiable {
    let id: Int
    var ruleType, value: String
    var enabled: Bool
    var notes: String?
}
struct AlertRuleList: Decodable { var items: [AlertRule] }
struct AlertDryRun: Decodable {
    struct Match: Decodable, Hashable, Identifiable {
        let id: Int
        var mode, frequencyLabel, timestamp, transcriptExcerpt: String?
        var frequencyHz: Double?
        var matchedRules: [String]?
    }
    var matches: Lossy<Match>
}

struct AdminStatus: Decodable {
    var totalRepeaters, totalRecordings, pendingFreqLabel, pendingAiTags, pendingTranscripts: Int?
    var lastRepeaterSync: String?
    var sdrLastSeenSeconds: Double?
}
struct SdrHealth: Decodable {
    var band, lastSeenAt, status: String?
    var lastSeenSeconds: Double?
    var healthy: Bool
}
struct RadioStatus: Decodable {
    struct Radio: Decodable, Hashable, Identifiable {
        var source: String
        var kind: String?
        var lastSeenSeconds: Double?
        var id: String { source }
    }
    var radios: [Radio]
}
struct Storage: Decodable { var audioBytes, audioFiles, cacheBytes, freeBytes, totalBytes: Int64? }
struct RepeaterBookStatus: Decodable {
    var enabled, blocked: Bool?
    var lastSuccessAt, lastError, manualSyncBlockedReason: String?
}
struct DigestStatus: Decodable { var lastSent: String? }
