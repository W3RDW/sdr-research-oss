import SwiftUI

/// The US amateur band plan, the same table the web viewer uses.
enum BandPlan {
    struct Segment: Hashable { let band, label: String; let low, high: Double; let kind: Kind }
    struct Band: Hashable, Identifiable { let name: String; let low, high: Double; var id: String { name } }
    enum Kind { case cw, digital, phone, fm, repeater, ssb, mixed, atv, beacon, satellite, aprs, simplex, weak, sstv, emcomm

        var color: Color {
            switch self {
            case .cw: .yellow
            case .digital: .blue
            case .phone: .green
            case .fm: .purple
            case .repeater: .pink
            case .ssb, .weak: .cyan
            case .mixed: .orange
            case .atv, .emcomm: .red
            case .beacon: .teal
            case .satellite: .indigo
            case .aprs, .sstv: .pink
            case .simplex: .mint
            }
        }
    }

    static let bands: [Band] = [
        Band(name: "160m", low: 1_800_000, high: 2_000_000),
        Band(name: "80m", low: 3_500_000, high: 4_000_000),
        Band(name: "60m", low: 5_330_500, high: 5_406_500),
        Band(name: "40m", low: 7_000_000, high: 7_300_000),
        Band(name: "30m", low: 10_100_000, high: 10_150_000),
        Band(name: "20m", low: 14_000_000, high: 14_350_000),
        Band(name: "17m", low: 18_068_000, high: 18_168_000),
        Band(name: "15m", low: 21_000_000, high: 21_450_000),
        Band(name: "12m", low: 24_890_000, high: 24_990_000),
        Band(name: "10m", low: 28_000_000, high: 29_700_000),
        Band(name: "6m", low: 50_000_000, high: 54_000_000),
        Band(name: "2m", low: 144_000_000, high: 148_000_000),
        Band(name: "70cm", low: 420_000_000, high: 450_000_000),
    ]

