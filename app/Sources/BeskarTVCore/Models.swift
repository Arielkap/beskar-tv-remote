import Foundation

public struct DaemonErrorInfo: Codable, Sendable, Equatable {
    public let code: String
    public let message: String
}

public struct AppleTVDevice: Codable, Sendable, Identifiable, Equatable {
    public let id: String
    public let name: String
    public let model: String
    public let address: String?
    public let pairedProtocols: [String]
    public let selected: Bool

    enum CodingKeys: String, CodingKey {
        case id, name, model, address, selected
        case pairedProtocols = "paired_protocols"
    }
}

public struct SelectedDeviceSummary: Codable, Sendable, Equatable {
    public let id: String?
    public let name: String?
    public let model: String?
    public let pairedProtocols: [String]?

    enum CodingKeys: String, CodingKey {
        case id, name, model
        case pairedProtocols = "paired_protocols"
    }
}

public struct TVAppInfo: Codable, Sendable, Identifiable, Equatable {
    public var id: String { identifier }
    public let name: String
    public let identifier: String
}

public struct PlayingInfo: Codable, Sendable, Equatable {
    public let title: String?
    public let artist: String?
    public let seriesName: String?
    public let seasonNumber: Int?
    public let episodeNumber: Int?
    public let deviceState: String?
    public let mediaType: String?
    public let position: Int?
    public let totalTime: Int?

    enum CodingKeys: String, CodingKey {
        case title, artist, position
        case seriesName = "series_name"
        case seasonNumber = "season_number"
        case episodeNumber = "episode_number"
        case deviceState = "device_state"
        case mediaType = "media_type"
        case totalTime = "total_time"
    }
}

public struct RemoteStatus: Codable, Sendable, Equatable {
    public let state: String
    public let selectedDevice: SelectedDeviceSummary?
    public let devices: [AppleTVDevice]
    public let connected: Bool
    public let powerState: String
    public let app: TVAppInfo?
    public let playing: PlayingInfo?
    public let error: DaemonErrorInfo?

    enum CodingKeys: String, CodingKey {
        case state, devices, connected, app, playing, error
        case selectedDevice = "selected_device"
        case powerState = "power_state"
    }
}

public struct ScanResponse: Codable, Sendable {
    public let devices: [AppleTVDevice]
}

public struct AppsResponse: Codable, Sendable {
    public let apps: [TVAppInfo]
}

public struct PairStartResponse: Codable, Sendable {
    public let deviceId: String
    public let deviceName: String
    public let protocolName: String
    public let deviceProvidesPin: Bool
    public let state: String

    enum CodingKeys: String, CodingKey {
        case state
        case deviceId = "device_id"
        case deviceName = "device_name"
        case protocolName = "protocol"
        case deviceProvidesPin = "device_provides_pin"
    }
}

public struct PairSubmitResponse: Codable, Sendable {
    public let deviceId: String
    public let protocolName: String
    public let paired: Bool
    public let pairedProtocols: [String]
    public let state: String

    enum CodingKeys: String, CodingKey {
        case paired, state
        case deviceId = "device_id"
        case protocolName = "protocol"
        case pairedProtocols = "paired_protocols"
    }
}

public struct PairCancelResponse: Codable, Sendable {
    public let cancelled: Bool
    public let state: String
}

public struct CommandResponse: Codable, Sendable {
    public let executed: String
}

public struct LaunchResponse: Codable, Sendable {
    public let launched: String
    public let name: String
}

public struct LanguageTrack: Codable, Sendable, Identifiable, Equatable {
    public var id: String { identifier }
    public let identifier: String
    public let label: String
    public let languageTag: String?
    public let selected: Bool
    public let allowEmpty: Bool?

    enum CodingKeys: String, CodingKey {
        case identifier, label, selected
        case languageTag = "language_tag"
        case allowEmpty = "allow_empty"
    }
}

public struct MediaOptionsResponse: Codable, Sendable, Equatable {
    public let captionMode: Int?
    public let airplayPaired: Bool
    public let mrpAvailable: Bool
    public let audio: [LanguageTrack]
    public let subtitles: [LanguageTrack]

    enum CodingKeys: String, CodingKey {
        case audio, subtitles
        case captionMode = "caption_mode"
        case airplayPaired = "airplay_paired"
        case mrpAvailable = "mrp_available"
    }
}

public struct LanguageSwitchResponse: Codable, Sendable {
    public let source: String?
    public let captionMode: Int?
    public let selected: String?
    public let label: String

    enum CodingKeys: String, CodingKey {
        case source, selected, label
        case captionMode = "caption_mode"
    }
}

public struct TypeTextResponse: Codable, Sendable {
    public let sentChars: Int
    public let mode: String

    enum CodingKeys: String, CodingKey {
        case mode
        case sentChars = "sent_chars"
    }
}

public struct SelectDeviceResponse: Codable, Sendable {
    public let selectedDeviceId: String
    public let state: String
    public let devices: [AppleTVDevice]

    enum CodingKeys: String, CodingKey {
        case state, devices
        case selectedDeviceId = "selected_device_id"
    }
}

public struct DaemonEnvelope<T: Decodable & Sendable>: Decodable, Sendable {
    public let ok: Bool
    public let data: T?
    public let error: DaemonErrorInfo?
}

public enum InputValidator {
    public static let maxTextLength = 512

    public static func isValidPin(_ raw: String) -> Bool {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.count == 4 && trimmed.allSatisfy(\.isNumber)
    }

    public static func sanitizeRemoteText(_ raw: String) -> String? {
        guard !raw.isEmpty, raw.count <= maxTextLength else { return nil }
        for scalar in raw.unicodeScalars {
            if scalar.value < 0x20 || scalar.value == 0x7F {
                return nil
            }
        }
        return raw
    }
}
