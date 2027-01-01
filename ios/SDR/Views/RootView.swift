import SwiftUI

struct RootView: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        @Bindable var model = model
        if let client = model.client {
            TabView(selection: $model.tab) {
                Tab("Live", systemImage: "dot.radiowaves.left.and.right", value: .live) { LiveView().playerBar() }
                Tab("Recordings", systemImage: "waveform", value: .recordings) { RecordingsView().playerBar() }
                Tab("Map", systemImage: "map", value: .map) { StationMap().playerBar() }
                Tab("Spectrum", systemImage: "chart.bar.xaxis", value: .spectrum) { SpectrumView().playerBar() }
                Tab("More", systemImage: "ellipsis", value: .more) { MoreView().playerBar() }
            }
            .id(ObjectIdentifier(client)) // a new server starts every screen afresh
            .sheet(item: $model.opened) { link in
                NavigationStack {
                    RecordingView(id: link.id).routes()
                        .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Done") { model.opened = nil } } }
                }
                .environment(model)
            }
        } else {
            NavigationStack { WelcomeView() }
        }
    }
}

struct WelcomeView: View {
    /// DEFAULT_SERVER from Config/App.xcconfig; empty when the build names none.
    private static let suggestion = Bundle.main.object(forInfoDictionaryKey: "SDRDefaultServer") as? String ?? ""
    @State private var adding = false
    @State private var address = ""

    var body: some View {
        ContentUnavailableView {
            Label("Connect to a station", systemImage: "antenna.radiowaves.left.and.right")
        } description: {
            Text("Pick a server to listen to. You can add more and switch between them.")
        } actions: {
            if Self.suggestion.isEmpty {
                Button("Add a server") { address = ""; adding = true }.buttonStyle(.borderedProminent).controlSize(.large)
            } else {
                Button("Use \(Self.suggestion)") { address = Self.suggestion; adding = true }.buttonStyle(.borderedProminent).controlSize(.large)
                Button("Another server") { address = ""; adding = true }
            }
        }
        .sheet(isPresented: $adding) { [address] in ServerEditor(server: nil, address: address) }
    }
}

/// The current server's name; opens the switcher. Sits at the top of every tab.
struct ServerMenu: View {
    @Environment(AppModel.self) private var model
    @State private var managing = false

    var body: some View {
        Menu {
            ForEach(model.servers.servers) { server in
                Button { model.select(server) } label: {
                    if server.id == model.servers.selectedID { Label(server.name, systemImage: "checkmark") } else { Text(server.name) }
                    Text(server.host)
                }
            }
            Divider()
            Button("Manage servers", systemImage: "server.rack") { managing = true }
        } label: {
            Image(systemName: "server.rack")
        }
        .accessibilityLabel("Server: \(model.servers.selected?.name ?? "none")")
        .accessibilityIdentifier("serverMenu")
        .sheet(isPresented: $managing) {
            NavigationStack {
                ServersView().toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done") { managing = false } } }
            }
        }
    }
}

struct ServersView: View {
    @Environment(AppModel.self) private var model
    @State private var editing: Server?
    @State private var adding = false

    var body: some View {
        List {
            Section {
                ForEach(model.servers.servers) { server in
                    HStack {
                        Button { model.select(server) } label: {
                            HStack {
                                Image(systemName: server.id == model.servers.selectedID ? "checkmark.circle.fill" : "circle")
                                    .foregroundStyle(server.id == model.servers.selectedID ? Color.accentColor : .secondary)
                                VStack(alignment: .leading) {
                                    Text(server.name).foregroundStyle(Color.primary)
                                    Text(server.host).font(.caption).foregroundStyle(.secondary)
                                }
                                Spacer()
                            }
                            .contentShape(.rect)
                        }
                        .buttonStyle(.plain)
                        Button("Edit \(server.name)", systemImage: "info.circle") { editing = server }
                            .labelStyle(.iconOnly).buttonStyle(.borderless)
                    }
                    .swipeActions { Button("Remove", role: .destructive) { model.remove(server) } }
                }
                Button("Add server", systemImage: "plus") { adding = true }
            } footer: { Text("Removing a server only removes it from this device.") }
        }
        .navigationTitle("Servers")
        .navigationBarTitleDisplayMode(.inline)
        .sheet(item: $editing) { ServerEditor(server: $0) }
        .sheet(isPresented: $adding) { ServerEditor(server: nil) }
    }
}

