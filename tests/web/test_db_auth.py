import pytest

from web.auth import (GENERIC_LOGIN_ERROR, AuthError, AuthService, LoginRateLimiter, hash_password,
                      verify_password)

PW = "correct horse battery"


def test_hash_and_verify():
    h = hash_password(PW)
    assert h.startswith("scrypt$16384$8$1$")
    assert verify_password(PW, h)
    assert not verify_password("wrong password!!", h)
    assert not verify_password(PW, "garbage")


def test_audit_log_newest_first(db, clock):
    db.audit("a", actor="x", ip="1.1.1.1", detail="first")
    clock.advance(1)
    db.audit("b")
    rows = db.recent_audit(10)
    assert [r["event"] for r in rows] == ["b", "a"]
    assert rows[1]["actor"] == "x" and rows[1]["detail"] == "first"


def test_create_admin_validation(db):
    auth = AuthService(db)
    with pytest.raises(AuthError, match="12"):
        auth.create_admin("alice", "short")
    with pytest.raises(AuthError, match="Username"):
        auth.create_admin("a b", PW)
    auth.create_admin("Alice", PW)
    with pytest.raises(AuthError, match="exists"):
        auth.create_admin("alice", PW)
    assert auth.list_admins() == ["alice"]


def test_login_success_and_session(db):
    auth = AuthService(db)
    auth.create_admin("alice", PW)
    s = auth.login("ALICE", PW, ip="1.2.3.4", user_agent="ua")
    assert s.username == "alice" and len(s.id) > 30 and len(s.csrf) > 30
    assert auth.get_session(s.id) == s
    assert auth.get_session("nope") is None
    assert auth.get_session(None) is None


def test_login_wrong_password_and_unknown_user(db):
    auth = AuthService(db)
    auth.create_admin("alice", PW)
    with pytest.raises(AuthError) as e:
        auth.login("alice", "wrong password!!")
    assert str(e.value) == GENERIC_LOGIN_ERROR
    with pytest.raises(AuthError) as e:
        auth.login("bob", PW)
    assert str(e.value) == GENERIC_LOGIN_ERROR


def test_lockout_after_five_failures(db, clock):
    auth = AuthService(db)
    auth.create_admin("alice", PW)
    for _ in range(5):
        with pytest.raises(AuthError):
            auth.login("alice", "wrong password!!")
    with pytest.raises(AuthError):
        auth.login("alice", PW)          # locked even with the right password
    clock.advance(15 * 60 + 1)
    assert auth.login("alice", PW).username == "alice"


def test_success_resets_failure_count(db):
    auth = AuthService(db)
    auth.create_admin("alice", PW)
    for _ in range(4):
        with pytest.raises(AuthError):
            auth.login("alice", "wrong password!!")
    auth.login("alice", PW)
    for _ in range(4):
        with pytest.raises(AuthError):
            auth.login("alice", "wrong password!!")
    assert auth.login("alice", PW)  # still not locked


def test_idle_and_absolute_expiry(db, clock):
    auth = AuthService(db)
    auth.create_admin("alice", PW)
    s = auth.login("alice", PW)
    clock.advance(2 * 3600 + 1)
    assert auth.get_session(s.id) is None          # idle
    s = auth.login("alice", PW)
    for _ in range(13):                            # keep active every hour
        clock.advance(3600)
        got = auth.get_session(s.id)
    assert got is None                             # absolute 12 h


def test_logout_and_set_password_kill_sessions(db):
    auth = AuthService(db)
    auth.create_admin("alice", PW)
    s = auth.login("alice", PW)
    auth.logout(s.id)
    assert auth.get_session(s.id) is None
    s = auth.login("alice", PW)
    auth.set_password("alice", "another long password")
    assert auth.get_session(s.id) is None
    assert auth.login("alice", "another long password")


def test_cleanup_removes_expired(db, clock):
    auth = AuthService(db)
    auth.create_admin("alice", PW)
    auth.login("alice", PW)
    clock.advance(3 * 3600)
    assert auth.cleanup() == 1


def test_check_csrf(db):
    auth = AuthService(db)
    auth.create_admin("alice", PW)
    s = auth.login("alice", PW)
    assert AuthService.check_csrf(s, s.csrf)
    assert not AuthService.check_csrf(s, "x")
    assert not AuthService.check_csrf(s, None)


def test_rate_limiter():
    t = [0.0]
    rl = LoginRateLimiter(limit=3, window=60, clock=lambda: t[0])
    assert all(rl.allow("ip") for _ in range(3))
    assert not rl.allow("ip")
    assert rl.allow("other")
    t[0] = 61
    assert rl.allow("ip")


def test_check_csrf_non_ascii_returns_false(db):
    auth = AuthService(db)
    auth.create_admin("alice", PW)
    s = auth.login("alice", PW)
    assert AuthService.check_csrf(s, "é") is False


def test_rate_limiter_prunes_empty_keys():
    t = [0.0]
    rl = LoginRateLimiter(limit=3, window=60, clock=lambda: t[0])
    rl.allow("a")
    t[0] = 61
    rl.allow("b")
    assert "a" not in rl._hits and "b" in rl._hits


def test_concurrent_failures_still_lock(db, clock):
    from concurrent.futures import ThreadPoolExecutor
    auth = AuthService(db)
    auth.create_admin("alice", PW)

    def bad(_):
        try:
            auth.login("alice", "wrong password!!")
        except AuthError:
            pass

    with ThreadPoolExecutor(max_workers=20) as ex:
        list(ex.map(bad, range(20)))
    with pytest.raises(AuthError):
        auth.login("alice", PW)
    clock.advance(15 * 60 + 1)
    assert auth.login("alice", PW).username == "alice"
