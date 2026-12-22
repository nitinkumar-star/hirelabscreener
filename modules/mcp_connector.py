"""
Claude connector served by the ATS itself
=========================================

Until now the Claude connector ran as a second Render service (the separate
hirelab-mcp repo, holding a copy of mcp_server.py) that called this ATS over
HTTPS. That copy went stale whenever mcp_server.py changed here, and every tool
call made an extra network trip.

This module mounts the same connector inside the ATS's Flask app:

    Connector URL for Claude / Duet:   https://<ats-host>/connector/mcp
    Health check (public):             https://<ats-host>/connector/health

Who Claude acts as (Dec 2026): each person signs in on the connector page with
their own ATS username and password. Their token carries their user id, so every
tool call runs as them: a sourcer only reaches their positions and the profiles
Claude adds carry their name. A password change or a closed account ends it at
once. Signing in with MCP_SECRET still gives the service account (admin use).

The tools, their safety switches and the OAuth sign-in all come from
mcp_server.py, so there is one copy of the logic. What changes is how a tool
reaches the ATS: through the Flask test client, in this same process, signed in
as the service account. Every request still goes through the real routes, so
the same login checks, company isolation and owner scoping apply as before.

Environment (set on the ATS service in Render):
    MCP_SECRET     long random string: signs the tokens; also the admin sign-in.
                   Not set = the connector is not mounted at all.
    ATS_USERNAME   the service-account username in this ATS
    ATS_PASSWORD   that account's password
    MCP_ALLOW_WRITES, MCP_ALLOW_MEMORY_WRITES   as in mcp_server.py
    (ATS_BASE_URL is not needed here.)
"""

import json
import os
import threading

from flask import Blueprint, Response, current_app, g, jsonify, redirect, request

import mcp_server

PREFIX = "/connector"


class InProcessATS(object):
    """Same interface as mcp_server.ATS (get / post / put), but calls the ATS's
    own routes in this process instead of over HTTPS."""

    def __init__(self, app, username, password):
        self._app = app
        self._username = username
        self._password = password
        self._client = None
        self._lock = threading.Lock()

    def _login(self):
        c = self._app.test_client()
        r = c.post("/api/auth/login", base_url="https://localhost",
                   json={"username": self._username, "password": self._password})
        if r.status_code != 200:
            self._client = None
            raise RuntimeError(f"ATS login failed ({r.status_code}): check ATS_USERNAME/ATS_PASSWORD")
        self._client = c

    def _send(self, method, path, params, payload):
        kw = {"base_url": "https://localhost", "follow_redirects": True}
        if params:
            kw["query_string"] = params
        if method != "GET":
            kw["json"] = payload or {}
        return self._client.open(path, method=method, **kw)

    def _request(self, method, path, params=None, payload=None):
        with self._lock:
            if self._client is None:
                self._login()
            r = self._send(method, path, params, payload)
            if r.status_code in (401, 403):        # session ended -> sign in again once
                self._login()
                r = self._send(method, path, params, payload)
            body = r.get_data()
            if r.status_code >= 400:
                raise mcp_server.ATSHTTPError(r.status_code, body)
            try:
                return json.loads(body.decode("utf-8"))
            except Exception:
                return {"raw": body.decode("utf-8", "ignore")}

    def get(self, path, params=None):
        return self._request("GET", path, params=params)

    def post(self, path, payload=None):
        return self._request("POST", path, payload=payload)

    def put(self, path, payload=None):
        return self._request("PUT", path, payload=payload)


class UserATS(InProcessATS):
    """The same calls, signed in as one person for the length of one request."""

    def __init__(self, app, uid, sv):
        super().__init__(app, "", "")
        self._uid, self._sv = uid, sv

    def _login(self):
        c = self._app.test_client()
        with c.session_transaction(base_url="https://localhost") as s:
            s["user_id"], s["sv"] = self._uid, self._sv
        self._client = c


class _Router(object):
    """What the tools call. Picks the signed-in person, else the service account."""

    def __init__(self, service):
        self._service = service

    def _ats(self):
        return g.get("_connector_user") or self._service

    def get(self, *a, **k):
        return self._ats().get(*a, **k)

    def post(self, *a, **k):
        return self._ats().post(*a, **k)

    def put(self, *a, **k):
        return self._ats().put(*a, **k)


def _user_row(uid=0, username=""):
    from modules.shared import get_db
    conn = get_db()
    try:
        return conn.execute("SELECT id, COALESCE(status,'approved') AS status, COALESCE(session_version,0) AS sv FROM users "
                            "WHERE " + ("id=?" if uid else "username=?"), (uid or username,)).fetchone()
    finally:
        conn.close()


