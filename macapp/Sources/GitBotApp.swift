import AppKit
import Foundation
import SwiftUI

// MARK: - Models

struct AIModelItem: Codable, Identifiable, Hashable {
    let id: String
    let name: String
}

struct AIProviderInfo: Codable, Identifiable, Hashable {
    let id: String
    let display_name: String
    let installed: Bool
    let binary: String?
    let authenticated: Bool
    let status_detail: String
    let models: [AIModelItem]

    var isReady: Bool { installed && authenticated }
}

struct ProvidersPayload: Codable {
    let active_provider: String
    let active_model: String
    let provider_models: [String: String]
    let auto_commit: Bool
    let notifications: Bool
    let repos: [String]
    let providers: [AIProviderInfo]
}

enum SidebarSelection: Hashable {
    case provider(String)
    case runtime
}

// MARK: - Bot Runner & State Store

@MainActor
final class GitBotStore: ObservableObject {
    @Published var providers: [AIProviderInfo] = []
    @Published var activeProvider: String = "claude-cli"
    @Published var activeModel: String = "sonnet"
    @Published var providerModels: [String: String] = [:]
    @Published var autoCommit: Bool = true
    @Published var notifications: Bool = true
    @Published var repos: [String] = []

    @Published var isLoadingProviders: Bool = false
    @Published var lastError: String?
    @Published var statusBanner: String?

    @Published var isTestingModel: Bool = false
    @Published var testOutput: String?
    @Published var testSucceeded: Bool?

    @Published var daemonRunning: Bool = false
    @Published var daemonPID: Int32?
    @Published var daemonLogs: String = ""

    private var daemonProcess: Process?
    private var logTimer: Timer?

    var gitbotExecutablePath: String {
        if let bundled = Bundle.main.resourceURL?.appendingPathComponent("gitbot-cli").path,
           FileManager.default.isExecutableFile(atPath: bundled) {
            return bundled
        }
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        let localBin = "\(home)/.local/bin/gitbot"
        if FileManager.default.isExecutableFile(atPath: localBin) {
            return localBin
        }
        return "/usr/local/bin/gitbot"
    }

