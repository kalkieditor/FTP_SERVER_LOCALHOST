from __future__ import annotations

import io
import os
import re
import shutil
import socket
import sqlite3
import threading
import time
import zipfile
from datetime import datetime, timedelta
from functools import wraps
from pathlib import Path

from flask import (
    Flask,
    abort,
    flash,
    g,
    has_request_context,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from werkzeug.exceptions import HTTPException
from werkzeug.security import check_password_hash, generate_password_hash

BASE_DIR = Path(__file__).resolve().parent
STORAGE_DIR = Path(os.environ.get("FILE_HUB_STORAGE", BASE_DIR / "storage")).resolve()
DB_PATH = Path(os.environ.get("FILE_HUB_DB", BASE_DIR / "lan_file_hub.db")).resolve()
MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", "20480"))
APP_PORT = int(os.environ.get("PORT", "5050"))
DEFAULT_ADMIN_USER = os.environ.get("LAN_HUB_ADMIN_USER", "admin")
DEFAULT_ADMIN_PASS = os.environ.get("LAN_HUB_ADMIN_PASS", "admin123")
USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")
WINDOWS_FORBIDDEN_CHARS = set('<>:"/\\|?*')
TRANSFER_SUBDIR = "_Transfers"
TRANSFER_RETENTION_OPTIONS = (3, 7, 10, 15)
AUTO_CLEANUP_INTERVAL_SEC = int(os.environ.get("TRANSFER_CLEANUP_INTERVAL_SEC", "300"))
FOLDER_COLOR_OPTIONS = (
    "blue",
    "teal",
    "green",
    "orange",
    "red",
    "purple",
    "pink",
    "slate",
)

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "change-this-secret")
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_MB * 1024 * 1024
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

STORAGE_DIR.mkdir(parents=True, exist_ok=True)
TRANSFER_DIR = (STORAGE_DIR / TRANSFER_SUBDIR).resolve()
TRANSFER_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH.parent.mkdir(parents=True, exist_ok=True)
_cleanup_thread_started = False


def _db_connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _is_ajax_request() -> bool:
    return request.headers.get("X-Requested-With") == "XMLHttpRequest"


def _human_size(size: int) -> str:
    units = ["B", "KB", "MB", "GB", "TB"]
    value = float(size)
    for unit in units:
        if value < 1024 or unit == units[-1]:
            if unit == "B":
                return f"{int(value)} {unit}"
            return f"{value:.2f} {unit}"
        value /= 1024
    return f"{size} B"


def _client_ip() -> str:
    forwarded = request.headers.get("X-Forwarded-For", "").strip()
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.remote_addr or "unknown"


def _normalize_username(raw: str) -> str:
    username = raw.strip()
    if USERNAME_PATTERN.fullmatch(username):
        return username
    return ""


def _safe_redirect_target(target: str) -> str:
    if not target:
        return url_for("index")
    if "://" in target or target.startswith("//"):
        return url_for("index")
    if not target.startswith("/"):
        return url_for("index")
    return target


def _entry_name(raw: str) -> str:
    name = (raw or "").strip()
    if not name or name in {".", ".."}:
        return ""
    if name.endswith(" ") or name.endswith("."):
        return ""
    if any(ch in WINDOWS_FORBIDDEN_CHARS for ch in name):
        return ""
    if "\x00" in name:
        return ""
    return name


def _resolve_relative_path(raw_path: str, *, allow_root: bool = True) -> tuple[Path, str]:
    raw = (raw_path or "").strip()
    if raw in {"", "/", "."}:
        resolved = STORAGE_DIR
    else:
        normalized = raw.replace("\\", "/").strip("/")
        resolved = (STORAGE_DIR / normalized).resolve()

    if resolved == STORAGE_DIR:
        if not allow_root:
            abort(400, "Invalid path")
        return resolved, ""

    if STORAGE_DIR not in resolved.parents:
        abort(400, "Invalid path")

    return resolved, resolved.relative_to(STORAGE_DIR).as_posix()


def _safe_path(path: str) -> Path:
    resolved, _ = _resolve_relative_path(path, allow_root=False)
    return resolved


def _relative_to_storage(path: Path) -> str:
    return path.resolve().relative_to(STORAGE_DIR).as_posix()


def _unique_child_path(parent: Path, name: str) -> Path:
    target = parent / name
    if not target.exists():
        return target

    source = Path(name)
    stem = source.stem if source.suffix else source.name
    suffix = source.suffix

    counter = 1
    while True:
        candidate = parent / f"{stem}_{counter}{suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


def _lan_ip() -> str:
    probe_ip = "127.0.0.1"
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        probe_ip = sock.getsockname()[0]
    except OSError:
        pass
    finally:
        sock.close()
    return probe_ip


def _file_type(path: Path) -> str:
    if path.is_dir():
        return "Folder"
    if path.suffix:
        return path.suffix[1:].upper()
    return "FILE"


def _asset_version(filename: str) -> int:
    asset_path = BASE_DIR / "static" / filename
    try:
        return int(asset_path.stat().st_mtime)
    except OSError:
        return int(time.time())


