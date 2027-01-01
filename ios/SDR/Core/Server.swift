import Foundation
import Observation
import Security

/// How a server wants requests signed. The SDR API has no login of its own, so this covers
/// whatever proxy sits in front of it.
enum ServerAuth: Codable, Hashable {
    case none
    case basic(user: String, password: String)
    case bearer(String)
    case headers([HeaderField])

    struct HeaderField: Codable, Hashable, Identifiable {
        var id = UUID()
        var name = ""
        var value = ""
    }

    var requestHeaders: [String: String] {
        switch self {
        case .none: return [:]
        case let .basic(user, password):
            return ["Authorization": "Basic " + Data("\(user):\(password)".utf8).base64EncodedString()]
        case let .bearer(token): return ["Authorization": "Bearer \(token)"]
        case let .headers(fields):
            return Dictionary(fields.filter { !$0.name.isEmpty }.map { ($0.name, $0.value) }, uniquingKeysWith: { $1 })
        }
    }
}

struct Server: Codable, Hashable, Identifiable {
    var id = UUID()
    var name: String
    var url: URL
    /// Off by default: the API accepts edits and deletes without asking who you are.
    var allowsChanges = false

    var host: String {
        let base = url.host() ?? url.absoluteString
        return url.port.map { "\(base):\($0)" } ?? base
    }

    /// Turns what someone types ("sdr.example.com", "http://10.0.0.5:8080/") into base addresses to try, best first.
    static func candidates(for input: String) -> [URL] {
        var text = input.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, text.rangeOfCharacter(from: .whitespaces) == nil else { return [] }
        let lower = text.lowercased()
        let schemes: [String]
        if lower.hasPrefix("https://") { schemes = ["https"]; text = String(text.dropFirst(8)) }
        else if lower.hasPrefix("http://") { schemes = ["http"]; text = String(text.dropFirst(7)) }
        else if lower.contains("://") { return [] }
        else { schemes = ["https", "http"] }
        return schemes.compactMap { scheme in
            guard var parts = URLComponents(string: "\(scheme)://\(text)"), let host = parts.host, !host.isEmpty else { return nil }
            if scheme == "http", schemes.count > 1, !isPrivate(host: host) { return nil }
            parts.query = nil
            parts.fragment = nil
            parts.user = nil
            parts.password = nil
            var path = parts.path
            if let range = path.range(of: "/api/v1") { path = String(path[..<range.lowerBound]) }
            while path.hasSuffix("/") { path.removeLast() }
            parts.path = path
            return parts.url
        }
    }

    /// Plain http is only ever tried automatically on hosts that can't be out on the internet.
    static func isPrivate(host: String) -> Bool {
        let host = host.lowercased()
        if host == "localhost" || host.hasSuffix(".local") || !host.contains(".") { return true }
        let octets = host.split(separator: ".").compactMap { UInt8($0) }
        guard octets.count == 4, host.split(separator: ".").count == 4 else { return false }
        switch (octets[0], octets[1]) {
        case (10, _), (127, _), (192, 168): return true
        case (172, 16...31), (100, 64...127): return true
        default: return false
        }
    }
}

/// The saved servers. Addresses live in UserDefaults, sign-in details only in the Keychain.
@Observable
final class ServerStore {
    private(set) var servers: [Server] = []
    private(set) var selectedID: UUID?
    @ObservationIgnored private let defaults: UserDefaults
    @ObservationIgnored private let vault: SecretVault

    init(defaults: UserDefaults = .standard, vault: SecretVault = KeychainVault()) {
        self.defaults = defaults
        self.vault = vault
        if let data = defaults.data(forKey: "servers"), let saved = try? JSONDecoder().decode([Server].self, from: data) {
            servers = saved
        }
        selectedID = defaults.string(forKey: "selectedServer").flatMap(UUID.init)
        if selected == nil { selectedID = servers.first?.id }
    }

    var selected: Server? { servers.first { $0.id == selectedID } }

    func auth(for server: Server) -> ServerAuth {
        vault.read(server.id.uuidString).flatMap { try? JSONDecoder().decode(ServerAuth.self, from: $0) } ?? .none
    }

    func save(_ server: Server, auth: ServerAuth) throws {
        if case .none = auth { vault.delete(server.id.uuidString) }
        else { try vault.write(server.id.uuidString, JSONEncoder().encode(auth)) }
        if let index = servers.firstIndex(where: { $0.id == server.id }) { servers[index] = server }
        else { servers.append(server) }
        if selectedID == nil { selectedID = server.id }
        persist()
    }

    func select(_ server: Server) {
        selectedID = server.id
        persist()
    }

    func remove(_ server: Server) {
        vault.delete(server.id.uuidString)
        servers.removeAll { $0.id == server.id }
        if selectedID == server.id { selectedID = servers.first?.id }
        persist()
    }

    private func persist() {
        defaults.set(try? JSONEncoder().encode(servers), forKey: "servers")
        defaults.set(selectedID?.uuidString, forKey: "selectedServer")
    }
}

protocol SecretVault {
    func read(_ key: String) -> Data?
    func write(_ key: String, _ data: Data) throws
    func delete(_ key: String)
}

struct KeychainVault: SecretVault {
    struct Failure: LocalizedError {
        let status: OSStatus
        var errorDescription: String? { "The Keychain couldn't save the sign-in details (\(status))." }
    }

    private func query(_ key: String) -> [String: Any] {
        [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: (Bundle.main.bundleIdentifier ?? "sdr") + ".server", kSecAttrAccount as String: key]
    }

    func read(_ key: String) -> Data? {
        var query = query(key)
        query[kSecReturnData as String] = true
        var result: CFTypeRef?
        return SecItemCopyMatching(query as CFDictionary, &result) == errSecSuccess ? result as? Data : nil
    }

    func write(_ key: String, _ data: Data) throws {
        delete(key)
        var query = query(key)
        query[kSecValueData as String] = data
        // Background refresh needs it while the phone is locked; it never leaves this device.
        query[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        let status = SecItemAdd(query as CFDictionary, nil)
        guard status == errSecSuccess else { throw Failure(status: status) }
    }

    func delete(_ key: String) { SecItemDelete(query(key) as CFDictionary) }
}
