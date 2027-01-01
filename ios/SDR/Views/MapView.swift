import CoreLocation
import MapKit
import SwiftUI

struct StationMap: View {
    enum Layer: String, CaseIterable, Identifiable {
        case aprs = "APRS stations", tracks = "APRS tracks", repeaters = "Repeaters", aircraft = "Aircraft"
        case satellites = "Satellites", voice = "Voice callsigns", vessels = "Ships"
        var id: Self { self }
        var icon: String {
            switch self {
            case .aprs: "mappin.and.ellipse"
            case .tracks: "point.topleft.down.to.point.bottomright.curvepath"
            case .repeaters: "antenna.radiowaves.left.and.right"
            case .aircraft: "airplane"
            case .satellites: "sparkles"
            case .voice: "person.wave.2"
            case .vessels: "ferry"
            }
        }
        var color: Color {
            switch self {
            case .aprs, .tracks: .blue
            case .repeaters: .purple
            case .aircraft: .orange
            case .satellites: .indigo
            case .voice: .green
            case .vessels: .teal
            }
        }
        /// Seconds between refreshes while the map is on screen.
        var interval: Double? {
            switch self {
            case .aircraft: 15
            case .vessels: 30
            case .aprs, .tracks: 60
            default: nil
            }
        }
    }

    struct Pin: Identifiable, Equatable {
        let id: String
        let layer: Layer
        let title, subtitle: String
        let coordinate: CLLocationCoordinate2D
        var heading: Double?
        var rows: [(String, String)] = []
        var route: Route?
        static func == (a: Pin, b: Pin) -> Bool { a.id == b.id && a.coordinate.latitude == b.coordinate.latitude && a.coordinate.longitude == b.coordinate.longitude }
    }

    @Environment(AppModel.self) private var model
    @AppStorage("mapLayers") private var stored = "APRS stations,Aircraft"
    @AppStorage("mapHours") private var hours = 24
    @State private var pins: [Layer: [Pin]] = [:]
    @State private var tracks: [[CLLocationCoordinate2D]] = []
    @State private var orbits: [(name: String, orbit: Orbit)] = []
    @State private var problems: [Layer: String] = [:]
    @State private var center: CLLocationCoordinate2D?
    @State private var camera = MapCameraPosition.automatic
    @State private var region: MKCoordinateRegion?
    @State private var selected: String?
    @State private var clock = Date.now
    @State private var locator = CLLocationManager()

    private var layers: Set<Layer> { Set(stored.split(separator: ",").compactMap { Layer(rawValue: String($0)) }) }
    private static let limit = 150

    /// SwiftUI's map slows down past a few hundred markers, so only what's in view is drawn.
    private var visible: [Pin] {
        var all = layers.flatMap { pins[$0] ?? [] }
        if layers.contains(.satellites) { all += satellitePins }
        guard let region else { return Array(all.prefix(Self.limit)) }
        let inside = all.filter {
            abs($0.coordinate.latitude - region.center.latitude) <= region.span.latitudeDelta * 0.6 &&
            abs(remainder($0.coordinate.longitude - region.center.longitude, 360)) <= region.span.longitudeDelta * 0.6
        }
        return Array(inside.prefix(Self.limit))
    }

