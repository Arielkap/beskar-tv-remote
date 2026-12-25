import Darwin
import Foundation

public enum DaemonClientError: LocalizedError, Sendable {
    case socketPathTooLong
    case daemonUnavailable(String)
    case requestTimeout
    case remoteError(code: String, message: String)
    case invalidResponse(String)

    public var errorDescription: String? {
        switch self {
        case .socketPathTooLong:
            return "Ścieżka gniazda UNIX przekracza limit systemu."
        case .daemonUnavailable(let detail):
            return "Daemon Apple TV nie odpowiada: \(detail)"
        case .requestTimeout:
            return "Przekroczono czas odpowiedzi Apple TV."
        case .remoteError(_, let message):
            return message
        case .invalidResponse(let detail):
            return "Nieprawidłowa odpowiedź daemona: \(detail)"
        }
    }
}

public final class DaemonClient: Sendable {
    public let socketPath: String
    public let cliPath: String

    public init(
        socketPath: String = (FileManager.default.homeDirectoryForCurrentUser.path as NSString)
            .appendingPathComponent(".config/beskar-tv-remote/daemon.sock"),
        cliPath: String = (FileManager.default.homeDirectoryForCurrentUser.path as NSString)
            .appendingPathComponent(".local/bin/beskar-tv")
    ) {
        self.socketPath = socketPath
        self.cliPath = cliPath
    }

    public func call<T: Decodable & Sendable>(
        action: String,
        params: [String: Any] = [:],
        timeoutSeconds: Int = 10
    ) async throws -> T {
        var payload = params
        payload["action"] = action
        let reqData = try JSONSerialization.data(withJSONObject: payload, options: [])
        return try await Task.detached(priority: .userInitiated) {
            try self.sendWithAutoStart(requestData: reqData, timeoutSeconds: timeoutSeconds)
        }.value
    }

    private func sendWithAutoStart<T: Decodable & Sendable>(
        requestData: Data,
        timeoutSeconds: Int
    ) throws -> T {
        do {
            return try sendSync(requestData: requestData, timeoutSeconds: timeoutSeconds)
        } catch DaemonClientError.daemonUnavailable {
            try wakeDaemonViaCLI()
            return try sendSync(requestData: requestData, timeoutSeconds: timeoutSeconds)
        }
    }

