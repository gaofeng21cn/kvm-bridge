"""Typed error hierarchy for KVM Bridge."""

from __future__ import annotations


class KVMError(RuntimeError):
    """Base error for recoverable and safety-gated KVM operations."""


class CloudAccessError(KVMError):
    """Raised when cloud relay discovery or session handoff fails."""


class VisionPolicyError(KVMError):
    """Raised when an observation or action violates the profile's vision_policy."""
