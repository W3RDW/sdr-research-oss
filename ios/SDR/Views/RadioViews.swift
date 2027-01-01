import Charts
import MapKit
import SwiftUI

// MARK: - FT8 and WSPR

struct SpotsView: View {
    @Environment(AppModel.self) private var model
    @State private var hours = 24
    @State private var mode: String?
    @State private var showsMap = false

    private struct Everything { let stats: SpotStats; let spots: [Spot]; let map: [Spot] }

    var body: some View {
        Loading("\(hours)\(mode ?? "")", every: 60) {
            let client = model.client!
            async let stats: SpotStats = client.get("/stats/spots/stats", ["hours": hours])
            async let page: SpotPage = client.get("/stats/spots/browse", ["hours": hours, "mode": mode, "limit": 100])
            async let map: SpotMap = client.get("/stats/spots/map", ["hours": hours, "mode": mode, "limit": 300])
            return try await Everything(stats: stats, spots: page.items.items, map: map.spots.items)
        } content: { data in
            List {
                Section {
                    Picker("Period", selection: $hours) { ForEach([1, 6, 24, 168], id: \.self) { Text($0 == 168 ? "7 days" : "\($0) h") } }.pickerStyle(.segmented)
                    Picker("Mode", selection: $mode) { Text("All").tag(String?.none); ForEach(["ft8", "ft4", "wspr"], id: \.self) { Text($0.uppercased()).tag(String?($0)) } }.pickerStyle(.segmented)
                }
                if data.stats.totalSpots == 0 {
                    Section { ContentUnavailableView("No spots", systemImage: "antenna.radiowaves.left.and.right.slash", description: Text("This station hasn't decoded any FT8, FT4 or WSPR in this period.")) }
                } else {
                    Section {
                        TileGrid {
                            Tile(title: "Spots", value: data.stats.totalSpots.formatted())
                            Tile(title: "Callsigns", value: data.stats.uniqueCallsigns.formatted())
                            if let far = data.stats.farthest.items.first, let km = far.distanceKm { Tile(title: "Farthest", value: "\(Int(km).formatted()) km", detail: far.callsign) }
                        }
                    }.listRowInsets(EdgeInsets()).listRowBackground(Color.clear)
                    Section("By band") {
                        Chart(data.stats.byBand, id: \.band) { BarMark(x: .value("Spots", $0.count), y: .value("Band", $0.band)) }
                            .frame(height: CGFloat(data.stats.byBand.count) * 24 + 30)
                    }
                    Section("Where they came from") {
                        Map {
                            ForEach(data.map) { spot in
                                if let lat = spot.txLatitude, let lon = spot.txLongitude {
                                    Annotation(spot.callsign ?? "", coordinate: .init(latitude: lat, longitude: lon)) { Circle().fill(.orange).frame(width: 8, height: 8) }.annotationTitles(.hidden)
                                }
                            }
                        }
                        .frame(height: 240).listRowInsets(EdgeInsets())
                    }
                    Section("Latest") { ForEach(data.spots) { SpotRow(spot: $0) } }
                }
            }
        }
        .navigationTitle("FT8 and WSPR")
    }
}

private struct SpotRow: View {
    let spot: Spot
    var body: some View {
        HStack {
            VStack(alignment: .leading) {
                Text(spot.callsign ?? spot.message ?? "Unknown").font(.subheadline.weight(.semibold))
                Text([spot.mode.uppercased(), spot.band, spot.grid, spot.distanceKm.map { "\(Int($0).formatted()) km" }].compactMap { $0 }.joined(separator: " · ")).font(.caption).foregroundStyle(.secondary)
            }
            Spacer()
            VStack(alignment: .trailing) {
                if let snr = spot.snrDb { Text("\(Int(snr)) dB").font(.footnote).monospacedDigit() }
                Text(Format.ago(spot.timestamp.flatMap(Stamp.date))).font(.caption).foregroundStyle(.secondary)
            }
        }
    }
}

// MARK: - Propagation