struct ServerEditor: View {
    enum SignIn: String, CaseIterable, Identifiable { case none = "None", basic = "Name and password", bearer = "Token", headers = "Custom headers"; var id: Self { self } }

    @Environment(AppModel.self) private var model
    @Environment(\.dismiss) private var dismiss
    let server: Server?

    @State private var address: String
    @State private var name = ""
    @State private var allowsChanges = false
    @State private var signIn = SignIn.none
    @State private var user = ""
    @State private var password = ""
    @State private var token = ""
    @State private var fields = [ServerAuth.HeaderField()]
    @State private var checking = false
    @State private var failure: String?
    @State private var loaded = false

    init(server: Server?, address: String = "") {
        self.server = server
        _address = State(initialValue: address)
    }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("sdr.example.com", text: $address)
                        .textInputAutocapitalization(.never).autocorrectionDisabled().keyboardType(.URL).textContentType(.URL)
                        .accessibilityIdentifier("address")
                        .onSubmit(connect)
                    TextField("Name (optional)", text: $name)
                } header: { Text("Address") } footer: {
                    if let failure { Label(failure, systemImage: "exclamationmark.triangle.fill").foregroundStyle(.red).accessibilityIdentifier("failure") }
                    else { Text("https is used unless you type http://, which only works on your own network.") }
                }
                Section {
                    Picker("Sign-in", selection: $signIn) { ForEach(SignIn.allCases) { Text($0.rawValue) } }
                    switch signIn {
                    case .none: EmptyView()
                    case .basic:
                        TextField("User name", text: $user).textContentType(.username).textInputAutocapitalization(.never).autocorrectionDisabled()
                        SecureField("Password", text: $password).textContentType(.password)
                    case .bearer: SecureField("Token", text: $token)
                    case .headers:
                        ForEach($fields) { $field in
                            HStack {
                                TextField("Header", text: $field.name).textInputAutocapitalization(.never).autocorrectionDisabled()
                                SecureField("Value", text: $field.value)
                            }
                        }
                        Button("Add header", systemImage: "plus") { fields.append(.init()) }
                    }
                } footer: { Text("Only needed if your server sits behind a login, such as a Cloudflare Access service token. Kept in this device's Keychain.") }
                Section {
                    Toggle("Allow changes", isOn: $allowsChanges)
                } footer: { Text("Lets you edit transcripts, tags and alert rules, delete recordings and run maintenance. With this off, the app only reads.") }
                if let server {
                    Button("Remove server", role: .destructive) { model.remove(server); dismiss() }
                }
            }
            .navigationTitle(server == nil ? "Add server" : "Edit server")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    if checking { ProgressView() } else {
                        Button(server == nil ? "Connect" : "Save", action: connect)
                            .disabled(address.trimmingCharacters(in: .whitespaces).isEmpty)
                    }
                }
            }
            .interactiveDismissDisabled(checking)
            .onAppear(perform: fill)
        }
    }

    private var auth: ServerAuth {
        switch signIn {
        case .none: .none
        case .basic: .basic(user: user, password: password)
        case .bearer: .bearer(token.trimmingCharacters(in: .whitespacesAndNewlines))
        case .headers: .headers(fields.filter { !$0.name.isEmpty })
        }
    }

    private func fill() {
        guard let server, !loaded else { return }
        loaded = true
        address = server.url.absoluteString
        name = server.name
        allowsChanges = server.allowsChanges
        switch model.servers.auth(for: server) {
        case .none: signIn = .none
        case let .basic(user, password): signIn = .basic; self.user = user; self.password = password
        case let .bearer(token): signIn = .bearer; self.token = token
        case let .headers(fields): signIn = .headers; self.fields = fields
        }
    }

    private func connect() {
        guard !checking else { return }
        checking = true
        failure = nil
        Task {
            defer { checking = false }
            do {
                let url = try await APIClient.probe(address, auth: auth)
                var saved = server ?? Server(name: "", url: url)
                saved.url = url
                saved.name = name.trimmingCharacters(in: .whitespaces).isEmpty ? (url.host() ?? address) : name
                saved.allowsChanges = allowsChanges
                try model.save(saved, auth: auth)
                dismiss()
            } catch { failure = error.localizedDescription }
        }
    }
}
