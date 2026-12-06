import AppKit
import SwiftUI

enum BridgeBrand {
    static let name = "KVM Bridge"
    static let logo: NSImage? = {
        if let url = Bundle.main.url(forResource: "KVMBridgeLogo", withExtension: "png") {
            return NSImage(contentsOf: url)
        }
        return Bundle.module.url(forResource: "KVMBridgeLogo", withExtension: "png").flatMap { NSImage(contentsOf: $0) }
    }()
}
