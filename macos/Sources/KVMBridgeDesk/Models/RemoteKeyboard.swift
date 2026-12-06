import Foundation

struct RemoteKeyStroke: Equatable {
    let key: String
    let down: Bool
    var payload: [String: Any] { ["kind": "key", "key": key, "down": down] }
}

struct RemoteKeyboard {
    private(set) var held = Set<String>()
    private var synthesized = Set<String>()

    mutating func clear() {
        held.removeAll()
        synthesized.removeAll()
    }

    mutating func down(_ key: String, modifiers: [String]) -> [RemoteKeyStroke] {
        var result = [RemoteKeyStroke]()
        for code in modifiers {
            let prefix = String(code.dropLast(4))
            if !held.contains(where: { $0.hasPrefix(prefix) }) {
                held.insert(code)
                synthesized.insert(code)
                result.append(RemoteKeyStroke(key: code, down: true))
            }
        }
        held.insert(key)
        result.append(RemoteKeyStroke(key: key, down: true))
        return result
    }

    mutating func up(_ key: String) -> [RemoteKeyStroke] {
        held.remove(key)
        var result = [RemoteKeyStroke(key: key, down: false)]
        for code in synthesized.sorted() {
            held.remove(code)
            result.append(RemoteKeyStroke(key: code, down: false))
        }
        synthesized.removeAll()
        return result
    }

    mutating func modifier(_ code: String, active: Bool) -> RemoteKeyStroke {
        let down = active && !held.contains(code)
        if down { held.insert(code) } else { held.remove(code) }
        return RemoteKeyStroke(key: code, down: down)
    }
}
