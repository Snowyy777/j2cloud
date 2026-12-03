#!/usr/bin/env python3
"""J2 Cloud Server - Personal cloud storage for Samsung Galaxy J2 Prime."""

import os
import sys
import json
import hashlib
import hmac
import secrets
import sqlite3
import threading
import mimetypes
import traceback
mimetypes.init()
from datetime import datetime
from urllib.parse import unquote, urlparse, parse_qsl
from http.server import HTTPServer, BaseHTTPRequestHandler
from socketserver import ThreadingMixIn
import socket as _socket_mod

# ─── Configuration ────────────────────────────────────────────────────────────

DATA_DIR = os.environ.get("J2CLOUD_DATA_DIR", os.path.join(os.path.expanduser("~"), ".j2cloud"))
STORAGE_DIR = os.environ.get("J2CLOUD_STORAGE", os.path.join(DATA_DIR, "storage"))
DB_PATH = os.path.join(DATA_DIR, "j2cloud.db")
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
LOG_FILE = os.path.join(DATA_DIR, "server.log")
HOST = os.environ.get("J2CLOUD_HOST", "0.0.0.0")
PORT = int(os.environ.get("J2CLOUD_PORT", "8080"))
MAX_UPLOAD_SIZE = int(os.environ.get("J2CLOUD_MAX_UPLOAD", str(500 * 1024 * 1024)))  # 500MB default


def setup_dirs():
    os.makedirs(STORAGE_DIR, exist_ok=True)
    os.makedirs(os.path.join(DATA_DIR, "uploads_tmp"), exist_ok=True)


setup_dirs()


def _get_local_addrs():
    """Return list of (addr, is_ipv6) tuples for this machine's interfaces."""
    addrs = set()
    try:
        with open("/proc/net/if_inet6") as f:
            for line in f:
                p = line.strip().split()
                if len(p) >= 2:
                    addr = ":".join(p[0][i:i+4] for i in range(0, 16, 4))
                    scope = int(p[5]) if len(p) > 5 else 0
                    # skip link-local (scope >= 1) and unspecified
                    if scope == 0 and addr != "0" * 39:
                        addrs.add(addr)
    except Exception:
        pass
    try:
        import subprocess
        out = subprocess.check_output(["ip", "-6", "addr", "show"], text=True, stderr=subprocess.DEVNULL)
        for line in out.splitlines():
            if "inet6" in line:
                parts = line.strip().split()
                for part in parts:
                    if ":" in part and not part.startswith("inet6"):
                        continue
                    if ":" in part:
                        addr = part.split("%")[0]
                        if addr != "::" and not all(c == "0" for c in addr.replace(":", "")):
                            addrs.add(addr)
    except Exception:
        pass
    # fallback: UDP connect trick
    if not addrs:
        try:
            s = _socket_mod.socket(_socket_mod.AF_INET6, _socket_mod.SOCK_DGRAM)
            s.connect(("2001:db8::1", 1))
            addrs.add(s.getsockname()[0])
            s.close()
        except Exception:
            pass
    return [a for a in addrs if a not in ("::", "0" * 39)]


def log(msg):
    try:
        with open(LOG_FILE, "a") as f:
            f.write(f"{datetime.now().isoformat()} {msg}\n")
    except Exception:
        pass
    print(msg, flush=True)


# ─── Database ─────────────────────────────────────────────────────────────────

_db_lock = threading.Lock()