    var daemonLogURL: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".gitbot")
            .appendingPathComponent("daemon.log")
    }

    var activeProviderDisplayName: String {
        providers.first(where: { $0.id == activeProvider })?.display_name ?? activeProvider
    }

    init() {
        refreshProviders()
        startDaemon()
        loadLogs()
        logTimer = Timer.scheduledTimer(withTimeInterval: 3.0, repeats: true) { [weak self] _ in
            Task { @MainActor in
                self?.loadLogs()
            }
        }
    }

    deinit {
        logTimer?.invalidate()
        daemonProcess?.terminate()
    }

    private func baseEnvironment() -> [String: String] {
        var env = ProcessInfo.processInfo.environment
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        let extra = [
            "\(home)/.local/bin",
            "\(home)/.gemini/bin",
            "/opt/homebrew/bin",
            "/usr/local/bin",
            "/usr/bin",
            "/bin",
        ].joined(separator: ":")
        let existing = env["PATH"] ?? ""
        env["PATH"] = existing.isEmpty ? extra : "\(extra):\(existing)"
        return env
    }

    private nonisolated func runGitBotSync(executable: String, env: [String: String], args: [String]) -> (Int32, String, String) {
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: executable)
        proc.arguments = args
        proc.environment = env

        let outPipe = Pipe()
        let errPipe = Pipe()
        proc.standardOutput = outPipe
        proc.standardError = errPipe

        do {
            try proc.run()
            let outData = outPipe.fileHandleForReading.readDataToEndOfFile()
            let errData = errPipe.fileHandleForReading.readDataToEndOfFile()
            proc.waitUntilExit()
            let stdout = String(data: outData, encoding: .utf8) ?? ""
            let stderr = String(data: errData, encoding: .utf8) ?? ""
            return (proc.terminationStatus, stdout, stderr)
        } catch {
            return (-1, "", error.localizedDescription)
        }
    }

    func refreshProviders() {
        isLoadingProviders = true
        lastError = nil
        let exe = gitbotExecutablePath
        let env = baseEnvironment()

        Task.detached { [weak self] in
            guard let self else { return }
            let (code, stdout, stderr) = self.runGitBotSync(executable: exe, env: env, args: ["providers", "--json"])
            await MainActor.run {
                self.isLoadingProviders = false
                guard code == 0, let data = stdout.data(using: .utf8) else {
                    self.lastError = stderr.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                        ? "Failed to query gitbot providers (exit \(code))"
                        : stderr.trimmingCharacters(in: .whitespacesAndNewlines)
                    return
                }
                do {
                    let payload = try JSONDecoder().decode(ProvidersPayload.self, from: data)
                    self.providers = payload.providers
                    self.activeProvider = payload.active_provider
                    self.activeModel = payload.active_model
                    self.providerModels = payload.provider_models
                    self.autoCommit = payload.auto_commit
                    self.notifications = payload.notifications
                    self.repos = payload.repos
                } catch {
                    self.lastError = "Failed to decode providers JSON: \(error.localizedDescription)"
                }
            }
        }
    }

    func setActive(provider: String, model: String) {
        let trimmed = model.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        lastError = nil
        statusBanner = nil
        let exe = gitbotExecutablePath
        let env = baseEnvironment()

        Task.detached { [weak self] in
            guard let self else { return }
            let (code, stdout, stderr) = self.runGitBotSync(
                executable: exe,
                env: env,
                args: ["config", "set", "--provider", provider, "--model", trimmed]
            )
            await MainActor.run {
                if code == 0 {
                    self.activeProvider = provider
                    self.activeModel = trimmed
                    self.providerModels[provider] = trimmed
                    self.statusBanner = stdout.trimmingCharacters(in: .whitespacesAndNewlines)
                } else {
                    self.lastError = stderr.trimmingCharacters(in: .whitespacesAndNewlines)
                }
            }
        }
    }

    func setFlag(autoCommit: Bool? = nil, notifications: Bool? = nil) {
        var args = ["config", "set"]
        if let autoCommit {
            args.append(contentsOf: ["--auto-commit", autoCommit ? "on" : "off"])
        }
        if let notifications {
            args.append(contentsOf: ["--notifications", notifications ? "on" : "off"])
        }
        let exe = gitbotExecutablePath
        let env = baseEnvironment()

        Task.detached { [weak self] in
            guard let self else { return }
            let (code, _, stderr) = self.runGitBotSync(executable: exe, env: env, args: args)
            await MainActor.run {
                if code == 0 {
                    if let autoCommit { self.autoCommit = autoCommit }
                    if let notifications { self.notifications = notifications }
                } else {
                    self.lastError = stderr.trimmingCharacters(in: .whitespacesAndNewlines)
                }
            }
        }
    }

    func testModel(provider: String, model: String) {
        let trimmed = model.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        isTestingModel = true
        testOutput = "Running `gitbot test --provider \(provider) --model \(trimmed)`..."
        testSucceeded = nil
        let exe = gitbotExecutablePath
        let env = baseEnvironment()

        Task.detached { [weak self] in
            guard let self else { return }
            let (code, stdout, stderr) = self.runGitBotSync(
                executable: exe,
                env: env,
                args: ["test", "--provider", provider, "--model", trimmed]
            )
            await MainActor.run {
                self.isTestingModel = false
                self.testSucceeded = (code == 0)
                let combined = [stdout.trimmingCharacters(in: .whitespacesAndNewlines),
                                stderr.trimmingCharacters(in: .whitespacesAndNewlines)]
                    .filter { !$0.isEmpty }
                    .joined(separator: "\n")
                self.testOutput = combined.isEmpty ? "Exited with status \(code)" : combined
            }
        }
    }

    // MARK: - Managed Shell Bot Daemon (Lives under GitBot.app)

    func startDaemon() {
        if let existing = daemonProcess, existing.isRunning {
            daemonRunning = true
            daemonPID = existing.processIdentifier
            return
        }

        let logDir = daemonLogURL.deletingLastPathComponent()
        try? FileManager.default.createDirectory(at: logDir, withIntermediateDirectories: true)
        if !FileManager.default.fileExists(atPath: daemonLogURL.path) {
            FileManager.default.createFile(atPath: daemonLogURL.path, contents: nil)
        }

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: gitbotExecutablePath)
        proc.arguments = ["daemon"]
        proc.environment = baseEnvironment()

        if let handle = try? FileHandle(forWritingTo: daemonLogURL) {
            handle.seekToEndOfFile()
            proc.standardOutput = handle
            proc.standardError = handle
        }

        proc.terminationHandler = { [weak self] _ in
            Task { @MainActor in
                self?.daemonRunning = false
                self?.daemonPID = nil
                self?.loadLogs()
            }
        }

        do {
            try proc.run()
            daemonProcess = proc
            daemonRunning = true
            daemonPID = proc.processIdentifier
            loadLogs()
        } catch {
            lastError = "Failed to start gitbot daemon: \(error.localizedDescription)"
            daemonRunning = false
            daemonPID = nil
        }
    }

    func stopDaemon() {
        if let proc = daemonProcess, proc.isRunning {
            proc.terminate()
        }
        daemonProcess = nil
        daemonRunning = false
        daemonPID = nil
    }

    func restartDaemon() {
        stopDaemon()
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) { [weak self] in
            self?.startDaemon()
        }
    }

    func stopLaunchdService() {
        let exe = gitbotExecutablePath
        let env = baseEnvironment()
        Task.detached { [weak self] in
            guard let self else { return }
            let (_, stdout, stderr) = self.runGitBotSync(executable: exe, env: env, args: ["service", "stop"])
            await MainActor.run {
                let msg = (stdout + " " + stderr).trimmingCharacters(in: .whitespacesAndNewlines)
                self.statusBanner = "launchd: \(msg)"
            }
        }
    }

    func loadLogs() {
        guard let data = try? Data(contentsOf: daemonLogURL),
              let text = String(data: data, encoding: .utf8) else {
            return
        }
        let lines = text.split(separator: "\n", omittingEmptySubsequences: false)
        let tail = lines.suffix(120).joined(separator: "\n")
        if tail != daemonLogs {
            daemonLogs = tail
        }
    }

    func clearLogs() {
        try? "".write(to: daemonLogURL, atomically: true, encoding: .utf8)
        daemonLogs = ""
    }
}