struct PropagationView: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        Loading(every: 600) {
            try await model.client!.get("/admin/propagation", as: Propagation.self)
        } content: { data in
            List {
                Section {
                    TileGrid {
                        if let flux = data.solarFluxIndex { Tile(title: "Solar flux", value: flux.formatted()) }
                        if let k = data.kIndex { Tile(title: "K index", value: k.formatted(), color: k >= 5 ? .red : k >= 4 ? .orange : .primary) }
                        ForEach(facts(data.bandConditions), id: \.0) { Tile(title: $0.0, value: $0.1) }
                    }
                }.listRowInsets(EdgeInsets()).listRowBackground(Color.clear)
                if let bands = data.bandConditions?.bands, !bands.isEmpty {
                    Section("HF bands") {
                        HStack { Text("Band"); Spacer(); Text("Day").frame(width: 64); Text("Night").frame(width: 64) }.font(.caption).foregroundStyle(.secondary)
                        ForEach(bands.sorted { Self.meters($0.key) > Self.meters($1.key) }, id: \.key) { band, state in
                            HStack { Text(band); Spacer(); quality(state.day); quality(state.night) }
                        }
                    }
                }
                if let vhf = data.bandConditions?.vhf, !vhf.isEmpty {
                    Section("VHF") {
                        ForEach(vhf.sorted { $0.key < $1.key }, id: \.key) { kind, places in
                            ForEach(places.sorted { $0.key < $1.key }, id: \.key) { place, state in
                                LabeledContent(kind == "vhf-aurora" ? "Aurora" : "\(kind), \(Format.tag(place))", value: state.replacingOccurrences(of: "Band ", with: ""))
                            }
                        }
                    }
                }
                pictures(data.imagery ?? [:])
                Section {} footer: { Text("Updated \(Format.ago(data.fetchedAt.flatMap(Stamp.date))). Forecasts from hamqsl.com, NOAA, NASA and kc2g.com.") }
            }
        }
        .navigationTitle("Propagation")
    }

    private func facts(_ c: Propagation.Conditions?) -> [(String, String)] {
        guard let c else { return [] }
        let all: [(String, Loose?)] = [("Sunspots", c.sunspots), ("A index", c.aIndex), ("X-rays", c.xray), ("Noise", c.signalNoise), ("Magnetic field", c.geomagField), ("Aurora", c.aurora), ("MUF", c.muf)]
        return all.compactMap { name, value in value.flatMap { $0.text.isEmpty || $0.text == "NoRpt" ? nil : (name, $0.text.capitalized) } }
    }

    private static func meters(_ band: String) -> Int { Int(band.prefix { $0.isNumber }) ?? 0 }

    private func quality(_ text: String?) -> some View {
        let color: Color = switch text?.lowercased() { case "good": .green; case "fair": .orange; case "poor": .red; default: .secondary }
        return Text(text ?? "–").font(.footnote.weight(.semibold)).foregroundStyle(color).frame(width: 64)
    }

    /// These come straight from the public science sites. iOS can't draw the SVG maps as images, so those open in a web view.
    @ViewBuilder private func pictures(_ links: [String: String]) -> some View {
        let names = [("sdo_304", "The Sun in ultraviolet"), ("sdo_hmi", "Sunspots"), ("drap", "HF absorption")]
        ForEach(names, id: \.0) { key, title in
            if let link = links[key].flatMap(URL.init) {
                Section(title) {
                    AsyncImage(url: link) { phase in
                        if let image = phase.image { image.resizable().scaledToFit() }
                        else if phase.error != nil { Text("The picture isn't available.").foregroundStyle(.secondary) }
                        else { ProgressView().frame(maxWidth: .infinity, minHeight: 160) }
                    }.listRowInsets(EdgeInsets())
                }
            }
        }
        let maps = [("muf_map", "Highest usable frequency"), ("fof2_map", "Critical frequency")]
        Section("Maps") { ForEach(maps, id: \.0) { key, title in if let link = links[key].flatMap(URL.init) { Link(title, destination: link) } } }
    }
}

// MARK: - Satellite passes

struct PassesView: View {
    @Environment(AppModel.self) private var model
    @AppStorage("passMinimum") private var minimum = 10.0
    @State private var only: String?

    private struct Item: Identifiable { let pass: Orbit.Pass; let satellite: SatellitePasses.Satellite; let orbit: Orbit; var id: String { pass.id } }

    var body: some View {
        Loading(minimum) { try await find() } content: { items in
            List {
                Section {
                    Picker("Satellite", selection: $only) {
                        Text("All").tag(String?.none)
                        ForEach(Array(Set(items.map(\.satellite.name))).sorted(), id: \.self) { Text($0).tag(String?($0)) }
                    }
                    Picker("Rises above", selection: $minimum) { ForEach([5.0, 10, 20, 30, 45], id: \.self) { Text("\(Int($0))°") } }
                } footer: { Text("As seen from the station, over the next 24 hours.") }
                Section {
                    ForEach(items.filter { (only == nil || $0.satellite.name == only) && $0.pass.set > .now }) { item in
                        NavigationLink { PassDetail(pass: item.pass, satellite: item.satellite, orbit: item.orbit) } label: {
                            TimelineView(.periodic(from: .now, by: 1)) { clock in row(item, at: clock.date) }
                        }
                    }
                }
            }
        }
        .navigationTitle("Satellite passes")
    }

