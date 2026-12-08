import BeskarTVCore
import SwiftUI

struct RemoteView: View {
    @ObservedObject var state: RemoteState
    @FocusState private var focusedField: FocusField?
    @Environment(\.openWindow) private var openWindow
    var isStandaloneWindow: Bool = false

    private enum FocusField {
        case textInput
        case pinInput
    }

    var body: some View {
        VStack(spacing: 12) {
            headerSection
            if let err = state.errorMessage {
                statusBanner(text: err, isError: true)
            } else if let info = state.feedbackText {
                statusBanner(text: info, isError: false)
            }

            if state.isPairingSheetVisible || state.status?.state == "pairing_pin_required" {
                pairingSection
            } else {
                nowPlayingCard
                dpadSection
                mediaAndVolumeRow
                keyboardSection
                appsSection
            }

            footerSection
        }
        .padding(14)
        .frame(width: 344)
        .background(BeskarTheme.bg)
        .foregroundColor(BeskarTheme.silver)
        .onAppear {
            NSApplication.shared.activate(ignoringOtherApps: true)
            state.startPolling()
        }
        .onChange(of: state.isPairingSheetVisible) { _, visible in
            if visible {
                NSApplication.shared.activate(ignoringOtherApps: true)
                focusedField = .pinInput
            }
        }
        .onDisappear {
            if !isStandaloneWindow {
                state.stopPolling()
            }
        }
        .onKeyPress { press in
            guard focusedField == nil else { return .ignored }
            switch press.key {
            case .upArrow:
                Task { await state.sendCommand("up") }
                return .handled
            case .downArrow:
                Task { await state.sendCommand("down") }
                return .handled
            case .leftArrow:
                Task { await state.sendCommand("left") }
                return .handled
            case .rightArrow:
                Task { await state.sendCommand("right") }
                return .handled
            case .return:
                Task { await state.sendCommand("select") }
                return .handled
            case .escape:
                Task { await state.sendCommand("menu") }
                return .handled
            case .space:
                Task { await state.sendCommand("play_pause") }
                return .handled
            default:
                return .ignored
            }
        }
    }

    private var headerSection: some View {
        HStack(spacing: 8) {
            Circle()
                .fill(state.status?.connected == true ? BeskarTheme.okGreen : BeskarTheme.accent)
                .frame(width: 8, height: 8)

            if state.devices.isEmpty {
                Text("Beskar TV Remote")
                    .font(.system(size: 13, weight: .bold))
                Spacer()
            } else {
                Picker("Apple TV", selection: Binding(
                    get: { state.selectedDeviceId },
                    set: { newId in Task { await state.selectDevice(newId) } }
                )) {
                    ForEach(state.devices) { dev in
                        Text(dev.name).tag(dev.id)
                    }
                }
                .labelsHidden()
                .pickerStyle(.menu)
                .frame(maxWidth: .infinity, alignment: .leading)
            }

            Button {
                Task { await state.scan() }
            } label: {
                Image(systemName: "arrow.clockwise")
            }
            .buttonStyle(BeskarButtonStyle(compact: true))
            .help("Skanuj LAN w poszukiwaniu Apple TV")

            if !isStandaloneWindow {
                Button {
                    openWindow(id: "remote-window")
                    NSApplication.shared.activate(ignoringOtherApps: true)
                } label: {
                    Image(systemName: "macwindow.on.rectangle")
                }
                .buttonStyle(BeskarButtonStyle(compact: true))
                .help("Otwórz w osobnym oknie (nie zamyka się podczas parowania)")
            }

            let isOff = state.status?.powerState == "off"
            Button {
                Task { await state.sendCommand(isOff ? "turn_on" : "turn_off") }
            } label: {
                Image(systemName: "power")
            }
            .buttonStyle(BeskarButtonStyle(highlighted: isOff, compact: true))
            .help(isOff ? "Włącz Apple TV" : "Uśpij Apple TV")
        }
    }

    private func statusBanner(text: String, isError: Bool) -> some View {
        HStack(spacing: 6) {
            Image(systemName: isError ? "exclamationmark.triangle.fill" : "bolt.fill")
                .font(.caption2)
            Text(text)
                .font(.caption)
                .lineLimit(2)
            Spacer()
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 6)
        .foregroundColor(isError ? BeskarTheme.warnRed : BeskarTheme.silver)
        .background(
            RoundedRectangle(cornerRadius: 8)
                .fill(isError ? BeskarTheme.warnRed.opacity(0.14) : BeskarTheme.panel)
        )
    }

