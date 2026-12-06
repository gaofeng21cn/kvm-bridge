import Foundation

struct ConnectionStatus: Decodable {
    var connected: Bool
    var device: String
    var backend: String?
    var visionPolicy: String?
    var controlMode: String
    var actionInProgress: Bool
    var manualSession: String?
}

struct LocalEndpoint: Decodable {
    var origin: String
    var token: String
}

enum ControlMode: String, CaseIterable, Identifiable {
    case watch, manual, agent
    var id: Self { self }
    var title: String {
        switch self {
        case .watch: return "仅观看"
        case .manual: return "人工控制"
        case .agent: return "Agent 控制"
        }
    }
    var icon: String {
        switch self {
        case .watch: return "eye"
        case .manual: return "cursorarrow"
        case .agent: return "sparkles"
        }
    }
}

enum DeskError: LocalizedError {
    case unavailable(String)
    var errorDescription: String? {
        if case let .unavailable(message) = self { return message }
        return nil
    }
}