    static let segments: [Segment] = [
        Segment(band: "160m", label: "CW", low: 1_800_000, high: 1_810_000, kind: .cw),
        Segment(band: "160m", label: "CW / Digital", low: 1_810_000, high: 1_840_000, kind: .digital),
        Segment(band: "160m", label: "CW / SSB / Digital", low: 1_840_000, high: 2_000_000, kind: .phone),
        Segment(band: "80m", label: "CW", low: 3_500_000, high: 3_600_000, kind: .cw),
        Segment(band: "80m", label: "CW / Digital", low: 3_570_000, high: 3_600_000, kind: .digital),
        Segment(band: "80m", label: "Phone", low: 3_600_000, high: 3_700_000, kind: .phone),
        Segment(band: "80m", label: "Phone (75m)", low: 3_700_000, high: 4_000_000, kind: .phone),
        Segment(band: "60m", label: "Channel 1 (USB)", low: 5_330_500, high: 5_333_500, kind: .ssb),
        Segment(band: "60m", label: "Channel 2 (USB)", low: 5_346_500, high: 5_349_500, kind: .ssb),
        Segment(band: "60m", label: "Channel 3 (USB)", low: 5_357_000, high: 5_360_000, kind: .ssb),
        Segment(band: "60m", label: "Channel 4 (USB)", low: 5_371_500, high: 5_374_500, kind: .ssb),
        Segment(band: "60m", label: "Channel 5 (USB)", low: 5_403_500, high: 5_406_500, kind: .ssb),
        Segment(band: "40m", label: "CW", low: 7_000_000, high: 7_025_000, kind: .cw),
        Segment(band: "40m", label: "CW / Digital", low: 7_025_000, high: 7_125_000, kind: .digital),
        Segment(band: "40m", label: "Phone", low: 7_125_000, high: 7_300_000, kind: .phone),
        Segment(band: "30m", label: "CW", low: 10_100_000, high: 10_130_000, kind: .cw),
        Segment(band: "30m", label: "CW / Digital", low: 10_130_000, high: 10_150_000, kind: .digital),
        Segment(band: "20m", label: "CW", low: 14_000_000, high: 14_025_000, kind: .cw),
        Segment(band: "20m", label: "CW / Digital", low: 14_025_000, high: 14_150_000, kind: .digital),
        Segment(band: "20m", label: "Phone", low: 14_150_000, high: 14_350_000, kind: .phone),
        Segment(band: "17m", label: "CW", low: 18_068_000, high: 18_095_000, kind: .cw),
        Segment(band: "17m", label: "CW / Digital", low: 18_095_000, high: 18_110_000, kind: .digital),
        Segment(band: "17m", label: "Phone", low: 18_110_000, high: 18_168_000, kind: .phone),
        Segment(band: "15m", label: "CW", low: 21_000_000, high: 21_025_000, kind: .cw),
        Segment(band: "15m", label: "CW / Digital", low: 21_025_000, high: 21_200_000, kind: .digital),
        Segment(band: "15m", label: "Phone", low: 21_200_000, high: 21_450_000, kind: .phone),
        Segment(band: "12m", label: "CW", low: 24_890_000, high: 24_915_000, kind: .cw),
        Segment(band: "12m", label: "CW / Digital", low: 24_915_000, high: 24_930_000, kind: .digital),
        Segment(band: "12m", label: "Phone", low: 24_930_000, high: 24_990_000, kind: .phone),
        Segment(band: "10m", label: "CW", low: 28_000_000, high: 28_070_000, kind: .cw),
        Segment(band: "10m", label: "CW / Digital", low: 28_070_000, high: 28_150_000, kind: .digital),
        Segment(band: "10m", label: "Beacons", low: 28_150_000, high: 28_300_000, kind: .beacon),
        Segment(band: "10m", label: "Phone", low: 28_300_000, high: 29_000_000, kind: .phone),
        Segment(band: "10m", label: "Satellite", low: 29_000_000, high: 29_200_000, kind: .satellite),
        Segment(band: "10m", label: "FM Repeater", low: 29_200_000, high: 29_510_000, kind: .repeater),
        Segment(band: "10m", label: "FM Simplex", low: 29_510_000, high: 29_700_000, kind: .simplex),
        Segment(band: "6m", label: "CW / Beacons", low: 50_000_000, high: 50_100_000, kind: .cw),
        Segment(band: "6m", label: "SSB / CW", low: 50_100_000, high: 50_300_000, kind: .ssb),
        Segment(band: "6m", label: "Digital / Packet", low: 50_300_000, high: 50_600_000, kind: .digital),
        Segment(band: "6m", label: "All Modes", low: 50_600_000, high: 51_000_000, kind: .mixed),
        Segment(band: "6m", label: "FM Repeater", low: 51_000_000, high: 52_000_000, kind: .repeater),
        Segment(band: "6m", label: "FM", low: 52_000_000, high: 54_000_000, kind: .fm),
        Segment(band: "2m", label: "CW / EME", low: 144_000_000, high: 144_100_000, kind: .cw),
        Segment(band: "2m", label: "SSB / CW", low: 144_100_000, high: 144_275_000, kind: .ssb),
        Segment(band: "2m", label: "Beacons / Propagation", low: 144_275_000, high: 144_300_000, kind: .beacon),
        Segment(band: "2m", label: "OSCAR Satellite", low: 144_300_000, high: 144_380_000, kind: .satellite),
        Segment(band: "2m", label: "APRS", low: 144_380_000, high: 144_400_000, kind: .aprs),
        Segment(band: "2m", label: "Satellite", low: 144_400_000, high: 144_500_000, kind: .satellite),
        Segment(band: "2m", label: "FM Repeater Input", low: 144_500_000, high: 144_900_000, kind: .repeater),
        Segment(band: "2m", label: "Weak Signal / SSB", low: 144_900_000, high: 145_100_000, kind: .weak),
        Segment(band: "2m", label: "FM Repeater", low: 145_100_000, high: 145_500_000, kind: .repeater),
        Segment(band: "2m", label: "Packet / Digital", low: 145_500_000, high: 145_800_000, kind: .digital),
        Segment(band: "2m", label: "Satellite", low: 145_800_000, high: 146_000_000, kind: .satellite),
        Segment(band: "2m", label: "FM Repeater Input", low: 146_000_000, high: 146_400_000, kind: .repeater),
        Segment(band: "2m", label: "FM Simplex", low: 146_400_000, high: 146_580_000, kind: .simplex),
        Segment(band: "2m", label: "National Calling Freq", low: 146_520_000, high: 146_520_001, kind: .emcomm),
        Segment(band: "2m", label: "FM Repeater Output", low: 146_610_000, high: 147_000_000, kind: .repeater),
        Segment(band: "2m", label: "FM Repeater Output", low: 147_000_000, high: 147_390_000, kind: .repeater),
        Segment(band: "2m", label: "FM Repeater Input", low: 147_390_000, high: 147_600_000, kind: .repeater),
        Segment(band: "2m", label: "FM Repeater", low: 147_600_000, high: 148_000_000, kind: .repeater),
        Segment(band: "70cm", label: "ATV", low: 420_000_000, high: 426_000_000, kind: .atv),
        Segment(band: "70cm", label: "Mixed / ATV", low: 426_000_000, high: 432_000_000, kind: .mixed),
        Segment(band: "70cm", label: "EME / Weak Signal", low: 432_000_000, high: 432_100_000, kind: .weak),
        Segment(band: "70cm", label: "SSB / CW", low: 432_100_000, high: 433_000_000, kind: .ssb),
        Segment(band: "70cm", label: "Digital / Packet", low: 433_000_000, high: 435_000_000, kind: .digital),
        Segment(band: "70cm", label: "Satellite", low: 435_000_000, high: 438_000_000, kind: .satellite),
        Segment(band: "70cm", label: "ATV / Repeater", low: 438_000_000, high: 442_000_000, kind: .atv),
        Segment(band: "70cm", label: "FM Repeater Output", low: 442_000_000, high: 445_000_000, kind: .repeater),
        Segment(band: "70cm", label: "FM Simplex", low: 445_000_000, high: 446_025_000, kind: .simplex),
        Segment(band: "70cm", label: "National Calling Freq", low: 446_000_000, high: 446_000_001, kind: .emcomm),
        Segment(band: "70cm", label: "FM Repeater Input", low: 447_000_000, high: 450_000_000, kind: .repeater),
    ]