    private var pairingSection: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Parowanie z Apple TV")
                .font(.system(size: 13, weight: .bold))
            Text("Wybierz protokół, odczytaj 4-cyfrowy kod PIN z ekranu telewizora i zatwierdź.")
                .font(.caption)
                .foregroundColor(BeskarTheme.steel)

            HStack(spacing: 8) {
                Button("Start Companion") {
                    Task { await state.startPairing(protocolName: "companion") }
                }
                .buttonStyle(BeskarButtonStyle(highlighted: !state.pairedProtocols.contains("companion"), compact: true))

                Button("Start AirPlay") {
                    Task { await state.startPairing(protocolName: "airplay") }
                }
                .buttonStyle(BeskarButtonStyle(compact: true))
            }

            if state.isPairingSheetVisible {
                HStack(spacing: 8) {
                    TextField("4-cyfrowy PIN", text: $state.pinInput)
                        .textFieldStyle(.roundedBorder)
                        .focused($focusedField, equals: .pinInput)
                        .onSubmit { Task { await state.submitPin() } }

                    Button("Paruj") {
                        Task { await state.submitPin() }
                    }
                    .buttonStyle(BeskarButtonStyle(highlighted: true, compact: true))

                    Button("Anuluj") {
                        Task { await state.cancelPairing() }
                    }
                    .buttonStyle(BeskarButtonStyle(compact: true))
                }
            }
        }
        .padding(12)
        .background(RoundedRectangle(cornerRadius: 12).fill(BeskarTheme.panel))
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(BeskarTheme.accent.opacity(0.5), lineWidth: 1))
    }

    private var nowPlayingCard: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Text(state.status?.app?.name ?? "Apple TV")
                    .font(.caption.weight(.semibold))
                    .foregroundColor(BeskarTheme.accent)
                Spacer()
                Text((state.status?.playing?.deviceState ?? state.status?.powerState ?? "idle").uppercased())
                    .font(.caption2.monospaced())
                    .foregroundColor(BeskarTheme.steel)
            }

            if let title = state.status?.playing?.title, !title.isEmpty {
                Text(title)
                    .font(.system(size: 13, weight: .semibold))
                    .lineLimit(1)
                if let pos = state.status?.playing?.position,
                   let tot = state.status?.playing?.totalTime,
                   tot > 0 {
                    ProgressView(value: Double(pos), total: Double(tot))
                        .tint(BeskarTheme.accent)
                }
            } else {
                Text("Brak aktywnego odtwarzania")
                    .font(.caption)
                    .foregroundColor(BeskarTheme.steel)
            }
        }
        .padding(10)
        .background(RoundedRectangle(cornerRadius: 10).fill(BeskarTheme.panel))
    }

    private var dpadSection: some View {
        VStack(spacing: 8) {
            Button {
                Task { await state.sendCommand("up") }
            } label: {
                Image(systemName: "chevron.up").frame(width: 52, height: 22)
            }
            .buttonStyle(BeskarButtonStyle())

            HStack(spacing: 10) {
                Button {
                    Task { await state.sendCommand("left") }
                } label: {
                    Image(systemName: "chevron.left").frame(width: 44, height: 34)
                }
                .buttonStyle(BeskarButtonStyle())

                Button {
                    Task { await state.sendCommand("select") }
                } label: {
                    Text("OK").frame(width: 54, height: 34)
                }
                .buttonStyle(BeskarButtonStyle(highlighted: true))

                Button {
                    Task { await state.sendCommand("right") }
                } label: {
                    Image(systemName: "chevron.right").frame(width: 44, height: 34)
                }
                .buttonStyle(BeskarButtonStyle())
            }

            Button {
                Task { await state.sendCommand("down") }
            } label: {
                Image(systemName: "chevron.down").frame(width: 52, height: 22)
            }
            .buttonStyle(BeskarButtonStyle())
        }
        .padding(.vertical, 4)
    }

    private var mediaAndVolumeRow: some View {
        VStack(spacing: 8) {
            HStack(spacing: 8) {
                Button {
                    Task { await state.sendCommand("menu") }
                } label: {
                    Label("Wróć", systemImage: "chevron.backward")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(BeskarButtonStyle(compact: true))

                Button {
                    Task { await state.sendCommand("home") }
                } label: {
                    Label("TV/Home", systemImage: "tv")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(BeskarButtonStyle(compact: true))

                Button {
                    Task { await state.sendCommand("control_center") }
                } label: {
                    Image(systemName: "switch.2")
                }
                .buttonStyle(BeskarButtonStyle(compact: true))
                .help("Centrum sterowania")
            }

            HStack(spacing: 8) {
                Button {
                    Task { await state.sendCommand("skip_backward") }
                } label: {
                    Image(systemName: "gobackward.15")
                }
                .buttonStyle(BeskarButtonStyle(compact: true))

                Button {
                    Task { await state.sendCommand("play_pause") }
                } label: {
                    Image(systemName: "playpause.fill")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(BeskarButtonStyle(compact: true))

                Button {
                    Task { await state.sendCommand("skip_forward") }
                } label: {
                    Image(systemName: "goforward.15")
                }
                .buttonStyle(BeskarButtonStyle(compact: true))

                Button {
                    Task { await state.sendCommand("volume_down") }
                } label: {
                    Image(systemName: "speaker.wave.1.fill")
                }
                .buttonStyle(BeskarButtonStyle(compact: true))

                Button {
                    Task { await state.sendCommand("volume_up") }
                } label: {
                    Image(systemName: "speaker.wave.3.fill")
                }
                .buttonStyle(BeskarButtonStyle(compact: true))
            }
        }
    }

    private var keyboardSection: some View {
        HStack(spacing: 6) {
            TextField("Wpisz tekst na Apple TV...", text: $state.textInput)
                .textFieldStyle(.roundedBorder)
                .focused($focusedField, equals: .textInput)
                .onSubmit { Task { await state.sendText() } }

            Button {
                Task { await state.sendText() }
            } label: {
                Image(systemName: "paperplane.fill")
            }
            .buttonStyle(BeskarButtonStyle(highlighted: true, compact: true))
            .disabled(state.textInput.isEmpty)
        }
    }

    private var appsSection: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Text("Aplikacje")
                    .font(.caption.weight(.semibold))
                    .foregroundColor(BeskarTheme.steel)
                Spacer()
                Button(state.showAllApps ? "Ukryj" : "Wszystkie") {
                    state.showAllApps.toggle()
                    if state.showAllApps && state.apps.isEmpty {
                        Task { await state.loadApps() }
                    }
                }
                .font(.caption)
                .buttonStyle(.plain)
                .foregroundColor(BeskarTheme.accent)
            }

            HStack(spacing: 6) {
                quickAppButton("Swiftfin", alias: "swiftfin", highlighted: true)
                quickAppButton("YouTube", alias: "youtube", highlighted: false)
                quickAppButton("Apple TV", alias: "appletv", highlighted: false)
                quickAppButton("Ustaw.", alias: "settings", highlighted: false)
            }

            if state.showAllApps && !state.apps.isEmpty {
                ScrollView {
                    LazyVGrid(columns: [GridItem(.flexible()), GridItem(.flexible())], spacing: 6) {
                        ForEach(state.apps) { app in
                            Button {
                                Task { await state.launchApp(app.identifier) }
                            } label: {
                                Text(app.name)
                                    .lineLimit(1)
                                    .frame(maxWidth: .infinity)
                            }
                            .buttonStyle(BeskarButtonStyle(compact: true))
                        }
                    }
                }
                .frame(maxHeight: 130)
            }
        }
    }

    private func quickAppButton(_ title: String, alias: String, highlighted: Bool) -> some View {
        Button {
            Task { await state.launchApp(alias) }
        } label: {
            Text(title)
                .lineLimit(1)
                .frame(maxWidth: .infinity)
        }
        .buttonStyle(BeskarButtonStyle(highlighted: highlighted, compact: true))
    }

    private var footerSection: some View {
        HStack {
            if !state.pairedProtocols.contains("airplay") && state.isReady {
                Button("Paruj AirPlay") {
                    Task { await state.startPairing(protocolName: "airplay") }
                }
                .font(.caption2)
                .buttonStyle(.plain)
                .foregroundColor(BeskarTheme.accent)
            } else {
                Text("CLI: beskar-tv")
                    .font(.caption2.monospaced())
                    .foregroundColor(BeskarTheme.steel)
            }
            Spacer()
            Button("Zamknij") {
                NSApplication.shared.terminate(nil)
            }
            .font(.caption2)
            .buttonStyle(.plain)
            .foregroundColor(BeskarTheme.steel)
        }
        .padding(.top, 2)
    }
}