// MARK: - App Entry Point

@main
struct GitBotMacApp: App {
    @StateObject private var store = GitBotStore()
    @Environment(\.openWindow) private var openWindow

    var body: some Scene {
        Window("GitBot Control Center", id: "main") {
            MainContentView()
                .environmentObject(store)
                .frame(minWidth: 800, minHeight: 560)
        }
        .defaultSize(width: 880, height: 600)

        MenuBarExtra {
            MenuBarContentView(openMain: {
                openWindow(id: "main")
                NSApp.activate(ignoringOtherApps: true)
            })
            .environmentObject(store)
        } label: {
            Label("GitBot", systemImage: store.daemonRunning ? "bolt.circle.fill" : "bolt.slash.circle")
        }
    }
}

// MARK: - Menu Bar View

struct MenuBarContentView: View {
    @EnvironmentObject var store: GitBotStore
    let openMain: () -> Void

    var body: some View {
        Text("Active: \(store.activeProviderDisplayName) / \(store.activeModel)")
            .font(.headline)
        Text("Mode: Active model only (no fallback)")
            .font(.caption)

        Divider()

        ForEach(store.providers) { provider in
            Menu("\(provider.id == store.activeProvider ? "✓ " : "")\(provider.display_name)") {
                if provider.models.isEmpty {
                    Text(provider.installed ? "No models discovered" : "Not installed")
                } else {
                    ForEach(provider.models) { model in
                        Button {
                            store.setActive(provider: provider.id, model: model.id)
                        } label: {
                            let isCurrent = provider.id == store.activeProvider && model.id == store.activeModel
                            Text("\(isCurrent ? "✓ " : "")\(model.name) (\(model.id))")
                        }
                    }
                }
            }
        }

        Divider()

        if store.daemonRunning {
            Button("Stop Bot Daemon (PID \(store.daemonPID ?? 0))") {
                store.stopDaemon()
            }
        } else {
            Button("Start Bot Daemon") {
                store.startDaemon()
            }
        }

        Button("Refresh Clients & Models") {
            store.refreshProviders()
        }

        Divider()

        Button("Open GitBot Control Center...") {
            openMain()
        }
        .keyboardShortcut("o")

        Button("Quit GitBot") {
            store.stopDaemon()
            NSApplication.shared.terminate(nil)
        }
        .keyboardShortcut("q")
    }
}