def _log_activity(
    action: str,
    target: str = "",
    bytes_count: int = 0,
    status: str = "ok",
    actor: str | None = None,
    details: str = "",
) -> None:
    username = actor or "anonymous"
    ip = "system"
    user_agent = "system"

    if has_request_context():
        user = getattr(g, "user", None)
        if not actor:
            if user:
                username = user["username"]
            else:
                username = session.get("username", "anonymous")
        ip = _client_ip()
        user_agent = request.headers.get("User-Agent", "")[:255]

    with _db_connect() as conn:
        conn.execute(
            """
            INSERT INTO activity_log (ts, username, action, target, bytes, ip, user_agent, status, details)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                _now_str(),
                username,
                action,
                target,
                int(bytes_count),
                ip,
                user_agent,
                status,
                details,
            ),
        )


def _collect_entries(current_dir: Path, search: str):
    entries = []
    query = search.strip().lower()

    for item in current_dir.iterdir():
        if item.is_symlink():
            continue
        if current_dir == STORAGE_DIR and item.name == TRANSFER_SUBDIR:
            continue
        if query and query not in item.name.lower():
            continue

        try:
            stat = item.stat()
        except OSError:
            continue

        is_dir = item.is_dir()
        rel_path = _relative_to_storage(item)

        entries.append(
            {
                "name": item.name,
                "rel_path": rel_path,
                "is_dir": is_dir,
                "folder_color": "blue" if is_dir else "",
                "size": "-" if is_dir else _human_size(stat.st_size),
                "size_bytes": 0 if is_dir else stat.st_size,
                "mtime": datetime.fromtimestamp(stat.st_mtime),
                "type": _file_type(item),
                "open_url": url_for("index", path=rel_path) if is_dir else "",
                "download_url": url_for("download", filename=rel_path, _external=True)
                if not is_dir
                else "",
            }
        )

    folder_paths = [entry["rel_path"] for entry in entries if entry["is_dir"]]
    if folder_paths:
        color_map = _folder_color_map(folder_paths)
        for entry in entries:
            if not entry["is_dir"]:
                continue
            entry["folder_color"] = color_map.get(entry["rel_path"], "blue")

    return entries


def _sort_entries(entries, sort_by: str, order: str):
    reverse = order == "desc"

    def sort_key(entry):
        if sort_by == "name":
            return entry["name"].lower()
        if sort_by == "size":
            return entry["size_bytes"]
        if sort_by == "type":
            return entry["type"].lower()
        return entry["mtime"]

    folders = [entry for entry in entries if entry["is_dir"]]
    files = [entry for entry in entries if not entry["is_dir"]]

    folders.sort(key=sort_key, reverse=reverse)
    files.sort(key=sort_key, reverse=reverse)

    entries[:] = folders + files


def _library_stats():
    total_bytes = 0
    file_count = 0
    folder_count = 0

    for root, dirs, files in os.walk(STORAGE_DIR):
        root_path = Path(root).resolve()
        if root_path == STORAGE_DIR:
            dirs[:] = [name for name in dirs if name != TRANSFER_SUBDIR]
        folder_count += len(dirs)
        for filename in files:
            path = Path(root) / filename
            try:
                total_bytes += path.stat().st_size
                file_count += 1
            except OSError:
                continue

    stats = {
        "total_files": file_count,
        "total_folders": folder_count,
        "total_size": _human_size(total_bytes),
        "disk_free": "Unknown",
        "disk_used_percent": "Unknown",
    }

    try:
        usage = shutil.disk_usage(STORAGE_DIR)
        stats["disk_free"] = _human_size(usage.free)
        used_pct = (usage.used / usage.total) * 100 if usage.total > 0 else 0
        stats["disk_used_percent"] = f"{used_pct:.1f}%"
    except OSError:
        pass

    return stats


def _breadcrumbs(rel_path: str):
    crumbs = [{"name": "Root", "path": ""}]
    if not rel_path:
        return crumbs

    parts = Path(rel_path).parts
    current = []
    for part in parts:
        current.append(part)
        crumbs.append({"name": part, "path": "/".join(current)})
    return crumbs


def _folder_shortcuts(base_dir: Path, current_path: str, limit: int = 80):
    folders = []
    try:
        children = [item for item in base_dir.iterdir() if item.is_dir() and not item.is_symlink()]
    except OSError:
        return folders

    for child in sorted(children, key=lambda item: item.name.lower()):
        if base_dir == STORAGE_DIR and child.name == TRANSFER_SUBDIR:
            continue
        rel = _relative_to_storage(child)
        folders.append({"name": child.name, "path": rel, "active": rel == current_path})
        if len(folders) >= limit:
            break

    return folders


def _folder_content_stats(folder: Path) -> tuple[int, int]:
    total_bytes = 0
    file_count = 0
    for child in folder.rglob("*"):
        if child.is_file() and not child.is_symlink():
            try:
                total_bytes += child.stat().st_size
                file_count += 1
            except OSError:
                continue
    return total_bytes, file_count


def _safe_return_path(raw_path: str, fallback_rel: str) -> str:
    try:
        candidate, rel = _resolve_relative_path(raw_path or "", allow_root=True)
        if candidate.exists() and candidate.is_dir():
            return rel
    except HTTPException:
        pass
    return fallback_rel


def _is_transfer_rel(rel_path: str) -> bool:
    return rel_path == TRANSFER_SUBDIR or rel_path.startswith(f"{TRANSFER_SUBDIR}/")


def _parse_retention_days(raw_value: str) -> int:
    try:
        days = int(raw_value)
    except (TypeError, ValueError):
        return TRANSFER_RETENTION_OPTIONS[1]

    if days in TRANSFER_RETENTION_OPTIONS:
        return days
    return TRANSFER_RETENTION_OPTIONS[1]


def _normalize_folder_color(raw_value: str) -> str:
    color = (raw_value or "").strip().lower()
    if color in FOLDER_COLOR_OPTIONS:
        return color
    return ""


def _folder_color_map(rel_paths: list[str]) -> dict[str, str]:
    if not rel_paths:
        return {}

    placeholders = ",".join("?" for _ in rel_paths)
    with _db_connect() as conn:
        rows = conn.execute(
            f"SELECT rel_path, color FROM folder_meta WHERE rel_path IN ({placeholders})",
            rel_paths,
        ).fetchall()
    return {row["rel_path"]: row["color"] for row in rows}


def _set_folder_color(rel_path: str, color: str):
    with _db_connect() as conn:
        conn.execute(
            """
            INSERT INTO folder_meta (rel_path, color, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(rel_path) DO UPDATE SET
                color = excluded.color,
                updated_at = excluded.updated_at
            """,
            (rel_path, color, _now_str()),
        )


def _rebase_folder_meta(old_prefix: str, new_prefix: str):
    with _db_connect() as conn:
        rows = conn.execute(
            """
            SELECT rel_path, color
            FROM folder_meta
            WHERE rel_path = ? OR rel_path LIKE ?
            """,
            (old_prefix, f"{old_prefix}/%"),
        ).fetchall()
        if not rows:
            return

        conn.execute(
            "DELETE FROM folder_meta WHERE rel_path = ? OR rel_path LIKE ?",
            (old_prefix, f"{old_prefix}/%"),
        )

        now = _now_str()
        for row in rows:
            suffix = row["rel_path"][len(old_prefix) :]
            rebased_rel = f"{new_prefix}{suffix}"
            conn.execute(
                """
                INSERT INTO folder_meta (rel_path, color, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(rel_path) DO UPDATE SET
                    color = excluded.color,
                    updated_at = excluded.updated_at
                """,
                (rebased_rel, row["color"], now),
            )


def _delete_folder_meta(prefix: str):
    with _db_connect() as conn:
        conn.execute(
            "DELETE FROM folder_meta WHERE rel_path = ? OR rel_path LIKE ?",
            (prefix, f"{prefix}/%"),
        )


def _register_transfer_item(rel_path: str, retention_days: int, uploader: str):
    expires_at = (datetime.now() + timedelta(days=retention_days)).strftime("%Y-%m-%d %H:%M:%S")
    with _db_connect() as conn:
        conn.execute(
            """
            INSERT INTO transfer_items (rel_path, uploaded_at, expires_at, retention_days, uploader)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(rel_path) DO UPDATE SET
                uploaded_at = excluded.uploaded_at,
                expires_at = excluded.expires_at,
                retention_days = excluded.retention_days,
                uploader = excluded.uploader
            """,
            (rel_path, _now_str(), expires_at, retention_days, uploader),
        )


def _remove_transfer_item(rel_path: str):
    with _db_connect() as conn:
        conn.execute("DELETE FROM transfer_items WHERE rel_path = ?", (rel_path,))


def _cleanup_expired_transfers():
    now_str = _now_str()
    with _db_connect() as conn:
        expired_rows = conn.execute(
            """
            SELECT rel_path, retention_days
            FROM transfer_items
            WHERE expires_at <= ?
            """,
            (now_str,),
        ).fetchall()

    for row in expired_rows:
        rel_path = row["rel_path"]
        size = 0
        try:
            path = _safe_path(rel_path)
        except HTTPException:
            path = None

        if path and path.exists() and path.is_file():
            try:
                size = path.stat().st_size
                path.unlink()
            except OSError:
                pass

        _remove_transfer_item(rel_path)
        _log_activity(
            "transfer_auto_delete",
            target=rel_path,
            bytes_count=size,
            details=f"retention {row['retention_days']}d",
        )


def _cleanup_worker_loop():
    while True:
        try:
            _cleanup_expired_transfers()
        except Exception:
            pass
        time.sleep(max(60, AUTO_CLEANUP_INTERVAL_SEC))


def _start_cleanup_thread():
    global _cleanup_thread_started
    if _cleanup_thread_started:
        return

    worker = threading.Thread(
        target=_cleanup_worker_loop,
        name="transfer-cleanup",
        daemon=True,
    )
    worker.start()
    _cleanup_thread_started = True


def _collect_transfer_items(search: str):
    query = search.strip().lower()
    now = datetime.now()
    items = []
    stale = []

    with _db_connect() as conn:
        rows = conn.execute(
            """
            SELECT rel_path, uploaded_at, expires_at, retention_days, uploader
            FROM transfer_items
            ORDER BY uploaded_at DESC
            """
        ).fetchall()

    for row in rows:
        rel_path = row["rel_path"]
        try:
            file_path = _safe_path(rel_path)
        except HTTPException:
            stale.append(rel_path)
            continue

        if not file_path.exists() or not file_path.is_file():
            stale.append(rel_path)
            continue

        if query and query not in file_path.name.lower():
            continue

        try:
            stat = file_path.stat()
        except OSError:
            stale.append(rel_path)
            continue

        expires_dt = datetime.strptime(row["expires_at"], "%Y-%m-%d %H:%M:%S")
        seconds_left = (expires_dt - now).total_seconds()
        if seconds_left <= 0:
            left_label = "Expired"
        else:
            days_left = max(1, int((seconds_left + 86399) // 86400))
            left_label = f"{days_left} day(s)"

        items.append(
            {
                "name": file_path.name,
                "rel_path": rel_path,
                "size": _human_size(stat.st_size),
                "size_bytes": stat.st_size,
                "uploaded_at": row["uploaded_at"],
                "expires_at": row["expires_at"],
                "retention_days": row["retention_days"],
                "uploader": row["uploader"],
                "left_label": left_label,
            }
        )

    for rel_path in stale:
        _remove_transfer_item(rel_path)

    total_bytes = sum(item["size_bytes"] for item in items)
    return items, {"count": len(items), "size": _human_size(total_bytes)}


def _init_db() -> None:
    with _db_connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'user',
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                last_login TEXT
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS activity_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                username TEXT NOT NULL,
                action TEXT NOT NULL,
                target TEXT NOT NULL DEFAULT '',
                bytes INTEGER NOT NULL DEFAULT 0,
                ip TEXT NOT NULL DEFAULT '',
                user_agent TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'ok',
                details TEXT NOT NULL DEFAULT ''
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS transfer_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                rel_path TEXT NOT NULL UNIQUE,
                uploaded_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                retention_days INTEGER NOT NULL,
                uploader TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS folder_meta (
                rel_path TEXT PRIMARY KEY,
                color TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_activity_ts ON activity_log(ts)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_activity_user ON activity_log(username)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_activity_action ON activity_log(action)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_transfer_expires ON transfer_items(expires_at)")

        admin_exists = conn.execute(
            "SELECT id FROM users WHERE role = 'admin' AND is_active = 1 LIMIT 1"
        ).fetchone()
        if not admin_exists:
            existing_default = conn.execute(
                "SELECT id FROM users WHERE lower(username) = lower(?) LIMIT 1",
                (DEFAULT_ADMIN_USER,),
            ).fetchone()
            if existing_default:
                conn.execute(
                    "UPDATE users SET role = 'admin', is_active = 1 WHERE id = ?",
                    (existing_default["id"],),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO users (username, password_hash, role, is_active, created_at)
                    VALUES (?, ?, 'admin', 1, ?)
                    """,
                    (DEFAULT_ADMIN_USER, generate_password_hash(DEFAULT_ADMIN_PASS), _now_str()),
                )


_init_db()
_start_cleanup_thread()


def admin_required(view_func):
    @wraps(view_func)
    def wrapped(*args, **kwargs):
        user = getattr(g, "user", None)
        if not user or user["role"] != "admin":
            abort(403)
        return view_func(*args, **kwargs)

    return wrapped


@app.before_request
def enforce_authentication():
    endpoint = request.endpoint or ""
    if endpoint.startswith("static"):
        return None
    if endpoint in {"login"}:
        return None

    user_id = session.get("user_id")
    user = _fetch_user_by_id(user_id) if user_id else None
    if user and int(user["is_active"]) == 1:
        g.user = user
        _cleanup_expired_transfers()
        return None

    session.clear()
    if _is_ajax_request():
        return jsonify({"ok": False, "message": "Login required."}), 401

    next_url = request.full_path if request.query_string else request.path
    return redirect(url_for("login", next=next_url))


@app.context_processor
def inject_template_globals():
    return {
        "current_user": getattr(g, "user", None),
        "style_version": _asset_version("styles.css"),
        "script_version": _asset_version("app.js"),
    }


def _fetch_user_by_id(user_id: int):
    with _db_connect() as conn:
        return conn.execute(
            "SELECT id, username, password_hash, role, is_active, created_at, last_login FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()


def _fetch_user_by_username(username: str):
    with _db_connect() as conn:
        return conn.execute(
            "SELECT id, username, password_hash, role, is_active, created_at, last_login FROM users WHERE lower(username) = lower(?)",
            (username,),
        ).fetchone()


@app.route("/login", methods=["GET", "POST"])
def login():
    user_id = session.get("user_id")
    if user_id:
        user = _fetch_user_by_id(user_id)
        if user and int(user["is_active"]) == 1:
            return redirect(url_for("index"))

    next_url = request.args.get("next") or request.form.get("next") or url_for("index")
    safe_next = _safe_redirect_target(next_url)

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        user = _fetch_user_by_username(username) if username else None

        valid = (
            user
            and int(user["is_active"]) == 1
            and check_password_hash(user["password_hash"], password)
        )

        if valid:
            session.clear()
            session["user_id"] = user["id"]
            session["username"] = user["username"]
            session["role"] = user["role"]

            with _db_connect() as conn:
                conn.execute("UPDATE users SET last_login = ? WHERE id = ?", (_now_str(), user["id"]))

            _log_activity("login", actor=user["username"], status="ok")
            flash("Login successful.", "info")
            return redirect(safe_next)

        _log_activity(
            "login_failed",
            actor=username or "unknown",
            status="failed",
            details="Invalid credentials",
        )
        flash("Invalid username or password.", "error")

    return render_template("login.html", next_url=safe_next)


@app.route("/logout", methods=["GET"])
def logout():
    actor = None
    user = getattr(g, "user", None)
    if user:
        actor = user["username"]
    _log_activity("logout", actor=actor)
    session.clear()
    flash("Logged out.", "info")
    return redirect(url_for("login"))


@app.route("/", methods=["GET"])
@app.route("/manager", methods=["GET"])
def index():
    current_path_raw = request.args.get("path", "")
    search = request.args.get("q", "").strip()
    sort_by = request.args.get("sort", "name")
    order = request.args.get("order", "asc")

    if sort_by not in {"mtime", "name", "size", "type"}:
        sort_by = "name"
    if order not in {"asc", "desc"}:
        order = "asc"

    current_dir, current_path = _resolve_relative_path(current_path_raw, allow_root=True)
    if not current_dir.exists() or not current_dir.is_dir():
        flash("Folder not found.", "error")
        return redirect(url_for("index"))
    if current_path and _is_transfer_rel(current_path):
        return redirect(url_for("transfer"))

    entries = _collect_entries(current_dir, search)
    _sort_entries(entries, sort_by, order)

    parent_path = ""
    if current_dir != STORAGE_DIR:
        parent_path = _relative_to_storage(current_dir.parent)

    stats = _library_stats()
    top_folders = _folder_shortcuts(STORAGE_DIR, current_path)
    current_folders = _folder_shortcuts(current_dir, current_path)

    return render_template(
        "index.html",
        entries=entries,
        lan_ip=_lan_ip(),
        port=APP_PORT,
        current_path=current_path,
        parent_path=parent_path,
        search=search,
        sort_by=sort_by,
        order=order,
        breadcrumbs=_breadcrumbs(current_path),
        top_folders=top_folders,
        current_folders=current_folders,
        stats=stats,
        max_upload=_human_size(MAX_UPLOAD_MB * 1024 * 1024),
    )


@app.route("/transfer", methods=["GET"])
def transfer():
    search = request.args.get("q", "").strip()
    transfer_items, transfer_stats = _collect_transfer_items(search)

    return render_template(
        "transfer.html",
        transfer_items=transfer_items,
        transfer_stats=transfer_stats,
        retention_options=TRANSFER_RETENTION_OPTIONS,
        selected_retention=TRANSFER_RETENTION_OPTIONS[1],
        lan_ip=_lan_ip(),
        port=APP_PORT,
        search=search,
        max_upload=_human_size(MAX_UPLOAD_MB * 1024 * 1024),
    )


@app.route("/transfer/upload", methods=["POST"])
def transfer_upload():
    retention_days = _parse_retention_days(request.form.get("retention_days"))
    incoming_files = request.files.getlist("files")

    if not incoming_files or incoming_files == [None]:
        message = "No files selected."
        if _is_ajax_request():
            return jsonify({"ok": False, "message": message}), 400
        flash(message, "error")
        return redirect(url_for("transfer"))

    saved = 0
    skipped = 0

    for file in incoming_files:
        if file is None or not file.filename:
            skipped += 1
            continue

        incoming_name = Path(file.filename.replace("\\", "/")).name
        safe_name = _entry_name(incoming_name)
        if not safe_name:
            skipped += 1
            continue

        target = _unique_child_path(TRANSFER_DIR, safe_name)
        file.save(target)
        size = target.stat().st_size
        rel_path = _relative_to_storage(target)

        _register_transfer_item(rel_path, retention_days, g.user["username"])
        _log_activity(
            "transfer_upload",
            target=rel_path,
            bytes_count=size,
            details=f"auto-delete {retention_days}d",
        )
        saved += 1

    message = f"Transferred {saved} file(s). Skipped {skipped}. Auto-delete: {retention_days} day(s)."
    if _is_ajax_request():
        return jsonify(
            {
                "ok": True,
                "saved": saved,
                "skipped": skipped,
                "message": message,
                "redirect_url": url_for("transfer"),
            }
        )

    flash(message, "info")
    return redirect(url_for("transfer"))


@app.route("/transfer/delete/<path:target>", methods=["POST"])
def transfer_delete(target: str):
    path = _safe_path(target)
    if not path.exists() or not path.is_file():
        abort(404)

    rel_path = _relative_to_storage(path)
    if not _is_transfer_rel(rel_path):
        abort(400)

    size = path.stat().st_size
    path.unlink()
    _remove_transfer_item(rel_path)
    _log_activity("transfer_delete", target=rel_path, bytes_count=size)
    flash(f"Deleted transfer file: {path.name}", "info")
    return redirect(url_for("transfer"))


@app.route("/mkdir", methods=["POST"])
def create_folder():
    current_path_raw = request.form.get("current_path", "")
    folder_name = _entry_name(request.form.get("folder_name", ""))

    current_dir, current_path = _resolve_relative_path(current_path_raw, allow_root=True)
    if not current_dir.exists() or not current_dir.is_dir():
        flash("Current folder not found.", "error")
        return redirect(url_for("index"))

    if not folder_name:
        flash("Invalid folder name.", "error")
        return redirect(url_for("index", path=current_path))

    target = current_dir / folder_name
    if target.exists():
        flash("Folder already exists.", "error")
        return redirect(url_for("index", path=current_path))

    target.mkdir(parents=False, exist_ok=False)
    _log_activity("mkdir", target=_relative_to_storage(target))
    flash(f"Folder created: {folder_name}", "info")
    return redirect(url_for("index", path=current_path))


@app.route("/upload", methods=["POST"])
def upload():
    current_path_raw = request.form.get("current_path", "")
    current_dir, current_path = _resolve_relative_path(current_path_raw, allow_root=True)
    if not current_dir.exists() or not current_dir.is_dir():
        message = "Upload folder not found."
        if _is_ajax_request():
            return jsonify({"ok": False, "message": message}), 400
        flash(message, "error")
        return redirect(url_for("index"))

    incoming_files = request.files.getlist("files")
    if not incoming_files or incoming_files == [None]:
        message = "No files selected."
        if _is_ajax_request():
            return jsonify({"ok": False, "message": message}), 400
        flash(message, "error")
        return redirect(url_for("index", path=current_path))

    saved = 0
    skipped = 0

    for file in incoming_files:
        if file is None or not file.filename:
            skipped += 1
            continue

        incoming_name = Path(file.filename.replace("\\", "/")).name
        safe_name = _entry_name(incoming_name)
        if not safe_name:
            skipped += 1
            continue

        target = _unique_child_path(current_dir, safe_name)
        file.save(target)
        size = target.stat().st_size
        _log_activity("upload", target=_relative_to_storage(target), bytes_count=size)
        saved += 1

    message = f"Uploaded {saved} file(s). Skipped {skipped}."
    if _is_ajax_request():
        return jsonify(
            {
                "ok": True,
                "saved": saved,
                "skipped": skipped,
                "message": message,
                "redirect_url": url_for("index", path=current_path),
            }
        )

    flash(message, "info")
    return redirect(url_for("index", path=current_path))


@app.route("/download/<path:filename>", methods=["GET"])
def download(filename: str):
    path = _safe_path(filename)
    if not path.exists() or not path.is_file():
        abort(404)

    size = path.stat().st_size
    _log_activity("download", target=_relative_to_storage(path), bytes_count=size)
    return send_file(path, as_attachment=True, download_name=path.name)


@app.route("/delete/<path:target>", methods=["POST"])
def delete(target: str):
    path = _safe_path(target)
    if not path.exists() or not path.is_file():
        abort(404)

    default_return = ""
    if path.parent != STORAGE_DIR:
        default_return = _relative_to_storage(path.parent)

    return_path = _safe_return_path(request.form.get("return_path", ""), default_return)

    size = path.stat().st_size
    rel = _relative_to_storage(path)
    path.unlink()
    _remove_transfer_item(rel)
    _log_activity("delete_file", target=rel, bytes_count=size)
    flash(f"Deleted file: {path.name}", "info")
    return redirect(url_for("index", path=return_path))


@app.route("/delete-folder/<path:target>", methods=["POST"])
def delete_folder(target: str):
    path = _safe_path(target)
    if not path.exists() or not path.is_dir():
        abort(404)

    if path == TRANSFER_DIR:
        flash("Cannot delete the transfer root folder.", "error")
        return redirect(url_for("index"))

    default_return = ""
    if path.parent != STORAGE_DIR:
        default_return = _relative_to_storage(path.parent)
    return_path = _safe_return_path(request.form.get("return_path", ""), default_return)

    rel = _relative_to_storage(path)
    total_bytes, file_count = _folder_content_stats(path)
    shutil.rmtree(path)
    _delete_folder_meta(rel)

    with _db_connect() as conn:
        conn.execute(
            "DELETE FROM transfer_items WHERE rel_path = ? OR rel_path LIKE ?",
            (rel, f"{rel}/%"),
        )

    _log_activity(
        "delete_folder",
        target=rel,
        bytes_count=total_bytes,
        details=f"{file_count} files",
    )
    flash(f"Deleted folder: {path.name}", "info")
    return redirect(url_for("index", path=return_path))


@app.route("/rename/<path:target>", methods=["POST"])
def rename(target: str):
    source = _safe_path(target)
    if not source.exists():
        abort(404)

    if source == TRANSFER_DIR:
        flash("Cannot rename the transfer root folder.", "error")
        return redirect(url_for("index"))

    return_path = _safe_return_path(
        request.form.get("return_path", ""),
        _relative_to_storage(source.parent) if source.parent != STORAGE_DIR else "",
    )

    new_name = _entry_name(request.form.get("new_name", ""))
    if not new_name:
        flash("Invalid name.", "error")
        return redirect(url_for("index", path=return_path))

    if new_name == source.name:
        flash("Name unchanged.", "info")
        return redirect(url_for("index", path=return_path))

    destination = source.parent / new_name
    if destination.exists():
        flash("Name already exists in this folder.", "error")
        return redirect(url_for("index", path=return_path))

    old_rel = _relative_to_storage(source)
    source.rename(destination)
    new_rel = _relative_to_storage(destination)

    if destination.is_dir():
        _rebase_folder_meta(old_rel, new_rel)

    if _is_transfer_rel(old_rel):
        with _db_connect() as conn:
            conn.execute(
                "UPDATE transfer_items SET rel_path = ? WHERE rel_path = ?",
                (new_rel, old_rel),
            )

    action = "rename_folder" if destination.is_dir() else "rename_file"
    _log_activity(action, target=f"{old_rel} -> {new_rel}")
    flash(f"Renamed to: {new_name}", "info")
    return redirect(url_for("index", path=return_path))


@app.route("/folder-color/<path:target>", methods=["POST"])
def set_folder_color(target: str):
    folder = _safe_path(target)
    if not folder.exists() or not folder.is_dir():
        abort(404)

    rel = _relative_to_storage(folder)
    if _is_transfer_rel(rel):
        message = "Transfer zone folders cannot be recolored from File Manager."
        if _is_ajax_request():
            return jsonify({"ok": False, "message": message}), 400
        flash(message, "error")
        return redirect(url_for("index"))

    color = _normalize_folder_color(request.form.get("color", ""))
    if not color:
        message = "Invalid folder color."
        if _is_ajax_request():
            return jsonify({"ok": False, "message": message}), 400
        flash(message, "error")
        return redirect(url_for("index"))

    default_return = _relative_to_storage(folder.parent) if folder.parent != STORAGE_DIR else ""
    return_path = _safe_return_path(request.form.get("return_path", ""), default_return)

    _set_folder_color(rel, color)
    _log_activity("folder_color", target=f"{rel} -> {color}")
    message = f"Folder color updated: {folder.name}"

    if _is_ajax_request():
        return jsonify(
            {
                "ok": True,
                "message": message,
                "color": color,
                "redirect_url": url_for("index", path=return_path),
            }
        )

    flash(message, "info")
    return redirect(url_for("index", path=return_path))


@app.route("/move", methods=["POST"])
def move_item():
    source_raw = request.form.get("source", "")
    target_raw = request.form.get("target_dir", "")
    return_path = _safe_return_path(request.form.get("return_path", ""), "")

    try:
        source = _safe_path(source_raw)
        target_dir, target_rel = _resolve_relative_path(target_raw, allow_root=True)
    except HTTPException:
        message = "Invalid source or destination path."
        if _is_ajax_request():
            return jsonify({"ok": False, "message": message}), 400
        flash(message, "error")
        return redirect(url_for("index", path=return_path))

    if not source.exists():
        message = "Source item not found."
        if _is_ajax_request():
            return jsonify({"ok": False, "message": message}), 404
        flash(message, "error")
        return redirect(url_for("index", path=return_path))

    if not target_dir.exists() or not target_dir.is_dir():
        message = "Destination folder not found."
        if _is_ajax_request():
            return jsonify({"ok": False, "message": message}), 404
        flash(message, "error")
        return redirect(url_for("index", path=return_path))

    source_rel = _relative_to_storage(source)
    if _is_transfer_rel(source_rel) or _is_transfer_rel(target_rel):
        message = "Transfer zone items cannot be moved from File Manager."
        if _is_ajax_request():
            return jsonify({"ok": False, "message": message}), 400
        flash(message, "error")
        return redirect(url_for("index", path=return_path))

    if source.parent == target_dir:
        message = "Item is already in this folder."
        if _is_ajax_request():
            return jsonify({"ok": False, "message": message}), 400
        flash(message, "error")
        return redirect(url_for("index", path=return_path))

    if source.is_dir() and (target_dir == source or source in target_dir.parents):
        message = "Cannot move a folder into itself."
        if _is_ajax_request():
            return jsonify({"ok": False, "message": message}), 400
        flash(message, "error")
        return redirect(url_for("index", path=return_path))

    destination = _unique_child_path(target_dir, source.name)
    try:
        source.rename(destination)
    except OSError:
        try:
            destination = Path(shutil.move(str(source), str(destination)))
        except OSError:
            message = "Move failed. Check permissions and try again."
            if _is_ajax_request():
                return jsonify({"ok": False, "message": message}), 500
            flash(message, "error")
            return redirect(url_for("index", path=return_path))

    new_rel = _relative_to_storage(destination)
    if destination.is_dir():
        _rebase_folder_meta(source_rel, new_rel)

    action = "move_folder" if destination.is_dir() else "move_file"
    _log_activity(action, target=f"{source_rel} -> {new_rel}")

    destination_label = target_rel or "Root"
    message = f"Moved '{source.name}' to '{destination_label}'."
    if _is_ajax_request():
        return jsonify(
            {
                "ok": True,
                "message": message,
                "redirect_url": url_for("index", path=return_path),
            }
        )

    flash(message, "info")
    return redirect(url_for("index", path=return_path))


@app.route("/download-bundle", methods=["POST"])
def download_bundle():
    selected = request.form.getlist("selected")
    return_path = _safe_return_path(request.form.get("current_path", ""), "")

    unique_names = []
    seen = set()
    for name in selected:
        if name in seen:
            continue
        seen.add(name)
        unique_names.append(name)

    if not unique_names:
        flash("No files or folders selected for ZIP download.", "error")
        return redirect(url_for("index", path=return_path))

    archive = io.BytesIO()
    added_files = 0
    total_bytes = 0

    with zipfile.ZipFile(archive, mode="w", compression=zipfile.ZIP_DEFLATED) as bundle:
        for name in unique_names:
            entry = _safe_path(name)
            if not entry.exists():
                continue

            if entry.is_file():
                rel = _relative_to_storage(entry)
                bundle.write(entry, arcname=rel)
                added_files += 1
                total_bytes += entry.stat().st_size
                continue

            if entry.is_dir():
                for child in entry.rglob("*"):
                    if child.is_file() and not child.is_symlink():
                        rel = _relative_to_storage(child)
                        bundle.write(child, arcname=rel)
                        added_files += 1
                        total_bytes += child.stat().st_size

    if added_files == 0:
        flash("Selected items are unavailable.", "error")
        return redirect(url_for("index", path=return_path))

    archive.seek(0)
    _log_activity(
        "download_bundle",
        target=f"{added_files} files",
        bytes_count=total_bytes,
    )

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return send_file(
        archive,
        as_attachment=True,
        download_name=f"lan_file_hub_{stamp}.zip",
        mimetype="application/zip",
    )


@app.route("/admin", methods=["GET"])
@admin_required
def admin():
    today = datetime.now().strftime("%Y-%m-%d")
    transfer_actions = (
        "upload",
        "transfer_upload",
        "download",
        "download_bundle",
        "delete_file",
        "transfer_delete",
        "transfer_auto_delete",
        "delete_folder",
        "mkdir",
    )

    with _db_connect() as conn:
        users = conn.execute(
            """
            SELECT id, username, role, is_active, created_at, last_login
            FROM users
            ORDER BY role DESC, username ASC
            """
        ).fetchall()
        activity = conn.execute(
            """
            SELECT id, ts, username, action, target, bytes, ip, status
            FROM activity_log
            ORDER BY id DESC
            LIMIT 200
            """
        ).fetchall()

        total_users = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
        active_users = conn.execute("SELECT COUNT(*) AS c FROM users WHERE is_active = 1").fetchone()["c"]
        transfers_today = conn.execute(
            f"""
            SELECT COUNT(*) AS c
            FROM activity_log
            WHERE action IN ({','.join('?' for _ in transfer_actions)}) AND substr(ts, 1, 10) = ?
            """,
            (*transfer_actions, today),
        ).fetchone()["c"]
        unique_users_today = conn.execute(
            f"""
            SELECT COUNT(DISTINCT username) AS c
            FROM activity_log
            WHERE action IN ({','.join('?' for _ in transfer_actions)}) AND substr(ts, 1, 10) = ?
            """,
            (*transfer_actions, today),
        ).fetchone()["c"]
        bytes_today = conn.execute(
            f"""
            SELECT COALESCE(SUM(bytes), 0) AS b
            FROM activity_log
            WHERE action IN ({','.join('?' for _ in transfer_actions)}) AND substr(ts, 1, 10) = ?
            """,
            (*transfer_actions, today),
        ).fetchone()["b"]
        failed_logins_today = conn.execute(
            """
            SELECT COUNT(*) AS c
            FROM activity_log
            WHERE action = 'login_failed' AND substr(ts, 1, 10) = ?
            """,
            (today,),
        ).fetchone()["c"]

    stats = {
        "total_users": total_users,
        "active_users": active_users,
        "transfers_today": transfers_today,
        "unique_users_today": unique_users_today,
        "transfer_bytes_today": _human_size(int(bytes_today)),
        "failed_logins_today": failed_logins_today,
    }

    return render_template("admin.html", users=users, activity=activity, stats=stats)


@app.route("/admin/users/create", methods=["POST"])
@admin_required
def admin_create_user():
    username = _normalize_username(request.form.get("username", ""))
    password = request.form.get("password", "")
    role = request.form.get("role", "user").strip().lower()

    if not username:
        flash("Username must be 3-32 chars: letters, numbers, _, -, .", "error")
        return redirect(url_for("admin"))

    if role not in {"user", "admin"}:
        flash("Role must be user or admin.", "error")
        return redirect(url_for("admin"))

    if len(password) < 8:
        flash("Password must be at least 8 characters.", "error")
        return redirect(url_for("admin"))

    with _db_connect() as conn:
        exists = conn.execute(
            "SELECT id FROM users WHERE lower(username) = lower(?)", (username,)
        ).fetchone()
        if exists:
            flash("Username already exists.", "error")
            return redirect(url_for("admin"))

        conn.execute(
            """
            INSERT INTO users (username, password_hash, role, is_active, created_at)
            VALUES (?, ?, ?, 1, ?)
            """,
            (username, generate_password_hash(password), role, _now_str()),
        )

    _log_activity("user_create", target=f"{username} ({role})")
    flash(f"User created: {username}", "info")
    return redirect(url_for("admin"))


@app.route("/admin/users/<int:user_id>/toggle", methods=["POST"])
@admin_required
def admin_toggle_user(user_id: int):
    with _db_connect() as conn:
        user = conn.execute(
            "SELECT id, username, role, is_active FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        if not user:
            abort(404)

        if user["id"] == g.user["id"] and int(user["is_active"]) == 1:
            flash("You cannot disable your own account.", "error")
            return redirect(url_for("admin"))

        if user["role"] == "admin" and int(user["is_active"]) == 1:
            admin_count = conn.execute(
                "SELECT COUNT(*) AS c FROM users WHERE role = 'admin' AND is_active = 1"
            ).fetchone()["c"]
            if admin_count <= 1:
                flash("Cannot disable the last active admin.", "error")
                return redirect(url_for("admin"))

        new_state = 0 if int(user["is_active"]) == 1 else 1
        conn.execute("UPDATE users SET is_active = ? WHERE id = ?", (new_state, user_id))

    label = "enabled" if new_state == 1 else "disabled"
    _log_activity("user_status_change", target=f"{user['username']} -> {label}")
    flash(f"{user['username']} is now {label}.", "info")
    return redirect(url_for("admin"))


@app.route("/admin/users/<int:user_id>/password", methods=["POST"])
@admin_required
def admin_reset_password(user_id: int):
    new_password = request.form.get("new_password", "")
    if len(new_password) < 8:
        flash("New password must be at least 8 characters.", "error")
        return redirect(url_for("admin"))

    with _db_connect() as conn:
        user = conn.execute(
            "SELECT id, username FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        if not user:
            abort(404)

        conn.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?",
            (generate_password_hash(new_password), user_id),
        )

    _log_activity("password_reset", target=user["username"])
    flash(f"Password updated for {user['username']}.", "info")
    return redirect(url_for("admin"))


@app.errorhandler(403)
def forbidden(_error):
    flash("Admin access required.", "error")
    return redirect(url_for("index"))


@app.errorhandler(413)
def too_large(_error):
    message = f"File too large. Max upload size is {MAX_UPLOAD_MB} MB."
    if _is_ajax_request():
        return jsonify({"ok": False, "message": message}), 413
    flash(message, "error")
    return redirect(url_for("index"))


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=APP_PORT, debug=False)