    private func wakeDaemonViaCLI() throws {
        let bundledDaemon = Bundle.main.bundleURL
            .appendingPathComponent("Contents/Resources/daemon-bundle/beskar-tv-daemon")
            .path

        if FileManager.default.isExecutableFile(atPath: bundledDaemon) {
            let logDir = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Logs")
            try? FileManager.default.createDirectory(at: logDir, withIntermediateDirectories: true)
            let logURL = logDir.appendingPathComponent("beskar-tv-daemon.log")
            if !FileManager.default.fileExists(atPath: logURL.path) {
                FileManager.default.createFile(atPath: logURL.path, contents: nil)
            }

            let proc = Process()
            proc.executableURL = URL(fileURLWithPath: bundledDaemon)
            proc.currentDirectoryURL = URL(fileURLWithPath: bundledDaemon).deletingLastPathComponent()
            proc.standardInput = FileHandle.nullDevice
            if let logHandle = try? FileHandle(forWritingTo: logURL) {
                logHandle.seekToEndOfFile()
                proc.standardOutput = logHandle
                proc.standardError = logHandle
            } else {
                proc.standardOutput = FileHandle.nullDevice
                proc.standardError = FileHandle.nullDevice
            }
            try proc.run()

            let deadline = Date().addingTimeInterval(8.0)
            while Date() < deadline {
                if FileManager.default.fileExists(atPath: socketPath) {
                    return
                }
                Thread.sleep(forTimeInterval: 0.1)
            }
        }

        let cliCandidates = [
            Bundle.main.bundleURL.appendingPathComponent("Contents/MacOS/beskar-tv").path,
            cliPath,
            "/opt/homebrew/bin/beskar-tv",
            "/usr/local/bin/beskar-tv",
        ]
        guard let foundCLI = cliCandidates.first(where: { FileManager.default.isExecutableFile(atPath: $0) }) else {
            throw DaemonClientError.daemonUnavailable("Nie znaleziono daemona ani CLI beskar-tv")
        }
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: foundCLI)
        proc.arguments = ["daemon", "ping", "--json"]
        proc.standardOutput = FileHandle.nullDevice
        proc.standardError = FileHandle.nullDevice
        try proc.run()
        proc.waitUntilExit()
        if proc.terminationStatus != 0 {
            throw DaemonClientError.daemonUnavailable("Nie udało się uruchomić daemona")
        }
    }

    private func sendSync<T: Decodable & Sendable>(
        requestData: Data,
        timeoutSeconds: Int
    ) throws -> T {
        let fd = Darwin.socket(AF_UNIX, SOCK_STREAM, 0)
        guard fd >= 0 else {
            throw DaemonClientError.daemonUnavailable("socket() errno=\(errno)")
        }
        defer { Darwin.close(fd) }

        var tv = timeval(tv_sec: timeoutSeconds, tv_usec: 0)
        _ = withUnsafePointer(to: &tv) { ptr in
            Darwin.setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, ptr, socklen_t(MemoryLayout<timeval>.size))
        }
        _ = withUnsafePointer(to: &tv) { ptr in
            Darwin.setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, ptr, socklen_t(MemoryLayout<timeval>.size))
        }

        var addr = sockaddr_un()
        addr.sun_family = sa_family_t(AF_UNIX)
        let maxSunPath = MemoryLayout.size(ofValue: addr.sun_path)
        let pathBytes = Array(socketPath.utf8CString)
        guard pathBytes.count <= maxSunPath else {
            throw DaemonClientError.socketPathTooLong
        }

        withUnsafeMutableBytes(of: &addr.sun_path) { rawBuf in
            rawBuf.initializeMemory(as: CChar.self, repeating: 0)
            for (idx, byte) in pathBytes.enumerated() {
                rawBuf[idx] = UInt8(bitPattern: byte)
            }
        }

        let addrLen = socklen_t(MemoryLayout<sockaddr_un>.size)
        let connectRes = withUnsafePointer(to: &addr) { ptr in
            ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) { sockPtr in
                Darwin.connect(fd, sockPtr, addrLen)
            }
        }
        guard connectRes == 0 else {
            throw DaemonClientError.daemonUnavailable("connect() errno=\(errno)")
        }

        var lineData = requestData
        lineData.append(0x0A)
        let sentCount = lineData.withUnsafeBytes { rawBuf -> Int in
            guard let base = rawBuf.baseAddress else { return -1 }
            return Darwin.send(fd, base, rawBuf.count, 0)
        }
        guard sentCount == lineData.count else {
            throw DaemonClientError.invalidResponse("Błąd wysyłania do daemona errno=\(errno)")
        }

        var responseData = Data()
        var buffer = [UInt8](repeating: 0, count: 8192)
        while true {
            let count = Darwin.recv(fd, &buffer, buffer.count, 0)
            if count > 0 {
                responseData.append(buffer, count: count)
                if buffer[0..<count].contains(0x0A) {
                    break
                }
            } else if count == 0 {
                break
            } else {
                let err = errno
                if err == EAGAIN || err == EWOULDBLOCK || err == ETIMEDOUT {
                    throw DaemonClientError.requestTimeout
                }
                throw DaemonClientError.invalidResponse("Błąd odczytu odpowiedzi errno=\(err)")
            }
        }

        let decoder = JSONDecoder()
        let envelope: DaemonEnvelope<T>
        do {
            envelope = try decoder.decode(DaemonEnvelope<T>.self, from: responseData)
        } catch {
            throw DaemonClientError.invalidResponse(error.localizedDescription)
        }

        if envelope.ok, let data = envelope.data {
            return data
        }
        if let err = envelope.error {
            throw DaemonClientError.remoteError(code: err.code, message: err.message)
        }
        throw DaemonClientError.invalidResponse("Brak pola data/error")
    }
}