    private func row(_ item: Item, at now: Date) -> some View {
        HStack {
            VStack(alignment: .leading, spacing: 2) {
                Text(item.satellite.name).font(.subheadline.weight(.semibold))
                Text("\(item.pass.rise.formatted(date: .omitted, time: .shortened)) – \(item.pass.set.formatted(date: .omitted, time: .shortened)) · \(Int(item.pass.maxElevation.rounded()))° high")
                    .font(.caption).foregroundStyle(.secondary)
            }
            Spacer()
            if item.pass.set <= now { Text("Over").font(.footnote).foregroundStyle(.secondary) }
            else if item.pass.rise <= now { Chip(text: "Overhead now", color: .green) }
            else { Text("in \(Format.span(item.pass.rise.timeIntervalSince(now).rounded()))").font(.footnote).monospacedDigit().foregroundStyle(.secondary) }
        }
    }

    private func find() async throws -> [Item] {
        let data = try await model.client!.satellites()
        guard let lat = data.station.latitude, let lon = data.station.longitude else { throw APIError.server(0, "This server hasn't set the station's position, so passes can't be worked out.") }
        let minimum = minimum
        return await Task.detached {
            data.satellites.items.flatMap { satellite -> [Item] in
                guard let orbit = Orbit(line1: satellite.tleLine1, line2: satellite.tleLine2) else { return [] }
                return orbit.passes(named: satellite.name, latitude: lat, longitude: lon, from: .now, hours: 24, minimum: minimum)
                    .map { Item(pass: $0, satellite: satellite, orbit: orbit) }
            }.sorted { $0.pass.rise < $1.pass.rise }
        }.value
    }
}

private struct PassDetail: View {
    @Environment(AppModel.self) private var model
    let pass: Orbit.Pass
    let satellite: SatellitePasses.Satellite
    let orbit: Orbit
    @State private var station: StationCenter?
    @State private var now = Date.now

    var body: some View {
        List {
            let sky = station.flatMap { s in s.latitude.flatMap { lat in s.longitude.flatMap { orbit.sky(at: now, latitude: lat, longitude: $0) } } }
            Section {
                SkyPlot(pass: pass, now: now).frame(height: 280)
                if let sky, sky.elevation > 0 { LabeledContent("Right now", value: "\(Int(sky.elevation))° up, \(Format.compass(sky.azimuth)) (\(Int(sky.azimuth))°)") }
            }
            if let lat = station?.latitude, let lon = station?.longitude {
                let here = CLLocationCoordinate2D(latitude: lat, longitude: lon)
                Section {
                    Map(initialPosition: PassPath.camera(pass, orbit, around: here), interactionModes: []) {
                        PassPath(pass: pass, orbit: orbit, station: here)
                        Annotation("Station", coordinate: here) {
                            Image(systemName: "antenna.radiowaves.left.and.right.circle.fill").font(.title2).foregroundStyle(.white, .red)
                        }
                        .annotationTitles(.hidden)
                        if (pass.rise...pass.set).contains(now), let spot = orbit.ground(at: now) {
                            Annotation(satellite.name, coordinate: spot.coordinate) { PassPath.marker }.annotationTitles(.hidden)
                        }
                    }
                    .frame(height: 300).listRowInsets(EdgeInsets())
                    .accessibilityLabel("Map of the pass")
                } footer: { Text("The outline shows where the satellite is above the station's horizon.") }
            }
            Section("Frequencies") {
                ForEach(satellite.frequencies ?? [], id: \.self) { f in
                    LabeledContent {
                        VStack(alignment: .trailing) {
                            Text("\(f.mhz.formatted(.number.precision(.fractionLength(3...4)))) MHz").monospacedDigit()
                            if let sky, sky.elevation > 0 {
                                // Downlinks arrive shifted; uplinks have to be sent shifted the other way.
                                let shift = (f.direction == "uplink" ? 1 : -1) * f.mhz * sky.rangeRate / 299_792.458
                                Text("tune \((f.mhz + shift).formatted(.number.precision(.fractionLength(4))))").font(.caption).foregroundStyle(.green)
                            }
                        }
                    } label: { Text(f.mode ?? ""); if let direction = f.direction { Text(direction.capitalized) } }
                }
            }
            Section("Times") {
                LabeledContent("Rises", value: when(pass.rise, pass.points.first))
                LabeledContent("Highest", value: when(pass.peak, pass.points.max { $0.elevation < $1.elevation }))
                LabeledContent("Sets", value: when(pass.set, pass.points.last))
                LabeledContent("Lasts", value: Format.span(pass.set.timeIntervalSince(pass.rise).rounded()))
            }
        }
        .navigationTitle(satellite.name)
        .navigationBarTitleDisplayMode(.inline)
        .task { station = try? await model.client!.get("/repeaters/station") }
        .task { while !Task.isCancelled { now = .now; try? await Task.sleep(for: .seconds(1)) } }
    }