def get_db():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db():
    conn = get_db()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            token TEXT UNIQUE NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            expires_at TIMESTAMP NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS files (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            original_name TEXT NOT NULL,
            path TEXT NOT NULL,
            mime_type TEXT,
            size INTEGER DEFAULT 0,
            parent_id INTEGER,
            is_folder INTEGER DEFAULT 0,
            uploaded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            modified_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            deleted INTEGER DEFAULT 0,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (parent_id) REFERENCES files(id) ON DELETE CASCADE
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_files_user ON files(user_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_files_parent ON files(parent_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_files_deleted ON files(user_id, deleted)")
    conn.commit()
    conn.close()


init_db()


# ─── Auth helpers ─────────────────────────────────────────────────────────────

def hash_password(password, salt=None):
    if salt is None:
        salt = secrets.token_hex(32)
    pw_hash = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 310000)
    return f"{salt}${pw_hash.hex()}"


def verify_password(password, stored):
    if "$" not in stored:
        return False
    salt, expected = stored.split("$", 1)
    pw_hash = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 310000)
    return hmac.compare_digest(pw_hash.hex(), expected)


def create_session(conn, user_id):
    token = secrets.token_urlsafe(32)
    expires = (datetime.now() .timestamp() + 86400)  # 24h
    conn.execute(
        "INSERT INTO sessions (user_id, token, expires_at) VALUES (?, ?, ?)",
        (user_id, token, expires)
    )
    conn.commit()
    return token


def validate_session(conn, token):
    if not token:
        return None
    row = conn.execute(
        "SELECT user_id, expires_at FROM sessions WHERE token = ?", (token,)
    ).fetchone()
    if not row or row["expires_at"] < datetime.now().timestamp():
        return None
    return row["user_id"]


# ─── Storage helpers ──────────────────────────────────────────────────────────

def resolve_path(user_id, path_str):
    """Resolve a logical path to a real filesystem path under STORAGE_DIR.
    Prevents path traversal attacks."""
    if not path_str:
        return STORAGE_DIR
    parts = []
    for part in path_str.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            continue  # Block parent navigation outside storage root
        if any(c in part for c in ("/", "\\", "\0")):
            return None
        parts.append(part)
    target = os.path.realpath(os.path.join(STORAGE_DIR, *parts))
    if not target.startswith(os.path.realpath(STORAGE_DIR) + os.sep) and target != os.path.realpath(STORAGE_DIR):
        return None
    return target


def get_storage_info():
    total, used, free = 0, 0, 0
    try:
        st = os.statvfs(STORAGE_DIR)
        total = st.f_blocks * st.f_frsize
        used = (st.f_blocks - st.f_bfree) * st.f_frsize
        free = st.f_bfree * st.f_frsize
    except Exception:
        pass
    return {"total": total, "used": used, "free": free}


def get_file_type(name, mime_type):
    ext = os.path.splitext(name)[1].lower()
    if not mime_type:
        mime_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
    if mime_type.startswith("image/"):
        return "image"
    if mime_type.startswith("video/"):
        return "video"
    if mime_type in ("application/pdf",) or ext in (".pdf",):
        return "document"
    if ext in (".apk",):
        return "apk"
    if ext in (".zip", ".rar", ".7z", ".tar", ".gz"):
        return "archive"
    return "file"


def format_size(size_bytes):
    if size_bytes < 1024:
        return f"{size_bytes} B"
    elif size_bytes < 1024 ** 2:
        return f"{size_bytes / 1024:.1f} KB"
    elif size_bytes < 1024 ** 3:
        return f"{size_bytes / 1024**2:.1f} MB"
    else:
        return f"{size_bytes / 1024**3:.2f} GB"


# ─── Request Handler ─────────────────────────────────────────────────────────

class J2CloudHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        log(f"{self.address_string()} {format % args}")

    # ── Response helpers ──

    def send_json(self, data, status=200, extra_headers=None):
        body = json.dumps(data, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def send_error_json(self, message, status=400):
        self.send_json({"error": message}, status)

    def require_auth(self):
        conn = get_db()
        token = self.get_token()
        user_id = validate_session(conn, token)
        conn.close()
        if user_id is None:
            self.send_error_json("Unauthorized", 401)
            return None
        return user_id

    def get_token(self):
        cookie_val = self.get_cookie_value("j2cloud_session")
        if cookie_val:
            return cookie_val
        auth_header = self.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            return auth_header[7:]
        qs = urlparse(self.path).query
        from urllib.parse import parse_qs
        params = parse_qs(qs)
        if "token" in params:
            return unquote(params["token"][0])
        return None

    def get_cookie_value(self, name):
        for cookie in self.cookies:
            if cookie.name == name:
                return cookie.value
        return None

    def parse_cookies(self):
        cookie_str = self.headers.get("Cookie", "")
        self.cookies = []
        if cookie_str:
            for part in cookie_str.split(";"):
                part = part.strip()
                if "=" in part:
                    k, v = part.split("=", 1)
                    self.cookies.append(type("C", (), {"name": k.strip(), "value": v.strip()})())

    def read_body(self):
        length = int(self.headers.get("Content-Length", "0"))
        if length > MAX_UPLOAD_SIZE:
            return None
        return self.rfile.read(length) if length > 0 else b""

    def is_multipart(self):
        ct = self.headers.get("Content-Type", "")
        return ct.startswith("multipart/form-data")

    def send_file_stream(self, filepath, filename, mime_type="application/octet-stream"):
        try:
            filesize = os.path.getsize(filepath)
            self.send_response(200)
            self.send_header("Content-Type", mime_type)
            self.send_header("Content-Length", str(filesize))
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            with open(filepath, "rb") as f:
                while True:
                    chunk = f.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except ConnectionResetError:
            log("Client disconnected during file download")
        except Exception as e:
            log(f"File stream error: {e}")

    def send_html_page(self):
        page_path = os.path.join(os.path.dirname(__file__), "static", "index.html")
        with open(page_path, "rb") as f:
            content = f.read()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(content)

    def serve_static(self):
        path = self.path.replace("/api/static/", "static/")
        full = os.path.join(os.path.dirname(__file__), path)
        try:
            with open(full, "rb") as f:
                data = f.read()
            ct, _ = mimetypes.guess_type(full)
            self.send_response(200)
            self.send_header("Content-Type", f"{ct}; charset=utf-8" if ct else "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "public, max-age=86400")
            self.end_headers()
            self.wfile.write(data)
        except FileNotFoundError:
            self.send_error_json("Not found", 404)

    # ── Routing ──

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        self.parse_cookies()
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = parsed.query

        # Static assets
        if path.startswith("/api/static/"):
            self.serve_static()
            return

        # App icon
        if path == "/icon.png":
            icon_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "icon.png")
            try:
                with open(icon_path, "rb") as f:
                    data = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "public, max-age=86400")
                self.end_headers()
                self.wfile.write(data)
            except FileNotFoundError:
                self.send_error_json("Not found", 404)
            return

        # API routes
        if path == "/api/auth/login" or path == "/api/auth/register":
            self.send_error_json("Use POST", 405)
        elif path == "/api/user/me":
            uid = self.require_auth()
            if uid:
                conn = get_db()
                row = conn.execute("SELECT id, username, created_at FROM users WHERE id=?", (uid,)).fetchone()
                conn.close()
                self.send_json({"id": row["id"], "username": row["username"], "created_at": row["created_at"]} if row else {})
        elif path == "/api/storage/info":
            uid = self.require_auth()
            if uid:
                self.send_json(get_storage_info())
        elif path == "/api/files":
            uid = self.require_auth()
            if uid:
                self.handle_list_files(uid, path, query)
        elif path.startswith("/api/files/"):
            uid = self.require_auth()
            if uid:
                self.handle_get_file(uid, path)
        elif path.startswith("/api/download/"):
            uid = self.require_auth()
            if uid:
                self.handle_download(uid, path)
        elif path.startswith("/api/media/"):
            uid = self.require_auth()
            if uid:
                self.handle_media(uid, path)
        elif path.startswith("/api/transfer/"):
            self._handle_transfer(path)
        else:
            self.send_html_page()

    def do_POST(self):
        self.parse_cookies()
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"

        if path == "/api/auth/login":
            self.handle_login()
        elif path == "/api/auth/register":
            self.handle_register()
        elif path == "/api/auth/logout":
            self.handle_logout()
        elif path == "/api/sessions/kill-all":
            uid = self.require_auth()
            if uid:
                self.handle_kill_all_sessions(uid)
        elif path == "/api/sessions/count":
            uid = self.require_auth()
            if uid:
                self.handle_session_count(uid)
        elif path == "/api/auth/change-password":
            uid = self.require_auth()
            if uid:
                self.handle_change_password(uid)
        elif path.startswith("/api/files/upload"):
            uid = self.require_auth()
            if uid:
                self.handle_upload(uid)
        elif path == "/api/files/move" or path == "/api/files/copy":
            uid = self.require_auth()
            if uid:
                self.handle_move_copy(uid, path)
        elif path == "/api/folder/create":
            uid = self.require_auth()
            if uid:
                self.handle_create_folder(uid)
        else:
            self.send_error_json("Not found", 404)

    def do_PUT(self):
        self.parse_cookies()
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"

        if path.startswith("/api/files/rename/"):
            uid = self.require_auth()
            if uid:
                self.handle_rename(uid, path)
        else:
            self.send_error_json("Not found", 404)

    def do_DELETE(self):
        self.parse_cookies()
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"

        if path.startswith("/api/files/delete/"):
            uid = self.require_auth()
            if uid:
                self.handle_delete(uid, path)
        else:
            self.send_error_json("Not found", 404)

    # ── Auth handlers ──

    def handle_register(self):
        data = json.loads(self.read_body()) if not self.is_multipart() else {}
        username = (data.get("username") or "").strip()
        password = (data.get("password") or "").strip()

        if len(username) < 3 or len(password) < 6:
            self.send_error_json("Username >= 3 chars, password >= 6 chars")
            return

        conn = get_db()
        existing = conn.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()
        if existing:
            conn.close()
            self.send_error_json("Username already taken")
            return

        pw_hash = hash_password(password)
        conn.execute("INSERT INTO users (username, password_hash) VALUES (?, ?)", (username, pw_hash))
        conn.commit()
        user_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        token = create_session(conn, user_id)
        conn.close()

        resp = {"token": token, "user": {"id": user_id, "username": username}}
        self.send_json(resp, extra_headers={"Set-Cookie": self.set_session_cookie(token)})

    def handle_login(self):
        data = json.loads(self.read_body()) if not self.is_multipart() else {}
        username = (data.get("username") or "").strip()
        password = (data.get("password") or "").strip()

        conn = get_db()
        row = conn.execute("SELECT id, password_hash FROM users WHERE username=?", (username,)).fetchone()
        if not row or not verify_password(password, row["password_hash"]):
            conn.close()
            self.send_error_json("Invalid credentials", 401)
            return

        token = create_session(conn, row["id"])
        conn.close()

        resp = {"token": token, "user": {"id": row["id"], "username": username}}
        self.send_json(resp, extra_headers={"Set-Cookie": self.set_session_cookie(token)})

    def handle_logout(self):
        uid = self.require_auth()
        if uid:
            conn = get_db()
            token = self.get_token()
            conn.execute("DELETE FROM sessions WHERE token=?", (token,))
            conn.commit()
            conn.close()
        self.send_json({"ok": True}, extra_headers={"Set-Cookie": self.clear_session_cookie()})

    def handle_kill_all_sessions(self, uid):
        conn = get_db()
        conn.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
        conn.commit()
        conn.close()
        self.send_json({"ok": True, "message": "All sessions terminated"})

    def handle_change_password(self, user_id):
        data = json.loads(self.read_body()) if not self.is_multipart() else {}
        current = (data.get("current_password") or "").strip()
        new_pass = (data.get("new_password") or "").strip()
        if not current or len(new_pass) < 6:
            self.send_error_json("Current password required; new password >= 6 chars")
            return
        conn = get_db()
        row = conn.execute("SELECT password_hash FROM users WHERE id=?", (user_id,)).fetchone()
        if not row or not verify_password(current, row["password_hash"]):
            conn.close()
            self.send_error_json("Senha atual incorreta")
            return
        new_hash = hash_password(new_pass)
        conn.execute("UPDATE users SET password_hash=? WHERE id=?", (new_hash, user_id))
        conn.commit()
        conn.close()
        self.send_json({"ok": True})

    def handle_session_count(self, user_id):
        conn = get_db()
        now = datetime.now().timestamp()
        cnt = conn.execute(
            "SELECT COUNT(*) as cnt FROM sessions WHERE user_id=? AND expires_at>?",(user_id,now)
        ).fetchone()["cnt"]
        conn.close()
        self.send_json({"count": cnt})

    def set_session_cookie(self, token):
        return f"j2cloud_session={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age=86400"

    def clear_session_cookie(self):
        return "j2cloud_session=deleted; Path=/; HttpOnly; Max-Age=0"

    # ── File listing ──

    def handle_list_files(self, user_id, path, query):
        conn = get_db()
        parent_path = urlparse(path).path.replace("/api/files", "")
        parent_path = parent_path.lstrip("/") if parent_path else ""

        real_base = resolve_path(user_id, parent_path)
        if real_base is None:
            conn.close()
            self.send_error_json("Invalid path", 400)
            return

        # Verify directory exists on disk
        if not os.path.isdir(real_base):
            os.makedirs(real_base, exist_ok=True)

        # Search parameter
        search = None
        q_params = dict(parse_qsl(query))
        if q_params.get("search"):
            search = q_params["search"].strip()

        # Pagination
        page = int(q_params.get("page", 1))
        per_page = min(int(q_params.get("per_page", 50)), 200)
        offset = (page - 1) * per_page

        # Build query
        where = "user_id = ? AND deleted = 0"
        params = [user_id]

        if search:
            where += " AND name LIKE ?"
            params.append(f"%{search}%")

        if parent_path:
            where += " AND parent_id IN (SELECT id FROM files WHERE user_id=? AND path=? AND deleted=0)"
            params.extend([user_id, parent_path])
        else:
            where += " AND (parent_id IS NULL OR parent_id NOT IN (SELECT id FROM files WHERE deleted=1))"

        count_sql = f"SELECT COUNT(*) as cnt FROM files WHERE {where}"
        count_row = conn.execute(count_sql, params).fetchone()
        total = count_row["cnt"] if count_row else 0

        order = q_params.get("sort", "modified_at")
        direction = "DESC" if q_params.get("dir", "desc") == "desc" else "ASC"
        safe_order = "uploaded_at" if order not in ("name", "size", "type", "uploaded_at", "modified_at") else order

        list_sql = f"""
            SELECT id, name, original_name, path, mime_type, size, is_folder,
                   uploaded_at, modified_at
            FROM files WHERE {where}
            ORDER BY is_folder DESC, {safe_order} {direction}, name ASC
            LIMIT ? OFFSET ?
        """
        params.extend([per_page, offset])

        rows = conn.execute(list_sql, params).fetchall()
        files = []
        for r in rows:
            files.append({
                "id": r["id"],
                "name": r["name"],
                "original_name": r["original_name"],
                "path": r["path"],
                "mime_type": r["mime_type"],
                "size": r["size"],
                "is_folder": bool(r["is_folder"]),
                "type": get_file_type(r["name"], r["mime_type"]),
                "uploaded_at": r["uploaded_at"],
                "modified_at": r["modified_at"],
            })

        # Recent files
        recent_sql = """
            SELECT id, name, original_name, path, mime_type, size, is_folder, uploaded_at
            FROM files WHERE user_id=? AND deleted=0 AND is_folder=0
            ORDER BY uploaded_at DESC LIMIT 10
        """
        recent_rows = conn.execute(recent_sql, [user_id]).fetchall()
        recent = []
        for r in recent_rows:
            recent.append({
                "id": r["id"],
                "name": r["name"],
                "path": r["path"],
                "mime_type": r["mime_type"],
                "size": r["size"],
                "type": get_file_type(r["name"], r["mime_type"]),
                "uploaded_at": r["uploaded_at"],
            })

        conn.close()
        self.send_json({
            "files": files,
            "total": total,
            "page": page,
            "per_page": per_page,
            "pages": max(1, (total + per_page - 1) // per_page),
            "recent": recent,
            "storage": get_storage_info(),
        })

    # ── Single file info ──

    def handle_get_file(self, user_id, path):
        file_id = path.split("/api/files/")[1].rstrip("/")
        if not file_id.isdigit():
            self.send_error_json("Invalid file ID")
            return

        conn = get_db()
        row = conn.execute(
            "SELECT id, name, original_name, path, mime_type, size, is_folder, uploaded_at, modified_at, deleted FROM files WHERE id=? AND user_id=?",
            (int(file_id), user_id)
        ).fetchone()
        conn.close()

        if not row:
            self.send_error_json("File not found", 404)
            return

        real_path = resolve_path(user_id, row["path"])
        exists = os.path.isfile(real_path) if row["path"] else False

        self.send_json({
            "id": row["id"],
            "name": row["name"],
            "original_name": row["original_name"],
            "path": row["path"],
            "mime_type": row["mime_type"],
            "size": row["size"],
            "is_folder": bool(row["is_folder"]),
            "type": get_file_type(row["name"], row["mime_type"]),
            "disk_exists": exists,
            "uploaded_at": row["uploaded_at"],
            "modified_at": row["modified_at"],
        })

    # ── Download ──

    def handle_download(self, user_id, path):
        file_id = path.split("/api/download/")[1].rstrip("/")
        if not file_id.isdigit():
            self.send_error_json("Invalid file ID")
            return

        conn = get_db()
        row = conn.execute(
            "SELECT id, name, original_name, path, mime_type FROM files WHERE id=? AND user_id=? AND deleted=0",
            (int(file_id), user_id)
        ).fetchone()
        conn.close()

        if not row:
            self.send_error_json("File not found", 404)
            return

        real_path = resolve_path(user_id, row["path"])
        if not real_path or not os.path.isfile(real_path):
            self.send_error_json("File not found on disk", 404)
            return

        self.send_file_stream(real_path, row["original_name"] or row["name"], row["mime_type"] or "application/octet-stream")

    # ── Media preview ──

    def handle_media(self, user_id, path):
        file_id = path.split("/api/media/")[1].rstrip("/")
        if not file_id.isdigit():
            self.send_error_json("Invalid file ID")
            return

        conn = get_db()
        row = conn.execute(
            "SELECT id, name, original_name, path, mime_type FROM files WHERE id=? AND user_id=? AND deleted=0",
            (int(file_id), user_id)
        ).fetchone()
        conn.close()

        if not row:
            self.send_error_json("File not found", 404)
            return

        real_path = resolve_path(user_id, row["path"])
        if not real_path or not os.path.isfile(real_path):
            self.send_error_json("File not found on disk", 404)
            return

        mime = row["mime_type"] or "application/octet-stream"
        self.send_file_stream(real_path, row["original_name"] or row["name"], mime)

    # ── Upload ──

    def handle_upload(self, user_id):
        body = self.read_body()
        if body is None:
            self.send_error_json("Request too large", 413)
            return

        ct = self.headers.get("Content-Type", "")
        if not ct.startswith("multipart/form-data"):
            self.send_error_json("Expected multipart/form-data")
            return

        from email.message import Message
        msg = Message()
        msg['Content-Type'] = ct
        msg.set_payload(body)
        parts = msg.get_payload(decode=False)

        # Parse multipart manually
        boundary = ct.split("boundary=")[-1].strip().strip('"')
        if not boundary:
            self.send_error_json("Missing boundary")
            return

        result = self._parse_multipart(body, boundary, user_id)
        if isinstance(result, int):
            self.send_error_json("Upload failed", result)
        else:
            self.send_json(result)

    def _parse_multipart(self, body, boundary, user_id):
        """Parse multipart body and save files to disk."""
        delim = ("\r\n--" + boundary).encode()
        # Split by delimiter
        chunks = body.split(delim)

        uploaded = []
        errors = []

        for chunk in chunks:
            if not chunk.strip() or chunk.endswith(b"--\r\n"):
                continue  # Skip trailing boundary

            # Find Content-Disposition header
            crlf_idx = chunk.find(b"\r\n\r\n")
            if crlf_idx < 0:
                continue

            headers_raw = chunk[:crlf_idx].decode("utf-8", errors="replace")
            file_data = chunk[crlf_idx + 4:]

            # Parse headers
            headers = {}
            for line in headers_raw.split("\r\n"):
                if ":" in line:
                    key, val = line.split(":", 1)
                    headers[key.strip().lower()] = val.strip()

            cd = headers.get("content-disposition", "")
            if "filename=" not in cd and "name=\"file\"" not in cd:
                continue

            # Extract filename
            fname = ""
            for param in cd.split(";"):
                param = param.strip()
                if param.lower().startswith("filename="):
                    fname = param[9:].strip().strip('"')
                    break

            # Extract path from form data
            file_path = ""
            for param in cd.split(";"):
                param = param.strip()
                if param.lower().startswith("name="):
                    n = param[5:].strip().strip('"')
                    if n == "path":
                        file_path = file_data.decode("utf-8", errors="replace").strip()
                    break

            if not fname or not file_data:
                continue

            # Sanitize filename
            clean_name = os.path.basename(fname).replace("\x00", "")
            if not clean_name:
                continue

            # Resolve target directory
            target_dir = resolve_path(user_id, file_path) if file_path else STORAGE_DIR
            if target_dir is None or not os.path.isdir(target_dir):
                os.makedirs(target_dir, exist_ok=True) if target_dir else None
                if target_dir is None:
                    errors.append(f"Invalid path: {file_path}")
                    continue

            # Handle duplicate names
            save_path = os.path.join(target_dir, clean_name)
            base, ext = os.path.splitext(clean_name)
            counter = 1
            while os.path.exists(save_path):
                save_path = os.path.join(target_dir, f"{base}_{counter}{ext}")
                counter += 1

            # Stream write to disk
            with open(save_path, "wb") as f:
                remaining = file_data
                while remaining:
                    chunk_to_write = remaining[:65536]
                    f.write(chunk_to_write)
                    remaining = remaining[len(chunk_to_write):]

            mime_type = mimetypes.guess_type(clean_name)[0] or "application/octet-stream"
            file_size = os.path.getsize(save_path)
            # Save directory for relative path calculation
            save_dir = os.path.dirname(save_path)
            rel_path = os.path.relpath(save_dir, STORAGE_DIR)
            db_path = rel_path if rel_path != "." else ""

            conn = get_db()
            conn.execute(
                """INSERT INTO files (user_id, name, original_name, path, mime_type, size, uploaded_at, modified_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (user_id, clean_name, clean_name, db_path, mime_type, file_size,
                 datetime.now().isoformat(), datetime.now().isoformat())
            )
            conn.commit()
            conn.close()

            uploaded.append({
                "name": clean_name,
                "size": file_size,
                "path": db_path,
                "mime_type": mime_type,
            })

        status = 200 if errors else 201
        return {"uploaded": uploaded, "errors": errors, "count": len(uploaded)} if status == 201 else (status, {"uploaded": uploaded, "errors": errors})

    # ── Rename ──

    def handle_rename(self, user_id, path):
        file_id = path.split("/api/files/rename/")[1].rstrip("/")
        if not file_id.isdigit():
            self.send_error_json("Invalid file ID")
            return

        data = json.loads(self.read_body()) if not self.is_multipart() else {}
        new_name = (data.get("name") or "").strip()
        if not new_name:
            self.send_error_json("Name required")
            return

        safe_name = os.path.basename(new_name).replace("\x00", "")
        if not safe_name:
            self.send_error_json("Invalid name")
            return

        conn = get_db()
        old = conn.execute(
            "SELECT id, name, path, is_folder FROM files WHERE id=? AND user_id=? AND deleted=0",
            (int(file_id), user_id)
        ).fetchone()
        if not old:
            conn.close()
            self.send_error_json("File not found", 404)
            return

        if old["is_folder"]:
            # Update folder children paths recursively
            old_abs = resolve_path(user_id, old["path"])
            new_parent = os.path.dirname(old_abs)
            new_abs = os.path.join(new_parent, safe_name)
            if os.path.isdir(old_abs):
                os.rename(old_abs, new_abs)
            new_rel = os.path.relpath(new_abs, STORAGE_DIR)
            conn.execute(
                "UPDATE files SET name=?, path=?, modified_at=? WHERE id=? AND user_id=? AND deleted=0",
                (safe_name, new_rel, datetime.now().isoformat(), int(file_id), user_id)
            )
            conn.execute(
                "UPDATE files SET path = REPLACE(path, ?, ?) WHERE user_id=? AND path LIKE ? AND deleted=0",
                (old["path"] + "/", new_rel + "/", user_id, old["path"] + "%")
            )
        else:
            real_path = resolve_path(user_id, old["path"])
            new_path = os.path.join(os.path.dirname(real_path), safe_name)
            if os.path.isfile(real_path):
                os.rename(real_path, new_path)
            new_rel = os.path.relpath(os.path.dirname(new_path), STORAGE_DIR)
            sub = os.path.relpath(new_path, os.path.join(STORAGE_DIR, new_rel)) if new_rel else os.path.basename(new_path)
            conn.execute(
                "UPDATE files SET name=?, modified_at=? WHERE id=? AND user_id=? AND deleted=0",
                (safe_name, datetime.now().isoformat(), int(file_id), user_id)
            )

        conn.commit()
        conn.close()
        self.send_json({"ok": True})

    # ── Delete ──

    def handle_delete(self, user_id, path):
        file_id = path.split("/api/files/delete/")[1].rstrip("/")
        if not file_id.isdigit():
            self.send_error_json("Invalid file ID")
            return

        ids_str = file_id
        ids = [int(x) for x in ids_str.split(",") if x.isdigit()]

        conn = get_db()
        files_to_del = conn.execute(
            "SELECT id, path, is_folder FROM files WHERE id IN ({}) AND user_id=? AND deleted=0".format(",".join(str(i) for i in ids)),
            (user_id,)
        ).fetchall()

        for f in files_to_del:
            if f["is_folder"]:
                real = resolve_path(user_id, f["path"])
                if real and os.path.isdir(real):
                    import shutil
                    shutil.rmtree(real, ignore_errors=True)
                    self._soft_delete(conn, f["id"], user_id)
            else:
                real = resolve_path(user_id, f["path"])
                if real and os.path.isfile(real):
                    os.remove(real)
                self._soft_delete(conn, f["id"], user_id)

        conn.commit()
        conn.close()
        self.send_json({"ok": True, "deleted": len(files_to_del)})

    def _soft_delete(self, conn, file_id, user_id):
        conn.execute(
            "UPDATE files SET deleted=1, modified_at=? WHERE id=? AND user_id=?",
            (datetime.now().isoformat(), file_id, user_id)
        )
        conn.execute(
            "UPDATE files SET deleted=1, modified_at=? WHERE user_id=? AND deleted=0 AND path LIKE (SELECT '%' || path || '/%' FROM files WHERE id=?)",
            (datetime.now().isoformat(), user_id, file_id)
        )

    # ── Move / Copy ──

    def handle_move_copy(self, user_id, action_path):
        is_move = "move" in action_path
        data = json.loads(self.read_body()) if not self.is_multipart() else {}
        file_ids_str = data.get("ids", "")
        target_path = data.get("target_path", "")

        ids = [int(x) for x in file_ids_str.split(",") if x.isdigit()]
        if not ids:
            self.send_error_json("No file IDs provided")
            return

        target_dir = resolve_path(user_id, target_path) if target_path else STORAGE_DIR
        if target_dir is None:
            self.send_error_json("Invalid target path")
            return
        os.makedirs(target_dir, exist_ok=True)

        conn = get_db()
        files = conn.execute(
            "SELECT id, name, path, is_folder, mime_type, size FROM files WHERE id IN ({}) AND user_id=? AND deleted=0".format(
                ",".join(str(i) for i in ids)
            ), (user_id,)
        ).fetchall()

        moved = 0
        for f in files:
            src_real = resolve_path(user_id, f["path"])
            dst_name = os.path.basename(f["path"].split("/")[-1]) if f["path"] else f["name"]
            dst_real = os.path.join(target_dir, dst_name)

            # Handle name collision
            if os.path.exists(dst_real):
                base, ext = os.path.splitext(dst_name)
                c = 1
                while os.path.exists(os.path.join(target_dir, f"{base}_{c}{ext}")):
                    c += 1
                dst_real = os.path.join(target_dir, f"{base}_{c}{ext}")
                dst_name = os.path.basename(dst_real)

            new_rel = os.path.relpath(target_dir, STORAGE_DIR)

            if f["is_folder"]:
                if is_move:
                    if src_real and os.path.isdir(src_real):
                        os.makedirs(dst_real, exist_ok=True)
                        if src_real != dst_real:
                            import shutil
                            shutil.move(src_real, dst_real)
                    conn.execute(
                        "UPDATE files SET path=?, modified_at=? WHERE id=?",
                        (new_rel, datetime.now().isoformat(), f["id"])
                    )
                    # Update child paths
                    old_prefix = f["path"] + "/" if f["path"] else ""
                    conn.execute(
                        "UPDATE files SET path = REPLACE(path, ?, ?) WHERE user_id=? AND path LIKE ? AND deleted=0",
                        (old_prefix, new_rel + "/", user_id, old_prefix + "%")
                    )
                else:
                    # Copy folder - recursive copy
                    if src_real and os.path.isdir(src_real):
                        import shutil
                        if os.path.exists(dst_real):
                            shutil.rmtree(dst_real)
                        shutil.copytree(src_real, dst_real)
                    conn.execute(
                        "INSERT INTO files (user_id, name, original_name, path, mime_type, size, is_folder, uploaded_at, modified_at) VALUES (?,?,?,?,?,0,1,?,?)",
                        (user_id, dst_name, dst_name, new_rel, "directory", datetime.now().isoformat(), datetime.now().isoformat())
                    )
            else:
                if is_move:
                    if src_real and os.path.isfile(src_real):
                        import shutil
                        shutil.move(src_real, dst_real)
                    conn.execute(
                        "UPDATE files SET path=?, modified_at=? WHERE id=?",
                        (new_rel, datetime.now().isoformat(), f["id"])
                    )
                else:
                    if src_real and os.path.isfile(src_real):
                        import shutil
                        shutil.copy2(src_real, dst_real)
                    conn.execute(
                        "INSERT INTO files (user_id, name, original_name, path, mime_type, size, uploaded_at, modified_at) VALUES (?,?,?,?,?,?,?,?)",
                        (user_id, dst_name, dst_name, new_rel, f["mime_type"], f["size"], datetime.now().isoformat(), datetime.now().isoformat())
                    )

            moved += 1

        conn.commit()
        conn.close()
        self.send_json({"ok": True, "moved": moved})

    # ── Create folder ──

    def handle_create_folder(self, user_id):
        data = json.loads(self.read_body()) if not self.is_multipart() else {}
        name = (data.get("name") or "").strip()
        parent_path = data.get("parent_path", "")

        safe_name = os.path.basename(name).replace("\x00", "")
        if not safe_name:
            self.send_error_json("Folder name required")
            return

        target_dir = resolve_path(user_id, parent_path) if parent_path else STORAGE_DIR
        if target_dir is None:
            self.send_error_json("Invalid path")
            return
        os.makedirs(target_dir, exist_ok=True)

        real_path = os.path.join(target_dir, safe_name)
        if os.path.exists(real_path):
            self.send_error_json("Folder already exists")
            return

        os.makedirs(real_path, exist_ok=True)
        db_path = os.path.relpath(target_dir, STORAGE_DIR)
        now = datetime.now().isoformat()

        conn = get_db()
        conn.execute(
            "INSERT INTO files (user_id, name, original_name, path, mime_type, size, is_folder, uploaded_at, modified_at) VALUES (?, ?, ?, ?, 'directory', 0, 1, ?, ?)",
            (user_id, safe_name, safe_name, db_path, now, now)
        )
        conn.commit()
        conn.close()
        self.send_json({"ok": True, "id": conn.execute("SELECT last_insert_rowid()").fetchone()[0], "path": db_path})

    # ── File transfer endpoint ──

    _transfer_tokens = {}
    _transfer_lock = threading.Lock()

    def _handle_transfer(self, path):
        if path == "/api/transfer/status" or path == "/api/transfer/status/":
            self._serve_transfer_status()
        elif path.startswith("/api/transfer/download/"):
            token = path.split("/api/transfer/download/")[-1].strip("/")
            self._serve_transfer_download(token)
        else:
            self.send_error_json("Not found", 404)

    def _serve_transfer_status(self):
        with self._transfer_lock:
            existing = list(self._transfer_tokens.keys())
        active = []
        for t in existing:
            data = self._transfer_tokens[t]
            if datetime.now().timestamp() < data.get("expires", 0):
                active.append(t)
            else:
                del self._transfer_tokens[t]
        if not active:
            import secrets
            token = secrets.token_urlsafe(16)
            BACKUP_PATH = os.path.join(DATA_DIR, "j2cloud_backup.tar.gz")
            expires_at = datetime.now().timestamp() + 3600
            with self._transfer_lock:
                self._transfer_tokens[token] = {"path": BACKUP_PATH, "expires": expires_at}
        else:
            token = active[0]
        local_addrs = _get_local_addrs()
        entries = []
        if local_addrs:
            for a in local_addrs:
                scheme = "http"
                if ":" in a:
                    entries.append(f"{scheme}://[{a}]:{PORT}")
                else:
                    entries.append(f"{scheme}://{a}:{PORT}")
        entries.append(f"http://localhost:{PORT}")
        url_base = "\n".join(entries)
        download_urls = [e.rstrip("/") + f"/api/transfer/download/{token}" for e in entries]
        self.send_json({
            "url": download_urls[0],
            "urls": download_urls,
            "active_count": len(active),
        })

    def _serve_transfer_download(self, token):
        BACKUP_PATH = os.path.join(DATA_DIR, "j2cloud_backup.tar.gz")
        with self._transfer_lock:
            data = self._transfer_tokens.get(token)
        if not data or datetime.now().timestamp() >= data.get("expires", 0):
            self.send_error_json("Link expirado ou inválido", 404)
            return
        if not os.path.isfile(BACKUP_PATH):
            self.send_error_json("Arquivo não encontrado", 404)
            return
        sz = os.path.getsize(BACKUP_PATH)
        self.send_response(200)
        self.send_header("Content-Type", "application/gzip")
        self.send_header("Content-Disposition", 'attachment; filename="j2cloud.tar.gz"')
        self.send_header("Content-Length", str(sz))
        self.end_headers()
        with open(BACKUP_PATH, "rb") as f:
            while True:
                chunk = f.read(65536)
                if not chunk:
                    break
                self.wfile.write(chunk)


# ─── Threaded server ──────────────────────────────────────────────────────────

class ThreadedHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address):
        import traceback
        tb = "".join(traceback.format_exception(*sys.exc_info())).strip()
        log(f"Connection error from {client_address}: " + tb)


# ─── Main ─────────────────────────────────────────────────────────────────────

def main():
    # Create default admin user if none exists
    conn = get_db()
    count = conn.execute("SELECT COUNT(*) as cnt FROM users").fetchone()["cnt"]
    if count == 0:
        admin_hash = hash_password("admin123")
        conn.execute("INSERT INTO users (username, password_hash) VALUES (?, ?)", ("admin", admin_hash))
        conn.commit()
        log("Default admin user created (admin/admin123). Change password after first login!")
    conn.close()

    import socket as _socket
    dual_stack_sock = None
    host6 = "::" if HOST in ("", "0.0.0.0", "*") else HOST
    try:
        ds = _socket.socket(_socket.AF_INET6, _socket.SOCK_STREAM)
        ds.setsockopt(_socket.IPPROTO_IPV6, _socket.IPV6_V6ONLY, 0)
        ds.setsockopt(_socket.SOL_SOCKET, _socket.SO_REUSEADDR, 1)
        ds.bind((host6, PORT))
        ds.listen(128)
        log(f"J2 Cloud Server dual-stack on [::{PORT}] (accepts both IPv4 and IPv6)")
        dual_stack_sock = ds
    except Exception as e:
        log(f"IPv6 not available ({e}), using IPv4 only")

    if dual_stack_sock:
        import socketserver
        class DualStackServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
            daemon_threads = True
            allow_reuse_address = True
            def server_bind(self):
                pass
            def server_activate(self):
                pass
            def handle_error(self, request, client_address):
                import traceback
                tb = ''.join(traceback.format_exception(*sys.exc_info())).strip()
                log("Connection error from " + str(client_address) + ": " + tb)

        server = DualStackServer((host6, PORT), J2CloudHandler)
        server.socket = dual_stack_sock
        log(f"Storage directory: {STORAGE_DIR}")
        log(f"Data directory: {DATA_DIR}")
    else:
        server = ThreadedHTTPServer((HOST, PORT), J2CloudHandler)
        log(f"J2 Cloud Server starting on http://{HOST}:{PORT}")
        log(f"Storage directory: {STORAGE_DIR}")
        log(f"Data directory: {DATA_DIR}")

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log("Server stopped by user")
        server.shutdown()


if __name__ == "__main__":
    main()
