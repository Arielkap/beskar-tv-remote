import BeskarTVCore
import Foundation
import SwiftUI

@MainActor
final class RemoteState: ObservableObject {
    @Published var status: RemoteStatus?
    @Published var devices: [AppleTVDevice] = []
    @Published var apps: [TVAppInfo] = []
    @Published var mediaOptions: MediaOptionsResponse?
    @Published var isBusy: Bool = false
    @Published var feedbackText: String?
    @Published var errorMessage: String?

    @Published var isPairingSheetVisible: Bool = false
    @Published var pairingProtocol: String = "companion"
    @Published var pinInput: String = ""
    @Published var textInput: String = ""
    @Published var showAllApps: Bool = false

    private struct QueuedCommand {
        let command: String
        let enqueuedAt: Date
    }

    private let client = DaemonClient()
    private var pollTask: Task<Void, Never>?
    private var activeViews: Int = 0
    private var commandPumpTask: Task<Void, Never>?
    private var pendingCommands: [QueuedCommand] = []
    private var isSendingCommand: Bool = false
    private var lastCommandAt: Date = .distantPast
    private let maxQueuedCommands = 4
    private let commandStaleSeconds: TimeInterval = 2.5

    var selectedDeviceId: String {
        status?.selectedDevice?.id ?? devices.first(where: \.selected)?.id ?? ""
    }

    var isReady: Bool {
        status?.state == "ready"
    }

    var pairedProtocols: [String] {
        status?.selectedDevice?.pairedProtocols ?? []
    }

    func viewAppeared() {
        activeViews += 1
        startPolling()
    }

    func viewDisappeared() {
        activeViews = max(0, activeViews - 1)
        if activeViews == 0 {
            stopPolling()
        }
    }