// MARK: - Main Window View

struct MainContentView: View {
    @EnvironmentObject var store: GitBotStore
    @State private var selection: SidebarSelection? = .provider("claude-cli")

    var body: some View {
        NavigationSplitView {
            List(selection: $selection) {
                Section("AI Clients") {
                    ForEach(store.providers) { provider in
                        HStack(spacing: 8) {
                            Circle()
                                .fill(provider.isReady ? Color.green : (provider.installed ? Color.orange : Color.red))
                                .frame(width: 8, height: 8)
                            VStack(alignment: .leading, spacing: 2) {
                                Text(provider.display_name)
                                    .font(.body.weight(provider.id == store.activeProvider ? .semibold : .regular))
                                Text("\(provider.models.count) model\(provider.models.count == 1 ? "" : "s")")
                                    .font(.caption2)
                                    .foregroundStyle(.secondary)
                            }
                            Spacer()
                            if provider.id == store.activeProvider {
                                Text("ACTIVE")
                                    .font(.caption2.bold())
                                    .padding(.horizontal, 6)
                                    .padding(.vertical, 2)
                                    .background(Color.accentColor.opacity(0.18))
                                    .foregroundStyle(Color.accentColor)
                                    .clipShape(Capsule())
                            }
                        }
                        .tag(SidebarSelection.provider(provider.id))
                    }
                }

                Section("Local Bot") {
                    HStack(spacing: 8) {
                        Circle()
                            .fill(store.daemonRunning ? Color.green : Color.secondary)
                            .frame(width: 8, height: 8)
                        Text("Bot Runtime & Repos")
                    }
                    .tag(SidebarSelection.runtime)
                }
            }
            .listStyle(.sidebar)
            .navigationSplitViewColumnWidth(min: 210, ideal: 235)
        } detail: {
            VStack(spacing: 0) {
                TopStatusBar()
                Divider()
                Group {
                    switch selection {
                    case .provider(let providerID):
                        if let provider = store.providers.first(where: { $0.id == providerID }) {
                            ProviderDetailView(provider: provider)
                        } else if store.isLoadingProviders {
                            ProgressView("Discovering installed AI clients & models...")
                                .frame(maxWidth: .infinity, maxHeight: .infinity)
                        } else {
                            ContentUnavailableView("Select an AI Client", systemImage: "cpu")
                        }
                    case .runtime:
                        BotRuntimeView()
                    case .none:
                        ContentUnavailableView("Select a section", systemImage: "sidebar.left")
                    }
                }
            }
        }
        .onChange(of: store.activeProvider) { _, newValue in
            if selection == nil {
                selection = .provider(newValue)
            }
        }
    }
}

struct TopStatusBar: View {
    @EnvironmentObject var store: GitBotStore

    var body: some View {
        HStack(spacing: 12) {
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 8) {
                    Text("Active:")
                        .foregroundStyle(.secondary)
                    Text("\(store.activeProviderDisplayName) / \(store.activeModel)")
                        .font(.headline)
                    Text("No Fallback")
                        .font(.caption2.bold())
                        .padding(.horizontal, 6)
                        .padding(.vertical, 2)
                        .background(Color.orange.opacity(0.18))
                        .foregroundStyle(.orange)
                        .clipShape(Capsule())
                }
                if let banner = store.statusBanner, !banner.isEmpty {
                    Text(banner)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                } else if let err = store.lastError, !err.isEmpty {
                    Text(err)
                        .font(.caption)
                        .foregroundStyle(.red)
                }
            }

            Spacer()

            HStack(spacing: 6) {
                Circle()
                    .fill(store.daemonRunning ? Color.green : Color.gray)
                    .frame(width: 8, height: 8)
                Text(store.daemonRunning ? "Bot Running" : "Bot Stopped")
                    .font(.caption)
            }
            .padding(.horizontal, 8)
            .padding(.vertical, 4)
            .background(Color.secondary.opacity(0.12))
            .clipShape(Capsule())

            Button {
                if store.daemonRunning { store.stopDaemon() } else { store.startDaemon() }
            } label: {
                Text(store.daemonRunning ? "Stop" : "Start")
            }
            .buttonStyle(.bordered)