    private func when(_ date: Date, _ point: Orbit.Pass.Point?) -> String {
        date.formatted(date: .omitted, time: .standard) + (point.map { ", \(Format.compass($0.azimuth))" } ?? "")
    }
}

/// One pass on a map: the area the station can see, and the path through it with rise and set times.
struct PassPath: MapContent {
    let pass: Orbit.Pass
    let orbit: Orbit
    let station: CLLocationCoordinate2D

    static var marker: some View {
        Image(systemName: "sparkles").font(.caption.weight(.bold)).foregroundStyle(.white).frame(width: 24, height: 24).background(.orange, in: .circle)
    }

    /// Everything in `body`, with a margin.
    static func camera(_ pass: Orbit.Pass, _ orbit: Orbit, around station: CLLocationCoordinate2D) -> MapCameraPosition {
        let edge = orbit.horizon(during: pass, latitude: station.latitude, longitude: station.longitude).flatMap { $0 }
        let west = edge.map { remainder($0.longitude - station.longitude, 360) }, lat = edge.map(\.latitude)
        guard let top = lat.max(), let bottom = lat.min(), let left = west.min(), let right = west.max() else { return .automatic }
        // Measured from the station so an area across the date line stays in one piece.
        let a = MKMapPoint(.init(latitude: min(top, 84), longitude: 0)), b = MKMapPoint(.init(latitude: max(bottom, -84), longitude: 0))
        let world = MKMapSize.world.width, middle = MKMapPoint(station)
        let rect = MKMapRect(x: middle.x + left / 360 * world, y: a.y, width: (right - left) / 360 * world, height: b.y - a.y)
        return .rect(rect.insetBy(dx: -rect.width * 0.08, dy: -rect.height * 0.08))
    }

    var body: some MapContent {
        let edge = orbit.horizon(during: pass, latitude: station.latitude, longitude: station.longitude)
        if edge.count == 1 { MapPolygon(coordinates: edge[0].map(\.coordinate)).foregroundStyle(.indigo.opacity(0.08)) }
        ForEach(Array(edge.enumerated()), id: \.offset) { _, line in
            MapPolyline(coordinates: line.map(\.coordinate)).stroke(.indigo.opacity(0.6), lineWidth: 1)
        }
        ForEach(Array(orbit.groundPath(from: pass.rise, to: pass.set, steps: 40).enumerated()), id: \.offset) { _, line in
            MapPolyline(coordinates: line.map(\.coordinate)).stroke(.indigo, style: StrokeStyle(lineWidth: 4, lineCap: .round))
        }
        time(pass.rise, "Rises")
        time(pass.set, "Sets")
    }

    @MapContentBuilder private func time(_ date: Date, _ word: String) -> some MapContent {
        if let spot = orbit.ground(at: date) {
            Annotation(word, coordinate: spot.coordinate) {
                Text("\(word) \(date.formatted(date: .omitted, time: .shortened))").font(.caption2.weight(.semibold))
                    .padding(.horizontal, 6).padding(.vertical, 3).background(.regularMaterial, in: .capsule)
            }
            .annotationTitles(.hidden)
        }
    }
}

extension Orbit.Ground {
    var coordinate: CLLocationCoordinate2D { .init(latitude: latitude, longitude: longitude) }
}

/// The path across the sky: north at the top, straight up in the middle.
private struct SkyPlot: View {
    let pass: Orbit.Pass
    let now: Date

