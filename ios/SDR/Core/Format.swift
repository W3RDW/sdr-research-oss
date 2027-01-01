import Foundation
import SwiftUI

/// The server's timestamps are UTC but usually don't say so.
enum Stamp {
    private static let lock = NSLock()
    private static let parser: DateFormatter = {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.timeZone = TimeZone(identifier: "UTC")
        f.dateFormat = "yyyy-MM-dd'T'HH:mm:ss"
        return f
    }()
    private static let days: DateFormatter = {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.dateFormat = "yyyy-MM-dd"
        return f
    }()

    static func date(_ text: String) -> Date? {
        guard text.count >= 19 else { return nil }
        let base = String(text.prefix(19)).replacingOccurrences(of: " ", with: "T")
        var rest = text.dropFirst(19)
        var fraction = 0.0
        if rest.first == "." {
            let digits = rest.dropFirst().prefix { $0.isNumber }
            fraction = Double("0." + digits) ?? 0
            rest = rest.dropFirst(digits.count + 1)
        }
        var offset = 0.0
        if let sign = rest.first, sign == "+" || sign == "-" {
            let digits = rest.dropFirst().filter(\.isNumber)
            guard digits.count >= 2, let hours = Double(digits.prefix(2)) else { return nil }
            offset = (hours * 3600 + (Double(digits.dropFirst(2).prefix(2)) ?? 0) * 60) * (sign == "-" ? -1 : 1)
        }
        lock.lock(); defer { lock.unlock() }
        return parser.date(from: base)?.addingTimeInterval(fraction - offset)
    }

    static func day(_ text: String) -> Date? {
        lock.lock(); defer { lock.unlock() }
        return days.date(from: String(text.prefix(10)))
    }

    static func text(_ date: Date) -> String {
        lock.lock(); defer { lock.unlock() }
        return parser.string(from: date)
    }
}

enum Format {
    static func compass(_ degrees: Double) -> String {
        ["N", "NE", "E", "SE", "S", "SW", "W", "NW"][Int((degrees / 45).rounded()) % 8]
    }

    /// "1 packet", "1,204 packets"
    static func count(_ number: Int, _ word: String) -> String { "\(number.formatted()) \(word)\(number == 1 ? "" : "s")" }

    static func frequency(_ hz: Double?) -> String {
        guard let hz, hz > 0 else { return "Unknown frequency" }
        if hz >= 1_000_000 {
            // Four decimals only when the third one isn't the whole story (446.0125).
            let text = String(format: "%.4f", hz / 1_000_000)
            return (text.hasSuffix("0") ? String(text.dropLast()) : text) + " MHz"
        }
        return hz >= 1000 ? String(format: "%.1f kHz", hz / 1000) : "\(Int(hz)) Hz"
    }

    /// Reads "146.52", "146.52 MHz", "7074 kHz" or "146520000".
    static func parseFrequency(_ text: String) -> Double? {
        let lower = text.lowercased().replacingOccurrences(of: ",", with: ".").trimmingCharacters(in: .whitespaces)
        let digits = lower.prefix { $0.isNumber || $0 == "." }
        guard let value = Double(digits), value > 0 else { return nil }
        let unit = lower.dropFirst(digits.count).trimmingCharacters(in: .whitespaces)
        switch unit {
        case "ghz": return value * 1e9
        case "mhz", "m": return value * 1e6
        case "khz", "k": return value * 1e3
        case "hz": return value
        case "": return value < 3000 ? value * 1e6 : value < 1_000_000 ? value * 1e3 : value
        default: return nil
        }
    }

    static func duration(_ seconds: Double?) -> String {
        guard let seconds, seconds.isFinite, seconds >= 0 else { return "–:––" }
        let total = Int(seconds.rounded())
        return total >= 3600 ? String(format: "%d:%02d:%02d", total / 3600, total / 60 % 60, total % 60)
            : String(format: "%d:%02d", total / 60, total % 60)
    }

    static func span(_ seconds: Double) -> String {
        let s = Int(max(0, seconds))
        // Always two neighbouring units: "4h 0m", never "4h 44s".
        if s >= 86_400 { return "\(s / 86_400)d \(s % 86_400 / 3600)h" }
        if s >= 3600 { return "\(s / 3600)h \(s % 3600 / 60)m" }
        return s >= 60 ? "\(s / 60)m \(s % 60)s" : "\(s)s"
    }

    static func ago(_ date: Date?) -> String {
        guard let date else { return "never" }
        let gap = Date.now.timeIntervalSince(date)
        if gap < 5 { return "just now" }
        return gap < 86_400 ? span(gap) + " ago" : date.formatted(date: .abbreviated, time: .shortened)
    }

    static func bytes(_ count: Int64?) -> String { count?.formatted(.byteCount(style: .file)) ?? "–" }

    static func tag(_ tag: String) -> String { tag.replacingOccurrences(of: "_", with: " ") }

    static func mode(_ mode: String) -> String {
        switch mode.lowercased() {
        case "cw": "Morse"
        case "voice": "Voice"
        case "aprs": "APRS"
        case "hfdl": "HFDL"
        case "sstv": "SSTV"
        default: mode.uppercased()
        }
    }

    static func modeIcon(_ mode: String) -> String {
        switch mode.lowercased() {
        case "cw": "dot.radiowaves.right"
        case "voice": "waveform"
        case "aprs": "mappin.and.ellipse"
        case "hfdl": "airplane"
        case "sstv": "photo"
        case "ft8", "ft4", "wspr": "antenna.radiowaves.left.and.right"
        default: "radio"
        }
    }

    static func modeColor(_ mode: String) -> Color {
        switch mode.lowercased() {
        case "cw": .orange
        case "voice": .green
        case "aprs": .blue
        case "hfdl": .cyan
        case "sstv": .pink
        default: .secondary
        }
    }
}