            Button {
                store.refreshProviders()
            } label: {
                if store.isLoadingProviders {
                    ProgressView().controlSize(.small)
                } else {
                    Label("Refresh Models", systemImage: "arrow.clockwise")
                }
            }
            .disabled(store.isLoadingProviders)
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 10)
        .background(.bar)
    }
}

// MARK: - Provider Detail View

struct ProviderDetailView: View {
    @EnvironmentObject var store: GitBotStore
    let provider: AIProviderInfo

    @State private var searchText: String = ""
    @State private var customModelID: String = ""

    private var filteredModels: [AIModelItem] {
        let q = searchText.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        if q.isEmpty { return provider.models }
        return provider.models.filter {
            $0.id.lowercased().contains(q) || $0.name.lowercased().contains(q)
        }
    }

    private var selectedModelForProvider: String {
        if store.activeProvider == provider.id {
            return store.activeModel
        }
        return store.providerModels[provider.id] ?? provider.models.first?.id ?? ""
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            // Provider Header Card
            HStack(alignment: .top) {
                VStack(alignment: .leading, spacing: 4) {
                    HStack(spacing: 8) {
                        Text(provider.display_name)
                            .font(.title2.bold())
                        Text(provider.id)
                            .font(.caption.monospaced())
                            .padding(.horizontal, 6)
                            .padding(.vertical, 2)
                            .background(Color.secondary.opacity(0.14))
                            .clipShape(RoundedRectangle(cornerRadius: 4))
                    }
                    Text(provider.status_detail)
                        .font(.callout)
                        .foregroundStyle(provider.isReady ? .green : .orange)
                    if let binary = provider.binary {
                        Text("CLI: \(binary)")
                            .font(.caption.monospaced())
                            .foregroundStyle(.secondary)
                    }
                }
                Spacer()
                Button {
                    let modelToTest = selectedModelForProvider
                    store.testModel(provider: provider.id, model: modelToTest)
                } label: {
                    if store.isTestingModel {
                        ProgressView().controlSize(.small)
                    } else {
                        Label("Test Model", systemImage: "play.fill")
                    }
                }
                .buttonStyle(.borderedProminent)
                .disabled(store.isTestingModel || selectedModelForProvider.isEmpty)
            }
            .padding(12)
            .background(Color.secondary.opacity(0.08))
            .clipShape(RoundedRectangle(cornerRadius: 10))

            // Search + Custom model override
            HStack {
                TextField("Filter available models...", text: $searchText)
                    .textFieldStyle(.roundedBorder)
                TextField("Or enter custom model ID...", text: $customModelID)
                    .textFieldStyle(.roundedBorder)
                    .frame(maxWidth: 220)
                Button("Use Custom") {
                    store.setActive(provider: provider.id, model: customModelID)
                    customModelID = ""
                }
                .disabled(customModelID.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }

            // Models List
            if filteredModels.isEmpty {
                VStack(spacing: 8) {
                    Image(systemName: provider.installed ? "magnifyingglass" : "exclamationmark.triangle")
                        .font(.largeTitle)
                        .foregroundStyle(.secondary)
                    Text(provider.installed ? "No matching models found." : "\(provider.display_name) CLI is not installed.")
                        .font(.headline)
                    Text("If selected, gitbot will run this client directly and print the exact CLI error in your terminal (no fallback).")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .multilineTextAlignment(.center)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                List(filteredModels) { model in
                    let isActive = store.activeProvider == provider.id && store.activeModel == model.id
                    HStack {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(model.name)
                                .font(.body.weight(isActive ? .semibold : .regular))
                            Text(model.id)
                                .font(.caption.monospaced())
                                .foregroundStyle(.secondary)
                        }
                        Spacer()
                        if isActive {
                            Label("Active", systemImage: "checkmark.circle.fill")
                                .foregroundStyle(.green)
                                .font(.callout.bold())
                        } else {
                            Button("Use Model") {
                                store.setActive(provider: provider.id, model: model.id)
                            }
                            .buttonStyle(.bordered)
                        }
                    }
                    .padding(.vertical, 3)
                }
                .listStyle(.inset)
                .clipShape(RoundedRectangle(cornerRadius: 8))
            }

            // Test Result Terminal Box
            if let output = store.testOutput {
                VStack(alignment: .leading, spacing: 4) {
                    HStack {
                        Image(systemName: store.testSucceeded == true ? "checkmark.circle.fill" : (store.testSucceeded == false ? "xmark.octagon.fill" : "terminal"))
                            .foregroundStyle(store.testSucceeded == true ? .green : (store.testSucceeded == false ? .red : .secondary))
                        Text("Model Test Output")
                            .font(.caption.bold())
                        Spacer()
                        Button("Clear") {
                            store.testOutput = nil
                            store.testSucceeded = nil
                        }
                        .buttonStyle(.plain)
                        .font(.caption)
                    }
                    ScrollView {
                        Text(output)
                            .font(.system(.caption, design: .monospaced))
                            .textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .frame(maxHeight: 90)
                }
                .padding(10)
                .background(Color.black.opacity(0.06))
                .clipShape(RoundedRectangle(cornerRadius: 8))
            }
        }
        .padding(16)
    }
}

// MARK: - Bot Runtime & Repos View

struct BotRuntimeView: View {
    @EnvironmentObject var store: GitBotStore

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                GroupBox("Shell Bot Under GitBot.app") {
                    VStack(alignment: .leading, spacing: 10) {
                        HStack {
                            Text("Daemon Status:")
                                .foregroundStyle(.secondary)
                            Text(store.daemonRunning ? "Running (PID \(store.daemonPID ?? 0))" : "Stopped")
                                .fontWeight(.semibold)
                                .foregroundStyle(store.daemonRunning ? .green : .secondary)
                            Spacer()
                            Button(store.daemonRunning ? "Stop Daemon" : "Start Daemon") {
                                if store.daemonRunning { store.stopDaemon() } else { store.startDaemon() }
                            }
                            Button("Restart") {
                                store.restartDaemon()
                            }
                            Button("Stop Legacy launchd") {
                                store.stopLaunchdService()
                            }
                        }

                        Divider()

                        VStack(alignment: .leading, spacing: 4) {
                            Text("Bundled CLI Runner:")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                            Text(store.gitbotExecutablePath)
                                .font(.caption.monospaced())
                                .textSelection(.enabled)
                        }
                    }
                    .padding(6)
                }