    var body: some View {
        Canvas { context, size in
            let radius = min(size.width, size.height) / 2 - 18, middle = CGPoint(x: size.width / 2, y: size.height / 2)
            func point(_ p: Orbit.Pass.Point) -> CGPoint {
                let r = radius * (90 - p.elevation) / 90, a = p.azimuth * .pi / 180
                return CGPoint(x: middle.x + r * sin(a), y: middle.y - r * cos(a))
            }
            for ring in [1, 2 / 3, 1 / 3] as [CGFloat] {
                let r = radius * ring
                context.stroke(Path(ellipseIn: CGRect(x: middle.x - r, y: middle.y - r, width: 2 * r, height: 2 * r)), with: .color(.secondary.opacity(0.35)))
            }
            for (name, dx, dy) in [("N", 0, -1), ("E", 1, 0), ("S", 0, 1), ("W", -1, 0)] as [(String, CGFloat, CGFloat)] {
                context.draw(Text(name).font(.caption.weight(.semibold)).foregroundStyle(.secondary), at: CGPoint(x: middle.x + (radius + 10) * dx, y: middle.y + (radius + 10) * dy))
            }
            var path = Path()
            path.addLines(pass.points.map(point))
            context.stroke(path, with: .color(.accentColor), style: StrokeStyle(lineWidth: 3, lineCap: .round))
            if let first = pass.points.first { context.fill(Path(ellipseIn: CGRect(origin: point(first), size: .zero).insetBy(dx: -4, dy: -4)), with: .color(.accentColor)) }
            if (pass.rise...pass.set).contains(now), let here = pass.points.min(by: { abs($0.time.timeIntervalSince(now)) < abs($1.time.timeIntervalSince(now)) }) {
                context.fill(Path(ellipseIn: CGRect(origin: point(here), size: .zero).insetBy(dx: -8, dy: -8)), with: .color(.orange))
            }
        }
        .accessibilityLabel("Path across the sky, \(Int(pass.maxElevation)) degrees at its highest")
    }
}

// MARK: - APRS packets and pictures

struct PacketsView: View {
    @Environment(AppModel.self) private var model
    @State private var callsign = ""
    @State private var search = ""
    @State private var hours = 24
    @State private var export: URL?
    @State private var failure: String?

    var body: some View {
        Loading("\(callsign)\(hours)", every: 30) {
            try await model.client!.get("/aprs/packets", ["callsign": callsign.isEmpty ? nil : callsign.uppercased(), "hours": hours, "limit": 200], as: AprsPackets.self)
        } content: { data in
            List {
                Picker("Period", selection: $hours) { ForEach([1, 6, 24, 168], id: \.self) { Text($0 == 168 ? "7 days" : "\($0) h") } }.pickerStyle(.segmented)
                Section(Format.count(data.total, "packet")) {
                    ForEach(data.packets.items) { packet in
                        DisclosureGroup {
                            if let weather = packet.weather { WeatherFacts(weather: weather) }
                            if let path = packet.path { LabeledContent("Path") { Text(path).font(.caption.monospaced()) } }
                            if let raw = packet.packet { Text(raw).font(.caption.monospaced()).textSelection(.enabled) }
                        } label: {
                            VStack(alignment: .leading, spacing: 2) {
                                HStack {
                                    Text(packet.callsign).font(.subheadline.weight(.semibold))
                                    if packet.overRadio { Chip(text: "Radio", color: .green) }
                                    if packet.isWeather == true { Image(systemName: "cloud.sun").foregroundStyle(.secondary) }
                                    Spacer()
                                    Text(packet.timestamp.flatMap(Stamp.date)?.formatted(date: .omitted, time: .standard) ?? "").font(.caption).foregroundStyle(.secondary)
                                }
                                if let comment = packet.comment, !comment.isEmpty { Text(comment).font(.footnote).foregroundStyle(.secondary).lineLimit(2) }
                            }
                        }
                    }
                }
            }
        }
        .searchable(text: $search, prompt: "Callsign").autocorrectionDisabled().textInputAutocapitalization(.characters)
        .onSubmit(of: .search) { callsign = search.trimmingCharacters(in: .whitespaces) }
        .onChange(of: search) { if search.isEmpty { callsign = "" } }
        .navigationTitle("APRS packets")
        .toolbar {
            Menu("Export", systemImage: "square.and.arrow.up") {
                Button("Spreadsheet (CSV)") { save("csv") }
                Button("Map file (GeoJSON)") { save("geojson") }
            }
        }
        .sheet(isPresented: Binding { export != nil } set: { if !$0 { export = nil } }) { if let export { ShareSheet(items: [export]) } }
        .failureAlert($failure)
    }