    static let landmarks: [(hz: Double, label: String)] = [
        (144_200_000, "SSB Calling"),
        (144_390_000, "APRS"),
        (146_520_000, "National Simplex Calling"),
        (145_050_000, "Satellite Uplink"),
        (446_000_000, "National Simplex Calling"),
        (432_100_000, "SSB/CW Calling"),
        (7_074_000, "FT8"),
        (7_038_600, "WSPR"),
        (14_074_000, "FT8"),
        (14_095_600, "WSPR"),
        (10_136_000, "FT8"),
        (10_138_700, "WSPR"),
        (3_573_000, "FT8"),
        (3_568_600, "WSPR"),
        (1_840_000, "FT8"),
        (1_836_600, "WSPR"),
        (18_100_000, "FT8"),
        (21_074_000, "FT8"),
        (24_915_000, "FT8"),
        (28_074_000, "FT8"),
        (50_313_000, "FT8"),
        (14_070_000, "PSK31"),
        (7_040_000, "PSK31"),
        (14_230_000, "SSTV"),
        (3_845_000, "SSTV"),
        (14_300_000, "Emergency Net"),
        (7_290_000, "Emergency Net"),
    ]

    static func band(_ hz: Double?) -> Band? {
        guard let hz else { return nil }
        return bands.first { $0.low <= hz && hz <= $0.high }
    }

    /// The narrowest segment the frequency falls in; single-frequency entries match within 500 Hz.
    static func segment(_ hz: Double?) -> Segment? {
        guard let hz else { return nil }
        return segments.filter { seg in
            seg.high - seg.low <= 10 ? abs(hz - seg.low) <= 500 : seg.low <= hz && hz < seg.high
        }.min { $0.high - $0.low < $1.high - $1.low }
    }

    static func describe(_ hz: Double?) -> String? {
        segment(hz).map { "\($0.band) \($0.label)" } ?? band(hz)?.name
    }

    static func landmark(_ hz: Double?) -> String? {
        guard let hz else { return nil }
        return landmarks.first { abs($0.hz - hz) <= 1000 }?.label
    }

    static func segments(in range: ClosedRange<Double>) -> [Segment] {
        segments.filter { $0.high > range.lowerBound && $0.low < range.upperBound && $0.high - $0.low > 10 }
    }
}