def _signin(username, password):
    """Check a person's login through the real login route, with the visitor's own
    address, so its lock-out after failed tries counts here too."""
    app = current_app._get_current_object()
    headers = {k: v for k, v in request.headers.items()
               if k.lower() in ("x-forwarded-for", (os.environ.get("CLIENT_IP_HEADER") or "").strip().lower())}
    r = app.test_client().post("/api/auth/login", base_url="https://localhost", headers=headers,
                               environ_overrides={"REMOTE_ADDR": request.remote_addr or ""},
                               json={"username": username, "password": password})
    if r.status_code != 200:
        return None, str((r.get_json(silent=True) or {}).get("error") or "Could not sign in.")
    u = _user_row(username=username)
    return {"u": int(u["id"]), "v": int(u["sv"])}, ""


bp = Blueprint("mcp_connector", __name__)


def _base():
    return mcp_server.public_base(request.headers, request.host)


def _json_body():
    return request.get_json(silent=True)


@bp.route(PREFIX + "/health", methods=["GET"])
def connector_health():
    return jsonify(mcp_server.health_info(bool(mcp_server.ATS_USERNAME and mcp_server.ATS_PASSWORD)))


@bp.route("/.well-known/oauth-protected-resource" + PREFIX + "/mcp", methods=["GET"])
@bp.route(PREFIX + "/.well-known/oauth-protected-resource", methods=["GET"])
def connector_protected_resource():
    return jsonify(mcp_server.protected_resource_meta(_base(), PREFIX))


@bp.route("/.well-known/oauth-authorization-server" + PREFIX, methods=["GET"])
@bp.route(PREFIX + "/.well-known/oauth-authorization-server", methods=["GET"])
@bp.route("/.well-known/oauth-authorization-server", methods=["GET"])
def connector_auth_server():
    return jsonify(mcp_server.auth_server_meta(_base(), PREFIX))


@bp.route(PREFIX + "/register", methods=["POST"])
def connector_register():
    return jsonify(mcp_server.register_client(_json_body() or {})), 201


@bp.route(PREFIX + "/authorize", methods=["GET", "POST"])
def connector_authorize():
    source = request.args if request.method == "GET" else request.form
    status, kind, content = mcp_server.authorize(request.method, source, PREFIX, signin=_signin)
    if kind == "redirect":
        return redirect(content, code=status)
    mime = "text/html; charset=utf-8" if kind == "html" else "text/plain; charset=utf-8"
    return Response(content, status=status, mimetype=None, content_type=mime)


@bp.route(PREFIX + "/token", methods=["POST"])
def connector_token():
    status, out = mcp_server.token_exchange(request.form)
    return jsonify(out), status


@bp.route(PREFIX + "/mcp", methods=["POST"])
def connector_mcp():
    who = mcp_server.bearer_claims(request.headers.get("Authorization", ""))
    if who and who.get("u"):
        u = _user_row(uid=int(who["u"]))
        if u and u["status"] == "approved" and int(u["sv"]) == int(who.get("v") or 0):
            g._connector_user = UserATS(current_app._get_current_object(), int(u["id"]), int(u["sv"]))
        else:
            who = None                         # closed account or new password: sign in again
    if not who:
        resp = jsonify({"error": "unauthorized"})
        resp.status_code = 401
        resp.headers.update(mcp_server.unauthorized_header(_base(), PREFIX))
        return resp
    status, out = mcp_server.handle_mcp_body(_json_body())
    if out is None:
        return Response(status=202)
    return jsonify(out), status


@bp.route(PREFIX + "/mcp", methods=["GET", "DELETE"])
def connector_mcp_no_stream():
    # This server answers every POST directly and keeps no SSE stream or session.
    return Response(status=405, headers={"Allow": "POST"})


def register(app):
    """Mount the connector on the ATS app. Returns True when mounted."""
    if not (os.environ.get("MCP_SECRET") or "").strip():
        print("[connector] MCP_SECRET not set - Claude connector not mounted.")
        return False
    if not (mcp_server.ATS_USERNAME and mcp_server.ATS_PASSWORD):
        print("[connector] ATS_USERNAME / ATS_PASSWORD not set - connector tools will fail until they are.")
    mcp_server.ats = _Router(InProcessATS(app, mcp_server.ATS_USERNAME, mcp_server.ATS_PASSWORD))
    app.register_blueprint(bp)
    print(f"[connector] Claude connector mounted at {PREFIX}/mcp (v{mcp_server.SERVER_INFO['version']})")
    return True
