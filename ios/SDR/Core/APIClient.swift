import Foundation

enum APIError: LocalizedError, Equatable {
    case offline(String)
    case timedOut
    case busy
    case rateLimited
    case signInNeeded
    case notAnSDRServer
    case server(Int, String?)
    case unreadable(String)

    var errorDescription: String? {
        switch self {
        case let .offline(reason): return reason
        case .timedOut: return "The server took too long to answer."
        case .busy: return "The server is too busy to finish this right now."
        case .rateLimited: return "The server allows a limited number of requests a minute, and that's used up. Try again in a minute."
        case .signInNeeded: return "This server wants you to sign in. Add the sign-in details in the server's settings."
        case .notAnSDRServer: return "Something answered at this address, but it isn't an SDR server."
        case let .server(code, detail): return detail ?? "The server answered with error \(code)."
        case let .unreadable(what): return "The app couldn't read the server's answer (\(what))."
        }
    }
}

/// One server's API. Cheap to copy and safe to use from anywhere.
final class APIClient: @unchecked Sendable {
    let server: Server
    private let headers: [String: String]
    private let session: URLSession

    init(server: Server, auth: ServerAuth, configuration: URLSessionConfiguration = .default) {
        self.server = server
        headers = auth.requestHeaders
        configuration.timeoutIntervalForRequest = 30
        configuration.waitsForConnectivity = false
        configuration.httpAdditionalHeaders = ["Accept": "application/json", "User-Agent": "SDR-iOS"]
        // Sign-in headers must never follow a redirect to another host.
        session = URLSession(configuration: configuration, delegate: RedirectGuard(), delegateQueue: nil)
    }

    deinit { session.finishTasksAndInvalidate() }

    // MARK: Requests

    func url(_ path: String, _ query: [String: Any?] = [:]) -> URL {
        var parts = URLComponents(url: server.url, resolvingAgainstBaseURL: false)!
        parts.path += "/api/v1" + path
        let items = query.compactMap { key, value -> URLQueryItem? in
            guard let value else { return nil }
            if let flag = value as? Bool { return URLQueryItem(name: key, value: flag ? "true" : "false") }
            return URLQueryItem(name: key, value: "\(value)")
        }.sorted { $0.name < $1.name }
        if !items.isEmpty { parts.queryItems = items }
        // URLComponents leaves "+" alone, and the server would read it as a space.
        parts.percentEncodedQuery = parts.percentEncodedQuery?.replacingOccurrences(of: "+", with: "%2B")
        return parts.url!
    }

