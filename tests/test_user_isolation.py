"""Offline: the real Supabase client talks to a fake local server that records who is asking."""
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
from dash.exceptions import PreventUpdate

seen = []


class FakeSupabase(BaseHTTPRequestHandler):
    def _handle(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        auth = self.headers.get("Authorization", "")
        seen.append(SimpleNamespace(method=self.command, path=self.path, auth=auth))
        status, out = 200, []
        if "/token" in self.path:
            name = json.loads(body)["email"].split("@")[0]
            out = {"access_token": f"token-{name}", "refresh_token": "r", "token_type": "bearer",
                   "expires_in": 3600, "user": self._user(name)}
        elif self.path.endswith("/user"):
            out = self._user("a")
            if auth != "Bearer token-a":
                status, out = 401, {"message": "expired"}
        data = json.dumps(out).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _user(self, name):
        return {"id": f"id-{name}", "email": f"{name}@test.invalid", "aud": "authenticated",
                "app_metadata": {}, "user_metadata": {}, "created_at": "2026-01-01T00:00:00Z"}

    do_GET = do_POST = do_PATCH = do_DELETE = _handle

    def log_message(self, *args):
        pass


server = ThreadingHTTPServer(("127.0.0.1", 0), FakeSupabase)
threading.Thread(target=server.serve_forever, daemon=True).start()
os.environ["SUPABASE_URL"] = f"http://127.0.0.1:{server.server_port}"
os.environ["SUPABASE_KEY"] = "anon.test.key"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as dashboard  # noqa: E402

ROW = [{"id": 7}]


@pytest.fixture
def users(monkeypatch):
    """A signs in, then B signs in on the same server."""
    monkeypatch.setattr(dashboard, "ctx", SimpleNamespace(triggered_id="login-btn"))
    a, b = (dashboard.login_user(1, None, None, f"{n}@test.invalid", "pw")[1] for n in "ab")
    assert (a["token"], b["token"]) == ("token-a", "token-b")
    seen.clear()
    return a, b


def test_reads_use_the_callers_identity(users):
    a, b = users
    for session in (a, b, a):
        dashboard.populate_filters(None, session, None)
        dashboard.populate_expense_filters(session, None, None)
    assert [r.auth for r in seen] == [f"Bearer token-{n}" for n in "aabbaa"]


def test_deletes_are_limited_to_the_caller(users):
    a, _ = users
    dashboard.delete_sale_record(1, [0], ROW, a)
    dashboard.delete_exp_record(1, [0], ROW, 0, a)
    deletes = [r for r in seen if r.method == "DELETE"]
    assert len(deletes) == 2
    for r in deletes:
        assert r.auth == "Bearer token-a"
        assert "user_id=eq.id-a" in r.path and "id=eq.7" in r.path


def test_edits_are_limited_to_the_caller(users):
    a, _ = users
    dashboard.save_sale_edit(1, "2026-01-01", "Tea", 5, "", 7, a)
    dashboard.save_exp_edit(1, "2026-01-01", "Shop", 5, "", 7, 0, a)
    edits = [r for r in seen if r.method == "PATCH"]
    assert len(edits) == 2
    for r in edits:
        assert r.auth == "Bearer token-a" and "user_id=eq.id-a" in r.path


def test_sign_out_ends_only_the_callers_session(users):
    a, _ = users
    dashboard.sign_out(1, a)
    (r,) = [r for r in seen if "/logout" in r.path]
    assert r.auth == "Bearer token-a" and "scope=local" in r.path


def test_valid_session_is_not_sent_to_login(users):
    with pytest.raises(PreventUpdate):
        dashboard.check_session(1, users[0], "/dashboard")


def test_expired_session_is_sent_to_login(users):
    assert dashboard.check_session(1, {"token": "old", "user_id": "x"}, "/dashboard") == "/login"


def test_signed_out_browser_cannot_change_records():
    seen.clear()
    with pytest.raises(PreventUpdate):
        dashboard.delete_sale_record(1, [0], ROW, None)
    with pytest.raises(PreventUpdate):
        dashboard.delete_exp_record(1, [0], ROW, 0, None)
    assert seen == []
