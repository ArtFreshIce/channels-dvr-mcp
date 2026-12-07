from __future__ import annotations

import pytest

from channels_dvr_mcp.config import Action
from channels_dvr_mcp.errors import ChannelsError, ErrorCode
from channels_dvr_mcp.policy import (
    SCOPE_DESTRUCTIVE,
    SCOPE_READ,
    SCOPE_WRITE,
    Policy,
    Principal,
    effective_scopes,
    stdio_principal,
)

from ..conftest import PROFILE, make_settings


def writes(tmp_path_factory: pytest.TempPathFactory | None = None, **extra: object):
    import tempfile
    from pathlib import Path

    return make_settings(
        enable_writes=True,
        private_api_profile=PROFILE,
        state_dir=Path(tempfile.mkdtemp()),
        **extra,
    )


def principal(*scopes: str) -> Principal:
    return Principal("sub", frozenset(scopes), "http")


def code_of(policy: Policy, p: Principal, action: Action) -> ErrorCode | None:
    try:
        policy.check_execute(p, action)
    except ChannelsError as exc:
        return exc.code
    return None


def test_read_scope_required() -> None:
    policy = Policy(make_settings())
    policy.require_read(principal(SCOPE_READ))
    with pytest.raises(ChannelsError) as exc:
        policy.require_read(principal())
    assert exc.value.code is ErrorCode.FORBIDDEN


def test_default_deployment_answers_write_disabled_first() -> None:
    policy = Policy(make_settings())
    everything = principal(SCOPE_READ, SCOPE_WRITE, SCOPE_DESTRUCTIVE)
    for action in Action:
        assert code_of(policy, everything, action) is ErrorCode.WRITE_DISABLED


def test_gate_order_with_writes_enabled() -> None:
    policy = Policy(writes(allowed_actions=["create_pass"]))
    assert code_of(policy, principal(SCOPE_READ), Action.CREATE_PASS) is ErrorCode.FORBIDDEN
    assert code_of(policy, principal(SCOPE_WRITE), Action.CREATE_PASS) is ErrorCode.FORBIDDEN
    both = principal(SCOPE_READ, SCOPE_WRITE)
    assert code_of(policy, both, Action.CREATE_PASS) is None
    assert code_of(policy, both, Action.UPDATE_PASS) is ErrorCode.FORBIDDEN  # not allowlisted


def test_destructive_needs_flag_allowlist_and_scope() -> None:
    both = principal(SCOPE_READ, SCOPE_WRITE)
    all3 = principal(SCOPE_READ, SCOPE_WRITE, SCOPE_DESTRUCTIVE)
    no_flag = Policy(writes(allowed_actions=["delete_pass"]))
    assert code_of(no_flag, all3, Action.DELETE_PASS) is ErrorCode.DESTRUCTIVE_DISABLED
    flagged = Policy(writes(allowed_actions=["delete_pass"], enable_destructive=True))
    assert code_of(flagged, both, Action.DELETE_PASS) is ErrorCode.FORBIDDEN
    assert code_of(flagged, all3, Action.DELETE_PASS) is None


def test_effective_scopes_intersect_with_admin_policy() -> None:
    all3 = [SCOPE_READ, SCOPE_WRITE, SCOPE_DESTRUCTIVE, "bogus"]
    assert effective_scopes(all3, make_settings()) == {SCOPE_READ}
    assert effective_scopes(all3, writes()) == {SCOPE_READ, SCOPE_WRITE}
    assert effective_scopes(all3, writes(enable_destructive=True)) == {
        SCOPE_READ,
        SCOPE_WRITE,
        SCOPE_DESTRUCTIVE,
    }


def test_write_scopes_are_worthless_without_read() -> None:
    assert effective_scopes([SCOPE_WRITE, SCOPE_DESTRUCTIVE], writes()) == frozenset()


def test_destructive_scope_requires_write_scope() -> None:
    s = writes(enable_destructive=True)
    assert effective_scopes([SCOPE_READ, SCOPE_DESTRUCTIVE], s) == {SCOPE_READ}


def test_stdio_principal_follows_admin_policy() -> None:
    p = stdio_principal("art", make_settings())
    assert p.subject == "local:art"
    assert p.scopes == {SCOPE_READ}
    assert p.transport == "stdio"
    assert stdio_principal("art", writes()).scopes == {SCOPE_READ, SCOPE_WRITE}


def test_pseudonym_hides_subject() -> None:
    p = principal(SCOPE_READ)
    assert p.pseudonym != "sub"
    assert p.key == "sub"