    func request(_ url: URL, method: String = "GET", body: [String: Any]? = nil, timeout: TimeInterval = 30) -> URLRequest {
        var request = URLRequest(url: url, timeoutInterval: timeout)
        request.httpMethod = method
        for (name, value) in headers { request.setValue(value, forHTTPHeaderField: name) }
        if let body {
            request.httpBody = try? JSONSerialization.data(withJSONObject: body)
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        return request
    }

    func get<T: Decodable>(_ path: String, _ query: [String: Any?] = [:], as type: T.Type = T.self) async throws -> T {
        let request = request(url(path, query)), start = ContinuousClock.now
        do { return try await decode(send(request)) }
        catch APIError.busy where ContinuousClock.now - start < .seconds(5) {
            // Often a service behind the server failing once, so a second try is worth it.
            try await Task.sleep(for: .seconds(1))
            return try await decode(send(request))
        }
    }

    @discardableResult
    func send<T: Decodable>(_ method: String, _ path: String, _ query: [String: Any?] = [:], body: [String: Any]? = nil,
                            as type: T.Type = T.self) async throws -> T {
        guard server.allowsChanges else {
            throw APIError.server(0, "Changes are turned off for \(server.name). You can turn them on in the server's settings.")
        }
        return try await decode(send(request(url(path, query), method: method, body: body, timeout: 120)))
    }

    func data(_ path: String, _ query: [String: Any?] = [:]) async throws -> Data {
        try await send(request(url(path, query), timeout: 60))
    }

    /// Orbits for the satellites the server follows. They stay good for days while the server's own source is
    /// often slow or down, so a recent copy is used at once and renewed in the background.
    func satellites(now: Date = .now) async throws -> SatellitePasses {
        let file = URL.cachesDirectory.appending(path: "orbits-\(server.id.uuidString).json")
        func fetch() async throws -> SatellitePasses {
            let fresh = try await data("/admin/satellite-passes", ["hours": 24, "min_elevation": 10])
            let parsed: SatellitePasses = try decode(fresh)
            guard !parsed.satellites.items.isEmpty else { throw APIError.server(0, "The server couldn't get any satellite orbits just now.") }
            try? fresh.write(to: file, options: .atomic)
            return parsed
        }
        let saved = try? file.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate
        let age = saved.map { now.timeIntervalSince($0) } ?? .infinity
        guard age < 7 * 86_400, let old = try? Data(contentsOf: file), let kept: SatellitePasses = try? decode(old) else { return try await fetch() }
        if age > 6 * 3600 { Task { _ = try? await fetch() } }
        return kept
    }

    /// Downloads to a file in the caches folder. Used for audio and exports.
    func download(_ path: String, _ query: [String: Any?] = [:], to name: String, timeout: TimeInterval = 120) async throws -> URL {
        let folder = FileManager.default.temporaryDirectory.appending(path: "downloads/\(server.id.uuidString)", directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let target = folder.appending(path: name.replacingOccurrences(of: "/", with: "_"))
        do {
            let (file, response) = try await session.download(for: request(url(path, query), timeout: timeout))
            if let error = Self.problem(response, body: { (try? Data(contentsOf: file, options: .mappedIfSafe)) ?? Data() }) { throw error }
            try? FileManager.default.removeItem(at: target)
            try FileManager.default.moveItem(at: file, to: target)
            return target
        } catch { throw Self.translate(error) }
    }

    func cachedDownload(named name: String) -> URL? {
        let url = FileManager.default.temporaryDirectory
            .appending(path: "downloads/\(server.id.uuidString)/\(name.replacingOccurrences(of: "/", with: "_"))")
        return FileManager.default.fileExists(atPath: url.path()) ? url : nil
    }

    /// Opens the server's event stream and hands over each event's data.
    func events(_ query: [String: Any?] = [:]) -> AsyncThrowingStream<Data?, Error> {
        var request = request(url("/events/stream", query), timeout: 70)
        request.setValue("text/event-stream", forHTTPHeaderField: "Accept")
        return AsyncThrowingStream { continuation in
            let task = Task { [session] in
                do {
                    let (bytes, response) = try await session.bytes(for: request)
                    if let error = Self.problem(response, expectsJSON: false, body: { Data() }) { throw error }
                    continuation.yield(nil) // connected
                    for try await line in bytes.lines where line.hasPrefix("data:") {
                        continuation.yield(Data(line.dropFirst(5).utf8))
                    }
                    continuation.finish()
                } catch { continuation.finish(throwing: Self.translate(error)) }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }

    private func send(_ request: URLRequest) async throws -> Data {
        do {
            let (data, response) = try await session.data(for: request)
            if let error = Self.problem(response, expectsJSON: false, body: { data }) { throw error }
            return data
        } catch { throw Self.translate(error) }
    }

    private func decode<T: Decodable>(_ data: Data) throws -> T {
        do { return try Self.decoder.decode(T.self, from: data) }
        catch {
            if data.first == UInt8(ascii: "<") { throw APIError.notAnSDRServer }
            if case let DecodingError.keyNotFound(key, _) = error { throw APIError.unreadable("\(key.stringValue) is missing") }
            if case let DecodingError.typeMismatch(_, context) = error {
                throw APIError.unreadable(context.codingPath.map(\.stringValue).joined(separator: "."))
            }
            throw APIError.unreadable("not the expected format")
        }
    }

    static let decoder: JSONDecoder = {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        return decoder
    }()

    private static func problem(_ response: URLResponse, expectsJSON: Bool = true, body: () -> Data) -> APIError? {
        guard let http = response as? HTTPURLResponse else { return .notAnSDRServer }
        switch http.statusCode {
        case 200..<300:
            return http.mimeType == "text/html" ? .notAnSDRServer : nil
        case 300..<400, 401, 407: return .signInNeeded
        case 403: return .server(403, detail(in: body()) ?? "The server refused this request.")
        case 429: return .rateLimited
        case 502, 503, 504: return .busy
        default: return .server(http.statusCode, detail(in: body()))
        }
    }

    /// FastAPI puts the reason in "detail": a string, a validation list or an object.
    static func detail(in data: Data) -> String? {
        guard let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return nil }
        if let text = object["detail"] as? String { return text }
        if let list = object["detail"] as? [[String: Any]] { return list.compactMap { $0["msg"] as? String }.first }
        if let inner = object["detail"] as? [String: Any] { return (inner["reason"] ?? inner["status"]) as? String }
        return nil
    }

    static func translate(_ error: Error) -> Error {
        guard let error = error as? URLError else { return error }
        switch error.code {
        case .cancelled: return CancellationError()
        case .timedOut: return APIError.timedOut
        case .notConnectedToInternet, .dataNotAllowed: return APIError.offline("This device is offline.")
        case .cannotFindHost, .dnsLookupFailed: return APIError.offline("No server was found at this address. If it's on a private network, check that you're connected to it.")
        case .cannotConnectToHost, .networkConnectionLost: return APIError.offline("The server isn't answering.")
        case .serverCertificateUntrusted, .serverCertificateHasUnknownRoot, .serverCertificateHasBadDate, .serverCertificateNotYetValid, .secureConnectionFailed:
            return APIError.offline("The server's security certificate isn't trusted by this device.")
        case .appTransportSecurityRequiresSecureConnection:
            return APIError.offline("Plain http only works for servers on your own network. Use https for this address.")
        default: return APIError.offline(error.localizedDescription)
        }
    }
}

private final class RedirectGuard: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest) async -> URLRequest? {
        guard let from = task.originalRequest?.url, let to = request.url, from.host() == to.host(),
              from.scheme == to.scheme || to.scheme == "https" else { return nil }
        return request
    }
}

// MARK: - Connecting

extension APIClient {
    struct Health: Decodable { let status: String }

    /// Finds the first address that really is an SDR server.
    static func probe(_ input: String, auth: ServerAuth, configuration: URLSessionConfiguration = .default) async throws -> URL {
        let candidates = Server.candidates(for: input)
        guard !candidates.isEmpty else { throw APIError.offline("That doesn't look like a server address.") }
        var firstError: Error?
        for url in candidates {
            let client = APIClient(server: Server(name: "", url: url), auth: auth, configuration: configuration)
            do {
                let health: Health = try await client.get("/health")
                guard health.status == "ok" else { throw APIError.notAnSDRServer }
                // "/health" is common, so also ask for something only this API has.
                _ = try await client.get("/files/browse", ["limit": 1, "include_total": false], as: RecordingPage.self)
                return url
            } catch is CancellationError { throw CancellationError() }
            catch { firstError = firstError ?? error }
        }
        throw firstError ?? APIError.notAnSDRServer
    }
}
