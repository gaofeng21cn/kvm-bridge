# Session, Lease & Recovery Reference

## Device Online vs. Session Connected

`kvm_status` inspects local gateway state without connecting to hardware. `connected=false` simply means no active session is open yet. Check `connected`, `keyboard_online`, and `mouse_online`, then run `kvm_observe` to obtain a fresh `frame_id`.

## Common Errors & Safe Recovery Actions

| Error Message | Meaning | Safe Recovery |
| --- | --- | --- |
| `Control session is closed; no offline frames are accepted` | Remote session closed | Call `kvm_disconnect`, then `kvm_connect` |
| `Device returned HTTP 502` or `404` | Device-side session expired | Call `kvm_disconnect` (releases held keys/buttons), verify `release_unconfirmed=[]`, then `kvm_connect` |
| `Target region changed since observation; no input sent` | Screen updated before click/type | Call `kvm_observe` again and verify active window/focus |
| `Human paused or took over control` | Operator paused Agent or entered Manual mode | Stop immediately; wait for operator to resume from preview/console |
| `Another Agent task owns KVM input` | Active 60s single-writer lease owned by another task | Stop immediately; do not attempt to preempt |

Never replay a write action blindly after a network drop—observe the screen first to confirm whether the previous input already landed.

## Lease & Frame TTL Semantics

- **60s Auto-Renewing Lease**: The same task owner automatically renews its 60s lease on `connect`, `action`, and `click_text`. Once a lease expires without renewal, another task may acquire it; human pause/manual/handoff immediately increments `agent_epoch` and invalidates any prior lease.
- **300s Frame TTL (`KVM_BRIDGE_FRAME_TTL_SECONDS`)**: Bounds coordinate staleness across multi-step LLM reasoning, while pre-action `guard_region` re-capture detects actual visual changes right before input.