    func startPolling() {
        guard pollTask == nil else { return }
        pollTask = Task {
            await refresh()
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(6))
                if Task.isCancelled { break }
                let recentlyActive = Date().timeIntervalSince(lastCommandAt) < 2.0
                if isBusy || isSendingCommand || !pendingCommands.isEmpty || recentlyActive {
                    continue
                }
                await refresh(silent: true)
            }
        }
    }

    func stopPolling() {
        pollTask?.cancel()
        pollTask = nil
    }

    func refresh(silent: Bool = false) async {
        if !silent {
            isBusy = true
            errorMessage = nil
        }
        defer { if !silent { isBusy = false } }
        do {
            let previousTitle = status?.playing?.title
            let st: RemoteStatus = try await client.call(action: "status", timeoutSeconds: 8)
            status = st
            devices = st.devices
            if let stErr = st.error?.message {
                errorMessage = stErr
            } else if !silent {
                errorMessage = nil
            }
            if st.state == "ready" && apps.isEmpty {
                await loadApps(silent: true)
            }
            if st.state == "ready" && (mediaOptions == nil || st.playing?.title != previousTitle) {
                await loadMediaOptions(silent: true)
            }
        } catch {
            if !silent {
                errorMessage = error.localizedDescription
            }
        }
    }

    func scan() async {
        isBusy = true
        errorMessage = nil
        feedbackText = "Szukam Apple TV w sieci..."
        defer { isBusy = false }
        do {
            let res: ScanResponse = try await client.call(action: "scan", params: ["timeout": 4], timeoutSeconds: 8)
            devices = res.devices
            feedbackText = "Znaleziono: \(res.devices.count)"
            await refresh(silent: true)
        } catch {
            errorMessage = error.localizedDescription
            feedbackText = nil
        }
    }

    func selectDevice(_ id: String) async {
        isBusy = true
        errorMessage = nil
        defer { isBusy = false }
        do {
            let res: SelectDeviceResponse = try await client.call(
                action: "select_device",
                params: ["target": id],
                timeoutSeconds: 8
            )
            devices = res.devices
            apps = []
            await refresh(silent: true)
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    func startPairing(protocolName: String) async {
        isBusy = true
        errorMessage = nil
        pairingProtocol = protocolName
        pinInput = ""
        defer { isBusy = false }
        do {
            let _: PairStartResponse = try await client.call(
                action: "pair_start",
                params: ["protocol": protocolName, "timeout": 15],
                timeoutSeconds: 16
            )
            isPairingSheetVisible = true
            feedbackText = "Wpisz 4-cyfrowy PIN z ekranu TV (\(protocolName))."
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    func submitPin() async {
        guard InputValidator.isValidPin(pinInput) else {
            errorMessage = "PIN musi mieć dokładnie 4 cyfry."
            return
        }
        isBusy = true
        errorMessage = nil
        defer { isBusy = false }
        do {
            let res: PairSubmitResponse = try await client.call(
                action: "pair_submit",
                params: ["pin": pinInput.trimmingCharacters(in: .whitespacesAndNewlines), "timeout": 15],
                timeoutSeconds: 16
            )
            isPairingSheetVisible = false
            pinInput = ""
            feedbackText = "Sparowano (\(res.protocolName))."
            await refresh(silent: false)
        } catch {
            isPairingSheetVisible = false
            errorMessage = error.localizedDescription
        }
    }

    func cancelPairing() async {
        isPairingSheetVisible = false
        pinInput = ""
        do {
            let _: PairCancelResponse = try await client.call(action: "pair_cancel", timeoutSeconds: 5)
        } catch {
            // ignore cancel error
        }
        await refresh(silent: true)
    }

    func sendCommand(_ command: String) async {
        enqueueCommand(command)
    }

    func enqueueCommand(_ command: String) {
        guard pendingCommands.count < maxQueuedCommands else {
            return
        }
        pendingCommands.append(QueuedCommand(command: command, enqueuedAt: Date()))
        guard commandPumpTask == nil else { return }
        commandPumpTask = Task {
            await drainCommandQueue()
        }
    }

    private func drainCommandQueue() async {
        defer {
            isSendingCommand = false
            commandPumpTask = nil
        }
        var shouldRefreshAfter = false
        while !pendingCommands.isEmpty {
            let item = pendingCommands.removeFirst()
            if Date().timeIntervalSince(item.enqueuedAt) > commandStaleSeconds {
                continue
            }
            isSendingCommand = true
            lastCommandAt = Date()
            errorMessage = nil
            do {
                let _: CommandResponse = try await client.call(
                    action: "command",
                    params: ["command": item.command, "timeout": 6],
                    timeoutSeconds: 8
                )
                lastCommandAt = Date()
                feedbackText = item.command
                if item.command == "play_pause" || item.command == "turn_on" || item.command == "turn_off" {
                    shouldRefreshAfter = true
                }
            } catch {
                errorMessage = error.localizedDescription
                // Drop remaining queued clicks after a failure so delayed taps never replay later.
                pendingCommands.removeAll()
                break
            }
        }
        isSendingCommand = false
        if shouldRefreshAfter && pendingCommands.isEmpty {
            try? await Task.sleep(for: .milliseconds(350))
            await refresh(silent: true)
        }
    }

    func sendText() async {
        guard let clean = InputValidator.sanitizeRemoteText(textInput) else {
            errorMessage = "Tekst musi mieć 1–512 znaków bez znaków sterujących."
            return
        }
        errorMessage = nil
        do {
            let _: TypeTextResponse = try await client.call(
                action: "type_text",
                params: ["text": clean, "append": false],
                timeoutSeconds: 8
            )
            textInput = ""
            feedbackText = "Wysłano tekst (\(clean.count) zn.)"
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    func loadApps(silent: Bool = false) async {
        if !silent { isBusy = true }
        defer { if !silent { isBusy = false } }
        do {
            let res: AppsResponse = try await client.call(action: "apps", timeoutSeconds: 8)
            apps = res.apps
        } catch {
            if !silent {
                errorMessage = error.localizedDescription
            }
        }
    }

    func launchApp(_ target: String) async {
        errorMessage = nil
        do {
            let res: LaunchResponse = try await client.call(
                action: "launch",
                params: ["target": target],
                timeoutSeconds: 8
            )
            feedbackText = "Uruchomiono \(res.name)"
            try? await Task.sleep(for: .milliseconds(400))
            await refresh(silent: true)
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    func loadMediaOptions(silent: Bool = false) async {
        do {
            let res: MediaOptionsResponse = try await client.call(action: "media_options", timeoutSeconds: 8)
            mediaOptions = res
        } catch {
            if !silent {
                errorMessage = error.localizedDescription
            }
        }
    }

    func toggleSubtitles(identifier: String? = nil, disable: Bool = false, captionMode: Int? = nil) async {
        errorMessage = nil
        var params: [String: Any] = [:]
        if let identifier { params["identifier"] = identifier }
        if disable { params["disable"] = true }
        if let captionMode { params["caption_mode"] = captionMode }
        do {
            let res: LanguageSwitchResponse = try await client.call(
                action: "set_subtitles",
                params: params,
                timeoutSeconds: 8
            )
            feedbackText = res.label
            await loadMediaOptions(silent: true)
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    func cycleAudioLanguage(identifier: String? = nil) async {
        if !pairedProtocols.contains("airplay") && identifier == nil && (mediaOptions?.audio.isEmpty ?? true) {
            await startPairing(protocolName: "airplay")
            return
        }
        errorMessage = nil
        var params: [String: Any] = [:]
        if let identifier { params["identifier"] = identifier }
        do {
            let res: LanguageSwitchResponse = try await client.call(
                action: "set_audio_language",
                params: params,
                timeoutSeconds: 8
            )
            feedbackText = "Język: \(res.label)"
            await loadMediaOptions(silent: true)
        } catch {
            errorMessage = error.localizedDescription
        }
    }
}
