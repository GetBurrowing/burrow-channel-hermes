"""Hermes 1.0's native-admission metadata gate, vendored for the tests.

Source: hermes-agent commit 0d1146454c (v1.0.3), gateway/session_envelope.py:45-53,
the top-level gate of ``_native_metadata``. That function returns ``{}`` for empty
metadata and ``None`` (refused, clause ``metadata``, :137 and :157) for any
non-dict, any platform other than WhatsApp, or any key outside the WhatsApp set.

Only the top-level gate is copied: the WhatsApp value checks below it never apply
to the burrow platform. hermes-agent fdec926e (v0.21.5) has no session_envelope,
so this copy is what the old-Hermes leg exercises. On the 1.0.x leg,
tests/test_native_admission.py checks that this copy and the real function agree.
"""

from __future__ import annotations

# gateway/session_envelope.py ``_WHATSAPP_METADATA`` at 0d1146454c.
WHATSAPP_METADATA = frozenset({"whatsapp_native_type", "whatsapp_native", "whatsapp_from_owner"})


def admits(event) -> bool:
    """True when Hermes 1.0's metadata gate would admit ``event``."""
    metadata = event.metadata
    if not metadata:
        return True
    if (
        not isinstance(metadata, dict)
        or event.source.platform.value != "whatsapp"
        or not set(metadata) <= WHATSAPP_METADATA
    ):
        return False
    return True
