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

import io
import json
import os
import threading
import time

from markupsafe import escape
from flask import Blueprint, Response, current_app, g, jsonify, redirect, request

import mcp_server

PREFIX = "/connector"
CV_LINK_SECONDS = 30 * 60
CV_MAX_BYTES = 10 * 1024 * 1024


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

    def send_file(self, path, data, filename, fields=None):
        """POST one file to an ATS upload route. Returns (status, json)."""
        self._login()
        form = dict(fields or {}, cv=(io.BytesIO(data), filename))
        r = self._client.post(path, base_url="https://localhost", data=form, content_type="multipart/form-data")
        return r.status_code, r.get_json(silent=True) or {}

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

    def cv_link(self, candidate_id=0, mandate_id=0):
        """A signed link that takes CV files for this person's account (see connector_cv)."""
        who = g.get("_connector_user")
        u = _user_row(uid=who._uid) if who else _user_row(username=mcp_server.ATS_USERNAME)
        if not u:
            return {"error": "The connector's ATS account was not found."}
        claims = {"u": int(u["id"]), "v": int(u["sv"]), "exp": int(time.time()) + CV_LINK_SECONDS}
        out = {}
        if candidate_id:
            c = self.get(f"/api/candidates/{candidate_id}")     # 404 when it is not theirs
            c = c.get("candidate") if isinstance(c.get("candidate"), dict) else c
            claims.update(c=candidate_id, n=str(c.get("name") or "")[:80])
            out.update(candidate_id=candidate_id, candidate=claims["n"], current_cv=c.get("cv_original_name") or "")
        elif mandate_id:
            self.get(f"/api/mandates/{mandate_id}/candidates")
            claims["m"] = mandate_id
            out["mandate_id"] = mandate_id
        url = _base() + PREFIX + "/cv/" + mcp_server._sign("cv", claims)
        out.update(upload_url=url, expires_in_minutes=CV_LINK_SECONDS // 60,
                   how=f"curl -F 'cv=@/path/file.pdf' '{url}'  or open the link in a browser and choose the file. "
                       "Nothing is saved until the reply says ok:true.")
        return out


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


# ── CV files ────────────────────────────────────────────────────────────────
# A tool call carries only text, so Claude could add a candidate but never the CV
# file. The cv_upload_link tool signs a 30-minute link to this page; the file is
# posted here (curl from Claude's sandbox, or a browser) and goes through the
# normal upload routes, signed in as the person who asked for the link.
_CV_PAGE = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex"><title>Upload CV</title>
<style>body{font-family:system-ui,sans-serif;background:#f8fafc;color:#0f172a;margin:0;padding:24px}
main{max-width:460px;margin:6vh auto;background:#fff;border:1px solid #e2e8f0;border-radius:12px;padding:24px}
h1{font-size:19px;margin:0 0 6px}p{font-size:14px;color:#475569}button{margin-top:16px;padding:10px 18px;border:0;border-radius:8px;
background:#2563eb;color:#fff;font-size:15px}button:disabled{opacity:.5}li{font-size:14px;margin:6px 0;overflow-wrap:anywhere}
input{font-size:15px;max-width:100%}</style></head><body><main><h1>__TITLE__</h1><p>PDF or Word, up to 10 MB.</p>
<form id="f"><input type="file" id="cv" aria-label="CV file" accept=".pdf,.doc,.docx" required __MULTI__><br><button id="b">Upload</button></form>
<ul id="out" aria-live="polite"></ul></main><script>
document.getElementById('f').onsubmit=async function(e){e.preventDefault();
 var b=document.getElementById('b'),out=document.getElementById('out');b.disabled=true;
 for(const file of document.getElementById('cv').files){
  var li=document.createElement('li');li.textContent=file.name+': uploading...';out.appendChild(li);
  try{var d=new FormData();d.append('cv',file);var r=await fetch(location.href,{method:'POST',body:d}),j=await r.json();
   li.textContent=file.name+': '+(j.ok?'saved'+(j.name?' for '+j.name:'')+'. '+(j.message||''):(j.error||'not saved'));}
  catch(x){li.textContent=file.name+': not saved, please try again.';}}
 b.disabled=false;this.reset();};
</script></body></html>"""


@bp.route(PREFIX + "/cv/<token>", methods=["GET", "POST"])
def connector_cv(token):
    t = mcp_server._verify("cv", token)
    u = _user_row(uid=int(t["u"])) if t and t.get("u") else None
    if not u or u["status"] != "approved" or int(u["sv"]) != int(t.get("v") or 0) or not mcp_server.ALLOW_WRITES:
        msg = "This upload link has expired. Ask Claude for a new one."
        if request.method == "GET":
            return Response(msg, status=403, mimetype="text/plain")
        return jsonify({"ok": False, "error": msg}), 403
    cid, name = int(t.get("c") or 0), str(t.get("n") or "")
    if request.method == "GET":
        title = f"Upload the CV of {name or 'this candidate'}" if cid else "Upload CVs to the ATS"
        page = _CV_PAGE.replace("__MULTI__", "" if cid else "multiple").replace("__TITLE__", str(escape(title)))
        return Response(page, mimetype="text/html", headers={"Cache-Control": "no-store", "Referrer-Policy": "same-origin"})

    from modules.shared import _core
    files = request.files.getlist("cv")
    if len(files) != 1 or not files[0].filename:
        return jsonify({"ok": False, "error": "Send one file per request, in the form field 'cv'."}), 400
    filename = os.path.basename(files[0].filename.replace("\\", "/"))
    data = files[0].read(CV_MAX_BYTES + 1)
    if len(data) > CV_MAX_BYTES:
        return jsonify({"ok": False, "error": "The file is larger than 10 MB."}), 400
    if not _core().cv_bytes_ok(data, os.path.splitext(filename)[1]):
        return jsonify({"ok": False, "error": "This is not a real PDF or Word file."}), 400
    ats = UserATS(current_app._get_current_object(), int(u["id"]), int(u["sv"]))
    if cid:
        status, out = ats.send_file(f"/api/candidates/{cid}/cv", data, filename)
        if out.get("ok"):
            out = {"ok": True, "candidate_id": cid, "name": name, "file": filename}
    else:
        status, out = ats.send_file("/api/talent/upload-cv", data, filename, {"mandate_id": str(int(t.get("m") or 0))})
    if not out.get("ok"):
        out = dict(out, ok=False, error=out.get("error") or f"The ATS refused the file ({status}).")
    return jsonify(out), status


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
