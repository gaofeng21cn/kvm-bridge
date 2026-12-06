# Architecture

KVM Bridge gives an agent and a human operator a shared connection to an authorized remote desktop. The backend interface isolates frame capture and input from the gateway. GLKVM, PiKVM-compatible endpoints, VNC/RFB and the deterministic mock backend use the same gateway.

The loopback gateway holds one writer lease and publishes the current control owner. The operator can pause or take over through the macOS console or local preview. Agent actions carry a frame identifier, with an optional guard region to recheck before changing the desktop. Keep the profile and gateway descriptor in the owner's private configuration directory.

The MCP server observes locally with OCR by default. The vision policy determines whether it can return image bytes. Local evidence captures stay behind private file permissions. The teaching stream records manual action types, OCR anchor candidates and region hints. Applications consuming the stream apply their own redaction rules before saving Playbooks.

Publish OCI packages through the Framework publisher after the signed Catalog selects the owner release. The owner workflow can dispatch that publisher when `OPL_PACKAGE_DISPATCH_TOKEN` has Actions write access to the Framework repository.
