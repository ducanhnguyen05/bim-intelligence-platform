"""Temporary conversation state (ADR-005): a signed token the browser tab keeps in memory and sends back.

There are no server-side transcripts. The token carries the last few turns (question, answer text, handles), the
handle map and, since CP3.1, the open operational drafts (drafts.py: incomplete, never confirmable). It is signed
(integrity) and compressed, but NOT encrypted: anyone holding it can read it, so it
must stay in tab memory (never in URLs, logs or persistent browser storage), and it holds only what the user was
already shown.

Binding: user, a hash of the session key, project and role. Expiry: AI_CONVERSATION_MAX_AGE. Both the compressed
token and the decompressed payload are size-bounded before any parsing (no decompression bombs).
A token from another user, session or project, an expired or altered token, or one issued under another role is
refused with `conversation_reset`; so is one whose handles the user can no longer see (see orchestrator).
"""

from __future__ import annotations

import base64
import hashlib
import json
import zlib
from dataclasses import dataclass, field

from django.core import signing

from . import drafts as D
from .handles import Handles

SALT = "assistant.conversation.v1"
MAX_AGE_SECONDS = 2 * 3600
MAX_TOKEN_CHARS = 32_768  # compressed + signed, as sent by the client
MAX_PAYLOAD_BYTES = 131_072  # after decompression
MAX_TURNS = 6
MAX_ANSWER_CHARS = 1500


class ConversationReset(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass
class Conversation:
    turns: list[dict] = field(default_factory=list)  # [{q, a, lang, refs, op, st, w, np}]
    handles: Handles = field(default_factory=Handles)
    drafts: list[D.Draft] = field(default_factory=list)
    last_draft: int = 0  # the highest draft id issued in this conversation (ids are never reused)


def session_hash(session_key: str | None) -> str:
    return hashlib.sha256((session_key or "").encode()).hexdigest()[:24]


def _signer():
    return signing.TimestampSigner(salt=SALT)


def issue(conv: Conversation, *, user_id: int, session_key: str | None, project_id, role: str) -> str:
    conv.drafts = D.keep(conv.drafts)
    keep = {r for t in conv.turns for r in t["refs"]} | {h for d in conv.drafts for h in d.handles()}
    conv.handles.keep_only(keep)
    payload = {
        "v": 1,
        "u": user_id,
        "s": session_hash(session_key),
        "p": str(project_id),
        "r": role,
        "t": conv.turns[-MAX_TURNS:],
        "h": conv.handles.table,
        "c": conv.handles.counters,
        "d": [d.payload() for d in conv.drafts],
        "dn": conv.last_draft,
    }
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()
    if len(raw) > MAX_PAYLOAD_BYTES:  # cannot happen within the turn and handle limits; never issue one anyway
        raise ValueError("conversation too large")
    body = base64.urlsafe_b64encode(zlib.compress(raw, 6)).decode().rstrip("=")
    return _signer().sign(body)


def _inflate(data: bytes) -> bytes:
    d = zlib.decompressobj()
    out = d.decompress(data, MAX_PAYLOAD_BYTES + 1)
    if len(out) > MAX_PAYLOAD_BYTES or d.unconsumed_tail or not d.eof:
        raise ConversationReset("invalid")
    return out


def load(token, *, user_id: int, session_key: str | None, project_id, role: str) -> Conversation:
    """The conversation the token carries; an empty one for no token. Raises ConversationReset."""
    if token in (None, ""):
        return Conversation()
    if not isinstance(token, str) or len(token) > MAX_TOKEN_CHARS:
        raise ConversationReset("invalid")
    try:
        body = _signer().unsign(token, max_age=MAX_AGE_SECONDS)
    except signing.SignatureExpired:
        raise ConversationReset("expired") from None
    except signing.BadSignature:
        raise ConversationReset("invalid") from None
    try:
        data = json.loads(_inflate(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))))
    except (ValueError, zlib.error):
        raise ConversationReset("invalid") from None
    if not isinstance(data, dict) or data.get("v") != 1:
        raise ConversationReset("invalid")
    if data.get("u") != user_id or data.get("s") != session_hash(session_key):
        raise ConversationReset("other_user")
    if data.get("p") != str(project_id):
        raise ConversationReset("other_project")
    if data.get("r") != role:
        raise ConversationReset("role_changed")
    turns = data.get("t") or []
    table = data.get("h") or {}
    if not isinstance(turns, list) or not isinstance(table, dict):
        raise ConversationReset("invalid")
    last = data.get("dn") if isinstance(data.get("dn"), int) else 0
    return Conversation(turns=turns[-MAX_TURNS:], handles=Handles(table, data.get("c") or {}),
                        drafts=D.parse(data.get("d")), last_draft=last)  # fmt: skip
