import MapKit
import SwiftUI

struct WeatherView: View {
    enum Page: String, CaseIterable { case now = "Now", forecast = "Forecast", storms = "Storms", radio = "Radio" }
    @State private var page = Page.now

    var body: some View {
        Group {
            switch page {
            case .now: NowPage()
            case .forecast: ForecastPage()
            case .storms: StormsPage()
            case .radio: WeatherRadioPage()
            }
        }
        .safeAreaInset(edge: .top, spacing: 0) {
            Picker("Page", selection: $page) { ForEach(Page.allCases, id: \.self) { Text($0.rawValue) } }.pickerStyle(.segmented).padding(.horizontal).padding(.vertical, 8).background(.bar)
        }
        .navigationTitle("Weather")
        .navigationBarTitleDisplayMode(.inline)
    }
}

private struct WeatherRadioPage: View {
    @Environment(AppModel.self) private var model
    @State private var page = 1

    var body: some View {
        Loading(page, every: page == 1 ? 60 : nil) {
            try await model.client!.get("/files/browse", [
                "mode": "voice", "weather_only": true, "include_preview": true, "include_total": false,
                "frequency_min": 162_397_000, "frequency_max": 162_553_000, "page": page, "limit": 25,
            ], as: RecordingPage.self)
        } content: { result in
            let clips = result.items.items.filter(\.isWeatherRadio)
            List {
                Section {
                    if clips.isEmpty { Text("No broadcasts on this page.").foregroundStyle(.secondary) }
                    ForEach(clips) { clip in RecordingLinkRow(recording: clip, list: clips) }
                } header: { Text("NOAA Weather Radio") }
                  footer: { Text("Recordings may miss alerts. Check official warnings for safety.") }
                if page > 1 { Button("Newer broadcasts") { page -= 1 } }
                if result.hasMore ?? (result.items.items.count == 25) {
                    Button("Older broadcasts") { page += 1 }
                }
            }
        }
    }
}

private struct NowPage: View {
    @Environment(AppModel.self) private var model
    private struct Now { let alerts: [WeatherAlerts.Alert]?; let metars: [Metars.Observation] }

    var body: some View {
        Loading(every: 300) {
            async let alerts: WeatherAlerts? = try? model.client!.get("/stats/weather/alerts")
            async let metars: Metars = model.client!.get("/stats/weather/metars")
            return try await Now(alerts: alerts?.alerts.items, metars: metars.metars.items)
        } content: { now in
            List {
                Section("Alerts") {
                    if now.alerts == nil { Label("Couldn't check for alerts", systemImage: "questionmark.circle").foregroundStyle(.orange) }
                    if now.alerts?.isEmpty == true { Label("No weather alerts here", systemImage: "checkmark.circle").foregroundStyle(.secondary) }
                    ForEach(now.alerts ?? []) { alert in
                        DisclosureGroup {
                            Text(alert.description ?? alert.headline ?? "").font(.footnote)
                            if let advice = alert.instruction { Text(advice).font(.footnote.weight(.semibold)) }
                        } label: {
                            VStack(alignment: .leading) {
                                Label(alert.event ?? "Alert", systemImage: "exclamationmark.triangle.fill").font(.subheadline.weight(.semibold))
                                    .foregroundStyle(alert.severity == "Extreme" || alert.severity == "Severe" ? .red : .orange)
                                if let until = alert.expires.flatMap(Stamp.date) { Text("Until \(until.formatted(date: .abbreviated, time: .shortened))").font(.caption).foregroundStyle(.secondary) }
                            }
                        }
                    }
                }
                Section("Airports nearby") {
                    ForEach(now.metars) { m in
                        DisclosureGroup {
                            if let d = m.dewpointF { LabeledContent("Dew point", value: "\(Int(d))°F") }
                            if let h = m.humidityPct { LabeledContent("Humidity", value: "\(Int(h))%") }
                            if let v = m.visibilityMi { LabeledContent("Visibility", value: "\(v.formatted()) mi") }
                            if let c = m.ceilingFt { LabeledContent("Cloud base", value: "\(Int(c).formatted()) ft") }
                            if let raw = m.rawMetar { Text(raw).font(.caption.monospaced()).textSelection(.enabled) }
                        } label: {
                            HStack {
                                VStack(alignment: .leading) {
                                    Text(m.name ?? m.stationId).font(.subheadline.weight(.semibold)).lineLimit(1)
                                    Text([m.textDescription, m.windSpeedMph.map { $0 == 0 ? "calm" : "wind \(Int($0)) mph" }, m.distanceKm.map { "\(Int($0)) km away" }]
                                        .compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · ")).font(.caption).foregroundStyle(.secondary)
                                }
                                Spacer()
                                if let t = m.tempF { Text("\(Int(t.rounded()))°").font(.title3).monospacedDigit() }
                            }
                        }
                    }
                }
            }
        }
    }
}

private struct ForecastPage: View {
    @Environment(AppModel.self) private var model
    @State private var hourly = false