    var body: some View {
        NavigationStack {
            Map(position: $camera, selection: $selected) {
                if let center {
                    Annotation("Station", coordinate: center) {
                        Image(systemName: "antenna.radiowaves.left.and.right.circle.fill").font(.title2).foregroundStyle(.white, .red)
                    }
                }
                UserAnnotation()
                if layers.contains(.tracks) {
                    ForEach(Array(tracks.enumerated()), id: \.offset) { _, points in MapPolyline(coordinates: points).stroke(.blue.opacity(0.6), lineWidth: 2) }
                }
                if layers.contains(.satellites) {
                    ForEach(Array(groundTracks.enumerated()), id: \.offset) { _, points in
                        MapPolyline(coordinates: points).stroke(.indigo.opacity(0.5), style: StrokeStyle(lineWidth: 1.5, dash: [4, 3]))
                    }
                }
                ForEach(visible) { pin in
                    Annotation(pin.title, coordinate: pin.coordinate) {
                        Image(systemName: pin.layer.icon)
                            .font(.caption.weight(.bold))
                            .rotationEffect(.degrees(pin.layer == .aircraft ? (pin.heading ?? 90) - 90 : 0))
                            .foregroundStyle(.white).frame(width: 24, height: 24)
                            .background(pin.layer.color, in: .circle)
                            .overlay { if selected == pin.id { Circle().stroke(.white, lineWidth: 3) } }
                    }
                    .annotationTitles(.hidden)
                    .tag(pin.id)
                }
            }
            .mapControls { MapUserLocationButton(); MapCompass(); MapScaleView() }
            .onMapCameraChange(frequency: .onEnd) { region = $0.region }
            .safeAreaInset(edge: .bottom, spacing: 0) { footer }
            .navigationTitle("Map")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) { ServerMenu() }
                ToolbarItemGroup(placement: .topBarTrailing) {
                    Button("Back to station", systemImage: "scope") { home() }.disabled(center == nil)
                    layerMenu
                }
            }
            .task { await findStation() }
            .task(id: "\(stored)\(hours)") { await loadLayers() }
            .routes()
        }
    }

    private var layerMenu: some View {
        Menu("Layers", systemImage: "square.3.layers.3d") {
            ForEach(Layer.allCases) { layer in
                Toggle(isOn: Binding { layers.contains(layer) } set: { on in
                    var set = layers
                    if on { set.insert(layer) } else { set.remove(layer) }
                    stored = Layer.allCases.filter(set.contains).map(\.rawValue).joined(separator: ",")
                }) { Label(layer.rawValue, systemImage: layer.icon) }
            }
            Picker("APRS from the last", selection: $hours) { ForEach([1, 6, 24, 72], id: \.self) { Text("\($0) hours") } }.pickerStyle(.menu)
            Button("Show my location", systemImage: "location") { locator.requestWhenInUseAuthorization() }
        }
        .menuActionDismissBehavior(.disabled)
    }

    @ViewBuilder private var footer: some View {
        let shown = visible
        if let pin = shown.first(where: { $0.id == selected }) { PinCard(pin: pin) { selected = nil } }
        else {
            VStack(alignment: .leading, spacing: 2) {
                Text(shown.count == Self.limit ? "Showing \(Self.limit) markers; zoom in for the rest" : Format.count(shown.count, "marker") + " in view")
                ForEach(Layer.allCases.filter { layers.contains($0) && problems[$0] != nil }) { layer in
                    Text("\(layer.rawValue): \(problems[layer]!)").foregroundStyle(.orange)
                }
            }
            .font(.caption).foregroundStyle(.secondary)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal).padding(.vertical, 6).background(.bar)
        }
    }

    private func home() {
        guard let center else { return }
        withAnimation { camera = .region(MKCoordinateRegion(center: center, latitudinalMeters: 160_000, longitudinalMeters: 160_000)) }
    }

    private func findStation() async {
        guard center == nil, let spot: StationCenter = try? await model.client!.get("/repeaters/station"), let lat = spot.latitude, let lon = spot.longitude else { return }
        center = CLLocationCoordinate2D(latitude: lat, longitude: lon)
        home()
    }

    private func loadLayers() async {
        let active = layers
        await withTaskGroup(of: Void.self) { group in
            for layer in active {
                group.addTask {
                    repeat {
                        await load(layer)
                        guard let interval = layer.interval else { break }
                        try? await Task.sleep(for: .seconds(interval))
                    } while !Task.isCancelled
                }
            }
            if active.contains(.satellites) {
                group.addTask { while !Task.isCancelled { await MainActor.run { clock = .now }; try? await Task.sleep(for: .seconds(5)) } }
            }
        }
    }

    private func load(_ layer: Layer) async {
        do {
            let client = model.client!
            switch layer {
            case .aprs:
                let list: AprsStations = try await client.get("/aprs/stations", ["hours": hours])
                pins[layer] = list.stations.items.compactMap(Self.pin)
            case .tracks:
                let list: AprsTracks = try await client.get("/aprs/tracks", ["hours": hours])
                tracks = list.tracks.items.filter { $0.positions.count > 1 }.prefix(100).map { $0.positions.map { .init(latitude: $0.lat, longitude: $0.lon) } }
            case .repeaters:
                let list: RepeaterPage = try await client.get("/repeaters", ["limit": 2000])
                pins[layer] = list.items.items.compactMap { r in
                    guard let lat = r.latitude, let lon = r.longitude else { return nil }
                    return Pin(id: "r\(r.id)", layer: .repeaters, title: r.callsign, subtitle: r.place, coordinate: .init(latitude: lat, longitude: lon),
                               rows: [("Output", Format.frequency(r.frequencyHz)), ("Input", r.inputHz.map { Format.frequency($0) } ?? "–"),
                                      ("Tone", r.plTone.map { "\($0.formatted()) Hz" } ?? "none")], route: .frequency(r.frequencyHz))
                }
            case .aircraft:
                let list: AircraftList = try await client.get("/aprs/aircraft")
                pins[layer] = list.aircraft.items.compactMap { a in
                    guard let lat = a.lat, let lon = a.lon else { return nil }
                    let height = a.altBaro.map { $0.number.map { "\(Int($0).formatted()) ft" } ?? "on the ground" } ?? "–"
                    return Pin(id: "a\(a.hex)", layer: .aircraft, title: a.name, subtitle: "Aircraft \(a.hex.uppercased())", coordinate: .init(latitude: lat, longitude: lon),
                               heading: a.track, rows: [("Height", height), ("Speed", a.gs.map { "\(Int($0)) kt" } ?? "–"), ("Squawk", a.squawk ?? "–")])
                }
            case .satellites:
                let list = try await client.satellites()
                orbits = list.satellites.items.compactMap { s in Orbit(line1: s.tleLine1, line2: s.tleLine2).map { (s.name, $0) } }
            case .voice:
                let list: VoiceStations = try await client.get("/aprs/voice-callsigns", ["hours": 168])
                pins[layer] = list.stations.items.map { s in
                    Pin(id: "v\(s.callsign)", layer: .voice, title: s.callsign, subtitle: [s.name, s.qthCity, s.qthState].compactMap { $0 }.joined(separator: ", "),
                        coordinate: .init(latitude: s.latitude, longitude: s.longitude),
                        rows: [("Last heard", Format.ago(s.lastHeard.flatMap(Stamp.date)))], route: .callsign(s.callsign))
                }
            case .vessels:
                let list: VesselList = try await client.get("/aprs/ais/vessels")
                if list.available == false { problems[layer] = "this server has no ship receiver"; return }
                pins[layer] = list.vessels.items.compactMap { v in
                    guard let lat = v.lat, let lon = v.lon else { return nil }
                    return Pin(id: "m\(v.mmsi)", layer: .vessels, title: v.name ?? "\(v.mmsi)", subtitle: "MMSI \(v.mmsi)", coordinate: .init(latitude: lat, longitude: lon),
                               rows: [("Speed", v.speed.map { "\($0.formatted()) kt" } ?? "–")])
                }
            }
            problems[layer] = nil
        } catch is CancellationError {} catch { if !Task.isCancelled { problems[layer] = error.localizedDescription } }
    }

    static func pin(_ s: AprsStation) -> Pin? {
        guard let lat = s.latitude, let lon = s.longitude, lat != 0 || lon != 0 else { return nil }
        var rows = [("Last heard", Format.ago(s.lastHeard.flatMap(Stamp.date))), ("Heard by", s.overRadio ? "This station's antenna" : "The internet feed")]
        if let speed = s.speedKt, speed > 0 { rows.append(("Speed", "\(Int(speed)) kt")) }
        if let temp = s.weather?.tempF { rows.append(("Temperature", "\(Int(temp))°F")) }
        return Pin(id: "s\(s.callsign)", layer: .aprs, title: s.callsign, subtitle: s.comment ?? "", coordinate: .init(latitude: lat, longitude: lon), rows: rows)
    }

    private var satellitePins: [Pin] {
        orbits.compactMap { item in
            guard let spot = item.orbit.ground(at: clock) else { return nil }
            var rows = [("Height", "\(Int(spot.altitude).formatted()) km")]
            if let center, let sky = item.orbit.sky(at: clock, latitude: center.latitude, longitude: center.longitude) {
                rows.append(("From the station", sky.elevation > 0 ? "\(Int(sky.elevation))° up, toward \(Int(sky.azimuth))°" : "below the horizon"))
            }
            return Pin(id: "o\(item.name)", layer: .satellites, title: item.name, subtitle: "Satellite", coordinate: .init(latitude: spot.latitude, longitude: spot.longitude), rows: rows)
        }
    }

    /// One orbit ahead for the picked satellite, split where it crosses the date line.
    private var groundTracks: [[CLLocationCoordinate2D]] {
        guard let orbit = orbits.first(where: { "o\($0.name)" == selected })?.orbit else { return [] }
        var lines: [[CLLocationCoordinate2D]] = [[]]
        for minute in 0...95 {
            guard let spot = orbit.ground(at: clock.addingTimeInterval(Double(minute) * 60)) else { continue }
            if let last = lines[lines.count - 1].last, abs(last.longitude - spot.longitude) > 180 { lines.append([]) }
            lines[lines.count - 1].append(.init(latitude: spot.latitude, longitude: spot.longitude))
        }
        return lines.filter { $0.count > 1 }
    }
}

private struct PinCard: View {
    let pin: StationMap.Pin
    let close: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Label(pin.title, systemImage: pin.layer.icon).font(.headline).foregroundStyle(pin.layer.color)
                Spacer()
                Button("Close", systemImage: "xmark.circle.fill", action: close).labelStyle(.iconOnly).foregroundStyle(.secondary)
            }
            if !pin.subtitle.isEmpty { Text(pin.subtitle).font(.footnote).foregroundStyle(.secondary).lineLimit(3) }
            ForEach(pin.rows, id: \.0) { row in LabeledContent(row.0, value: row.1).font(.footnote) }
            HStack {
                if let route = pin.route { NavigationLink("More", value: route) }
                Spacer()
                if pin.layer == .aprs || pin.layer == .repeaters || pin.layer == .voice {
                    Button("Directions", systemImage: "arrow.triangle.turn.up.right.diamond") {
                        let item = MKMapItem(placemark: MKPlacemark(coordinate: pin.coordinate))
                        item.name = pin.title
                        item.openInMaps()
                    }
                }
            }
            .font(.footnote.weight(.semibold))
        }
        .padding().background(.bar)
    }
}
