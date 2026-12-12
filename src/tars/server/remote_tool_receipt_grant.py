"""Delivery of an already executed call is not a new execution authorization."""
from __future__ import annotations

import uuid
from hmac import compare_digest

from tars.execution_policy import _digest, policy_for_state
from tars.server.repository_context import executor_context
from tars.server.session_store import session_owner


def _scope(owner, sid, visible_sid, repo, local_paths, revision, state, call_id):
    return _digest([owner, sid, visible_sid, repo, local_paths, revision,
                    state["_current_turn_id"], state["_current_turn_uid"], call_id])


def receipt_binding(state, context, descriptor, token):
    return {
        "scope": _scope(context["owner_id"], context["session_id"], context["visible_session_id"],
                        context["repository_id"], _digest([context["local_root"], context["local_cwd"]]),
                        context["policy_revision"], state, descriptor["call_id"]),
        "identity": _digest({k: v for k, v in descriptor.items() if k != "expires_at"}),
        "proof_identity": receipt_proof_identity(token),
    }


def _delivery_scope_matches(state, call_id, binding, local_paths, now):
    policy = policy_for_state(state)
    if not (policy.configured and not policy.invalid and binding and binding.get("proof_identity")
            and isinstance(local_paths, str) and len(local_paths) == 64):
        return False
    context = executor_context(state, now=now)
    if context and local_paths != _digest([context["local_root"], context["local_cwd"]]):
        return False
    sid = state.get("session_id") or state.get("id")
    repo = state.get("_turn_repository_id") or state.get("repository_id")
    return binding["scope"] == _scope(session_owner(state), sid, sid, repo, local_paths,
                                      policy.revision, state, call_id)


def grant_receipt_delivery(state, call_id, local_paths, lease, binding, expires_at, now):
    if not _delivery_scope_matches(state, call_id, binding, local_paths, now):
        return None
    prior = lease.get("delivery") or {}
    token = prior.get("token") if prior.get("local_paths") == local_paths else None
    grant = {"local_paths": local_paths, "token": token or uuid.uuid4().hex,
             "expires_at": max(expires_at, prior.get("expires_at", 0)) if token else expires_at}
    lease.update(delivery=grant, receipt_binding=binding)
    return {"token": grant["token"], "expires_at": grant["expires_at"],
            "result_only": True, "receipt_identity": binding["identity"]}


def delivery_paths(state, call_id, lease, token, now):
    grant = (lease or {}).get("delivery")
    if not grant or grant["token"] != token or grant["expires_at"] <= now:
        return None
    paths = grant.get("local_paths")
    return paths if _delivery_scope_matches(state, call_id, lease.get("receipt_binding"), paths, now) else None


def default_delivery_grant(lease, identity, expiry):
    # This grant is shared by receipt readers; only the original receipt has the required proof.
    prior = lease.get("default_delivery") or {}
    expiry = max(expiry, prior.get("expires_at", 0))
    grant = {"token": prior.get("token") or uuid.uuid4().hex, "expires_at": expiry}
    lease.update(default_delivery=grant, default_receipt_identity=identity)
    return {"token": grant["token"], "expires_at": expiry, "result_only": True,
            "default_receipt_identity": identity}


def receipt_proof_identity(token):
    # Only the original executor can derive the proof. Reclaims see its hash.
    return _digest(_digest(["tars-delivery-proof-v1", token]))


def valid_receipt_proof(proof, identity):
    return (isinstance(proof, str) and len(proof) == 64
            and all(c in "0123456789abcdef" for c in proof) and compare_digest(_digest(proof), identity))


def owns_default_delivery(lease, token, now):
    grant = (lease or {}).get("default_delivery") or {}
    return bool(token and grant.get("token") == token and grant.get("expires_at", 0) > now)