                GroupBox("Global Settings") {
                    VStack(alignment: .leading, spacing: 8) {
                        Toggle("Auto-commit finished tasks", isOn: Binding(
                            get: { store.autoCommit },
                            set: { store.setFlag(autoCommit: $0) }
                        ))
                        Toggle("macOS Notifications", isOn: Binding(
                            get: { store.notifications },
                            set: { store.setFlag(notifications: $0) }
                        ))
                    }
                    .padding(6)
                }

                GroupBox("Daemon Log (~/.gitbot/daemon.log)") {
                    VStack(alignment: .leading, spacing: 8) {
                        HStack {
                            Spacer()
                            Button("Refresh") { store.loadLogs() }
                            Button("Clear") { store.clearLogs() }
                        }
                        ScrollView {
                            Text(store.daemonLogs.isEmpty ? "(No daemon log output yet)" : store.daemonLogs)
                                .font(.system(.caption, design: .monospaced))
                                .textSelection(.enabled)
                                .frame(maxWidth: .infinity, alignment: .leading)
                        }
                        .frame(height: 140)
                        .padding(8)
                        .background(Color.black.opacity(0.06))
                        .clipShape(RoundedRectangle(cornerRadius: 6))
                    }
                    .padding(6)
                }

                GroupBox("Registered Repositories (\(store.repos.count))") {
                    if store.repos.isEmpty {
                        Text("No repositories registered yet. Run `gitbot init` inside any repo.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .padding(6)
                    } else {
                        VStack(alignment: .leading, spacing: 6) {
                            ForEach(store.repos, id: \.self) { repo in
                                HStack {
                                    Text(repo)
                                        .font(.caption.monospaced())
                                        .lineLimit(1)
                                        .truncationMode(.middle)
                                    Spacer()
                                    Button("Reveal") {
                                        NSWorkspace.shared.selectFile(nil, inFileViewerRootedAtPath: repo)
                                    }
                                    .buttonStyle(.bordered)
                                    .controlSize(.small)
                                }
                            }
                        }
                        .padding(6)
                    }
                }
            }
            .padding(16)
        }
    }
}