    private func save(_ format: String) {
        Task {
            do { export = try await model.client!.download("/aprs/export", ["format": format, "hours": hours], to: "aprs.\(format)") }
            catch { failure = error.localizedDescription }
        }
    }
}

private struct WeatherFacts: View {
    let weather: AprsWeather
    var body: some View {
        if let t = weather.tempF { LabeledContent("Temperature", value: "\(Int(t))°F") }
        if let h = weather.humidityPct { LabeledContent("Humidity", value: "\(Int(h))%") }
        if let w = weather.windSpeedMph { LabeledContent("Wind", value: "\(Int(w)) mph" + (weather.windGustMph.map { ", gusts \(Int($0))" } ?? "")) }
        if let p = weather.pressureMbar { LabeledContent("Pressure", value: "\(p.formatted()) mbar") }
        if let r = weather.rain24hIn { LabeledContent("Rain, 24 h", value: "\(r.formatted()) in") }
    }
}

struct PicturesView: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        Loading {
            try await model.client!.get("/files/browse", ["mode": "sstv", "limit": 100], as: RecordingPage.self)
        } content: { page in
            if page.items.items.isEmpty {
                ContentUnavailableView("No pictures yet", systemImage: "photo.on.rectangle.angled", description: Text("Pictures sent over the air by slow-scan TV show up here."))
            } else {
                ScrollView {
                    LazyVGrid(columns: [GridItem(.adaptive(minimum: 150), spacing: 12)], spacing: 12) {
                        ForEach(page.items.items) { item in
                            VStack(alignment: .leading) {
                                ServerImage(path: "/files/\(item.id)/image")
                                NavigationLink(value: Route.recording(item.id)) {
                                    VStack(alignment: .leading) {
                                        Text(Format.frequency(item.frequencyHz)).font(.caption.weight(.semibold))
                                        Text(item.date?.formatted(date: .abbreviated, time: .shortened) ?? "").font(.caption2).foregroundStyle(.secondary)
                                    }
                                }
                            }
                        }
                    }.padding()
                }
            }
        }
        .navigationTitle("Pictures (SSTV)")
    }
}

// MARK: - On the air now

struct OnAirView: View {
    @Environment(AppModel.self) private var model
    @State private var band: String?

    var body: some View {
        Loading(every: 120) {
            try await model.client!.get("/stats/activity/feeds", as: ActivityFeeds.self)
        } content: { feeds in
            List {
                Picker("Band", selection: $band) { Text("All bands").tag(String?.none); ForEach(BandPlan.bands) { Text($0.name).tag(String?($0.name)) } }
                spots("Parks on the Air", feeds.pota)
                spots("Summits on the Air", feeds.sota)
                if let contests = feeds.contests?.items, !contests.isEmpty {
                    Section("Contests") {
                        ForEach(contests, id: \.self) { contest in
                            if let link = contest.url.flatMap(URL.init) { Link(destination: link) { LabeledContent(contest.title, value: contest.dates ?? "") } }
                            else { LabeledContent(contest.title, value: contest.dates ?? "") }
                        }
                    }
                }
            }
        }
        .navigationTitle("On the air now")
    }

    @ViewBuilder private func spots(_ title: String, _ list: Lossy<ActivityFeeds.Spot>?) -> some View {
        // A feed that's been switched off upstream sends placeholder rows without a frequency.
        let items = (list?.items ?? []).filter { $0.frequencyKhz != nil && (band == nil || BandPlan.band($0.frequencyKhz! * 1000)?.name == band) }
        if !items.isEmpty {
            Section(title) {
                ForEach(items, id: \.self) { spot in
                    VStack(alignment: .leading, spacing: 2) {
                        HStack {
                            Text(spot.callsign ?? "").font(.subheadline.weight(.semibold))
                            Spacer()
                            Text("\(Format.frequency(spot.frequencyKhz.map { $0 * 1000 })) \(spot.mode ?? "")").font(.footnote).monospacedDigit()
                        }
                        Text([spot.reference, spot.name, spot.location].compactMap { $0 }.filter { $0 != "None" }.joined(separator: " · ")).font(.caption).foregroundStyle(.secondary).lineLimit(2)
                        Text(Format.ago(spot.spottedAt.flatMap(Stamp.date))).font(.caption2).foregroundStyle(.tertiary)
                    }
                }
            }
        }
    }
}
