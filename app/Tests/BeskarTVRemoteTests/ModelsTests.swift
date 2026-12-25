import Darwin
import Foundation
import Testing
@testable import BeskarTVCore

@Test func testPinValidation() {
    #expect(InputValidator.isValidPin("0429"))
    #expect(InputValidator.isValidPin(" 1234 "))
    #expect(!InputValidator.isValidPin("123"))
    #expect(!InputValidator.isValidPin("12345"))
    #expect(!InputValidator.isValidPin("12ab"))
}

@Test func testRemoteTextSanitization() {
    #expect(InputValidator.sanitizeRemoteText("Severance S02") == "Severance S02")
    #expect(InputValidator.sanitizeRemoteText("Zażółć gęślą jaźń") == "Zażółć gęślą jaźń")
    #expect(InputValidator.sanitizeRemoteText("") == nil)
    #expect(InputValidator.sanitizeRemoteText("bad\nline") == nil)
    #expect(InputValidator.sanitizeRemoteText("ctrl\u{001B}seq") == nil)
    #expect(InputValidator.sanitizeRemoteText(String(repeating: "a", count: 513)) == nil)
}

@Test func testDecodeStatusEnvelope() throws {
    let json = """
    {
      "ok": true,
      "data": {
        "state": "ready",
        "selected_device": {
          "id": "ATV-1",
          "name": "Living Room TV",
          "model": "AppleTV18,1",
          "paired_protocols": ["companion"]
        },
        "devices": [
          {
            "id": "ATV-1",
            "name": "Living Room TV",
            "model": "AppleTV18,1",
            "address": "127.0.0.1",
            "paired_protocols": ["companion"],
            "selected": true
          }
        ],
        "connected": true,
        "power_state": "on",
        "app": { "name": "Swiftfin", "identifier": "org.jellyfin.swiftfin" },
        "playing": {
          "title": "Episode 1",
          "device_state": "playing",
          "position": 42,
          "total_time": 600
        }
      }
    }
    """.data(using: .utf8)!

    let decoded = try JSONDecoder().decode(DaemonEnvelope<RemoteStatus>.self, from: json)
    #expect(decoded.ok)
    #expect(decoded.data?.state == "ready")
    #expect(decoded.data?.app?.name == "Swiftfin")
    #expect(decoded.data?.playing?.position == 42)
}

@Test func testDaemonClientDoesNotRetryOnTimeout() async throws {
    let sockPath = "/tmp/btv_to_\(UUID().uuidString.prefix(8)).sock"
    defer { Darwin.unlink(sockPath) }
    Darwin.unlink(sockPath)
    let listenFd = Darwin.socket(AF_UNIX, SOCK_STREAM, 0)
    #expect(listenFd >= 0)
    defer { Darwin.close(listenFd) }

    var addr = sockaddr_un()
    addr.sun_family = sa_family_t(AF_UNIX)
    let pathBytes = Array(sockPath.utf8CString)
    withUnsafeMutableBytes(of: &addr.sun_path) { rawBuf in
        rawBuf.initializeMemory(as: CChar.self, repeating: 0)
        for (idx, byte) in pathBytes.enumerated() {
            rawBuf[idx] = UInt8(bitPattern: byte)
        }
    }
    let bindRes = withUnsafePointer(to: &addr) { ptr in
        ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) { sockPtr in
            Darwin.bind(listenFd, sockPtr, socklen_t(MemoryLayout<sockaddr_un>.size))
        }
    }
    #expect(bindRes == 0)
    #expect(Darwin.listen(listenFd, 8) == 0)

    let client = DaemonClient(socketPath: sockPath, cliPath: "/nonexistent/beskar-tv")
    var caughtTimeout = false
    let start = Date()
    do {
        let _: CommandResponse = try await client.call(
            action: "command",
            params: ["command": "volume_up"],
            timeoutSeconds: 1
        )
    } catch DaemonClientError.requestTimeout {
        caughtTimeout = true
    } catch {
        // non-timeout errors fail test below
    }
    let elapsed = Date().timeIntervalSince(start)

    // Must throw requestTimeout cleanly once (~1s), NOT retry and fail with daemonUnavailable.
    #expect(caughtTimeout)
    #expect(elapsed < 2.2)
}

@Test func testDecodeMediaOptionsEnvelope() throws {
    let json = """
    {
      "ok": true,
      "data": {
        "caption_mode": 3,
        "airplay_paired": true,
        "mrp_available": true,
        "audio": [
          { "identifier": "aud-pl", "label": "Polski", "language_tag": "pl", "selected": true, "allow_empty": false },
          { "identifier": "aud-en", "label": "English", "language_tag": "en", "selected": false, "allow_empty": false }
        ],
        "subtitles": [
          { "identifier": "sub-pl", "label": "Polski", "language_tag": "pl", "selected": false, "allow_empty": true }
        ]
      }
    }
    """.data(using: .utf8)!

    let decoded = try JSONDecoder().decode(DaemonEnvelope<MediaOptionsResponse>.self, from: json)
    #expect(decoded.ok)
    #expect(decoded.data?.captionMode == 3)
    #expect(decoded.data?.audio.count == 2)
    #expect(decoded.data?.audio.first?.label == "Polski")
    #expect(decoded.data?.subtitles.first?.languageTag == "pl")
}