    var body: some View {
        Loading(hourly) {
            try await model.client!.get("/stats/weather/forecast", ["hourly": hourly], as: Forecast.self)
        } content: { forecast in
            List {
                Toggle("Hour by hour", isOn: $hourly)
                Section([forecast.city, forecast.state].compactMap { $0 }.joined(separator: ", ")) {
                    ForEach(forecast.periods.items.prefix(hourly ? 48 : 20), id: \.self) { p in
                        HStack(alignment: .top) {
                            VStack(alignment: .leading, spacing: 2) {
                                Text(p.name?.isEmpty == false ? p.name! : p.start.flatMap(Stamp.date)?.formatted(.dateTime.weekday().hour()) ?? "").font(.subheadline.weight(.semibold))
                                Text(hourly ? p.shortForecast ?? "" : p.detailedForecast ?? p.shortForecast ?? "").font(.footnote).foregroundStyle(.secondary)
                            }
                            Spacer()
                            VStack(alignment: .trailing) {
                                if let t = p.temp { Text("\(Int(t))°\(p.tempUnit ?? "")").font(.headline).monospacedDigit() }
                                if let rain = p.precipChance, rain > 0 { Label("\(Int(rain))%", systemImage: "drop.fill").font(.caption).foregroundStyle(.blue) }
                            }
                        }
                    }
                }
            }
        }
    }
}

private struct StormsPage: View {
    @Environment(AppModel.self) private var model
    @State private var day = 1
    private struct Storms { let areas: [StormAreas.Area]; let reports: [StormReports.Report]; let talks: [Discussions.Item] }

    var body: some View {
        Loading(day) {
            let client = model.client!
            async let outlook = client.data("/stats/weather/spc-outlook", ["day": day, "layer": "cat"])
            async let reports: StormReports = client.get("/stats/weather/storm-reports")
            async let talks: Discussions = client.get("/stats/weather/mesoscale-discussions")
            return try await Storms(areas: StormAreas.parse(outlook), reports: reports.reports.items, talks: talks.items.items)
        } content: { storms in
            List {
                Section("Storm risk") {
                    Picker("Day", selection: $day) { Text("Today").tag(1); Text("Tomorrow").tag(2); Text("Day 3").tag(3) }.pickerStyle(.segmented)
                    Map(initialPosition: .region(.init(center: .init(latitude: 38.5, longitude: -96), span: .init(latitudeDelta: 32, longitudeDelta: 58)))) {
                        ForEach(storms.areas) { area in
                            ForEach(Array(area.rings.enumerated()), id: \.offset) { _, ring in MapPolygon(coordinates: ring).foregroundStyle(area.color.opacity(0.35)).stroke(area.color, lineWidth: 1) }
                        }
                        ForEach(Array(storms.reports.enumerated()), id: \.offset) { _, report in
                            if let lat = report.lat, let lon = report.lon {
                                Annotation(report.type, coordinate: .init(latitude: lat, longitude: lon)) { Circle().fill(Self.color(report.type)).frame(width: 8, height: 8) }.annotationTitles(.hidden)
                            }
                        }
                    }
                    .frame(height: 260).listRowInsets(EdgeInsets())
                    if storms.areas.isEmpty { Text("No storm areas are outlined for this day.").foregroundStyle(.secondary) }
                    ForEach(storms.areas) { area in Label { Text(area.label) } icon: { Circle().fill(area.color).frame(width: 12, height: 12) } }
                }
                Section("Reports today") {
                    if storms.reports.isEmpty { Text("None so far.").foregroundStyle(.secondary) }
                    ForEach(storms.reports, id: \.self) { r in
                        VStack(alignment: .leading) {
                            HStack {
                                Text("\(r.type.capitalized) · \(r.location ?? ""), \(r.state ?? "")").font(.subheadline.weight(.semibold)).foregroundStyle(Self.color(r.type))
                                Spacer()
                                Text("\(r.time ?? "") UTC").font(.caption).foregroundStyle(.secondary)
                            }
                            Text(r.comments ?? "").font(.footnote).foregroundStyle(.secondary)
                        }
                    }
                }
                if !storms.talks.isEmpty {
                    Section("Forecaster discussions") {
                        ForEach(storms.talks, id: \.self) { t in if let link = t.link.flatMap(URL.init) { Link(t.title ?? "Discussion", destination: link) } }
                    }
                }
                Section {} footer: { Text("From the US National Weather Service and Storm Prediction Center.") }
            }
        }
    }

    static func color(_ type: String) -> Color { switch type { case "tornado": .red; case "hail": .green; case "wind": .blue; default: .gray } }
}

/// The risk areas in the Storm Prediction Center's GeoJSON.
enum StormAreas {
    struct Area: Identifiable { let id: Int; let label: String; let color: Color; let rings: [[CLLocationCoordinate2D]] }

    static func parse(_ data: Data) throws -> [Area] {
        guard let root = try JSONSerialization.jsonObject(with: data) as? [String: Any], let geo = root["geojson"] as? [String: Any],
              let features = geo["features"] as? [[String: Any]] else { return [] }
        return features.enumerated().compactMap { index, feature in
            guard let shape = feature["geometry"] as? [String: Any], let info = feature["properties"] as? [String: Any] else { return nil }
            let polygons: [[[[Double]]]] = (shape["coordinates"] as? [[[[Double]]]]) ?? (shape["coordinates"] as? [[[Double]]]).map { [$0] } ?? []
            let rings = polygons.compactMap { $0.first?.compactMap { $0.count >= 2 ? CLLocationCoordinate2D(latitude: $0[1], longitude: $0[0]) : nil } }
            guard !rings.isEmpty else { return nil }
            return Area(id: index, label: info["LABEL2"] as? String ?? info["LABEL"] as? String ?? "Storm area", color: Color(hex: info["stroke"] as? String ?? "") ?? .green, rings: rings)
        }
    }
}

extension Color {
    init?(hex: String) {
        guard let value = UInt32(hex.trimmingCharacters(in: ["#"]), radix: 16), hex.count >= 6 else { return nil }
        self.init(red: Double(value >> 16 & 255) / 255, green: Double(value >> 8 & 255) / 255, blue: Double(value & 255) / 255)
    }
}
