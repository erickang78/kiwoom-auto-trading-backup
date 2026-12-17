"""Same-origin login and fixed server-side routing to isolated tenant APIs."""

from __future__ import annotations

import http.client
import hmac
import os
import secrets
import shutil
import importlib.util
import json
import datetime
import re
import threading
import time
from email import policy
from email.parser import BytesParser
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from shared_auth import SharedAuth
from invitation_admin import admin_page, provisioning_request, settings_script
from account_settings import account_page, image_type, save_credentials, trading_stopped, stopped_trading


_network_tracker_lock = threading.Lock()
TRANSFER_QUOTA_BYTES = 3_000_000_000_000
ORDER_CLEANUP_HISTORY = Path("/opt/kiwoom/state/order-cleanup-runs.jsonl")


def server_resource_status():
    def cpu_ticks():
        fields = Path("/proc/stat").read_text().splitlines()[0].split()[1:]
        values = [int(value) for value in fields]
        idle = values[3] + (values[4] if len(values) > 4 else 0)
        return sum(values), idle

    first_total, first_idle = cpu_ticks()
    time.sleep(0.15)
    second_total, second_idle = cpu_ticks()
    delta_total = max(1, second_total - first_total)
    delta_idle = max(0, second_idle - first_idle)
    memory = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        key, value, *_ = line.split()
        memory[key.rstrip(":")] = int(value) * 1024
    memory_total = memory["MemTotal"]
    memory_available = memory.get("MemAvailable", memory.get("MemFree", 0))
    memory_used = max(0, memory_total - memory_available)
    disk = shutil.disk_usage("/")

    interface = next((line.split()[0] for line in Path("/proc/net/route").read_text().splitlines()[1:]
                      if len(line.split()) > 2 and line.split()[1] == "00000000"), None)
    if not interface:
        raise OSError("default network interface unavailable")
    stats = Path("/sys/class/net") / interface / "statistics"
    rx_bytes = int((stats / "rx_bytes").read_text())
    tx_bytes = int((stats / "tx_bytes").read_text())
    counters = {"rx": rx_bytes, "tx": tx_bytes}
    now = datetime.datetime.now(datetime.timezone.utc)
    month = now.strftime("%Y-%m")
    tracker = Path("/opt/kiwoom/shared-router/secrets/server-network-monthly.json")
    boot_time = int(next(line.split()[1] for line in Path("/proc/stat").read_text().splitlines()
                         if line.startswith("btime ")))
    month_start = datetime.datetime(now.year, now.month, 1, tzinfo=datetime.timezone.utc).timestamp()
    with _network_tracker_lock:
        try:
            state = json.loads(tracker.read_text())
        except (OSError, ValueError):
            state = {}
        if state.get("month") == month and isinstance(state.get("used_bytes"), int):
            used_transfer = state["used_bytes"]
            prior = state.get("counters", {})
            for key in ("rx", "tx"):
                current = counters[key]
                previous = prior.get(key)
                used_transfer += current - previous if isinstance(previous, int) and current >= previous else current
            tracked_from = state.get("tracked_from")
        else:
            # The current server was launched this month, so its interface counters
            # represent this month's full usage on first initialization.
            used_transfer = sum(counters.values()) if boot_time >= month_start else 0
            tracked_from = datetime.datetime.fromtimestamp(boot_time if boot_time >= month_start else now.timestamp(), datetime.timezone.utc).isoformat()
        state = {"month": month, "used_bytes": used_transfer, "counters": counters, "tracked_from": tracked_from}
        temporary = tracker.with_suffix(".tmp")
        temporary.write_text(json.dumps(state))
        os.chmod(temporary, 0o600)
        os.replace(temporary, tracker)
    transfer_remaining = max(0, TRANSFER_QUOTA_BYTES - used_transfer)
    return {
        "cpu_cores": os.cpu_count() or 1,
        "cpu_percent": round(100 * (delta_total - delta_idle) / delta_total, 1),
        "memory_total_bytes": memory_total,
        "memory_used_bytes": memory_used,
        "memory_percent": round(100 * memory_used / memory_total, 1),
        "disk_total_bytes": disk.total,
        "disk_used_bytes": disk.used,
        "disk_free_bytes": disk.free,
        "transfer_quota_bytes": TRANSFER_QUOTA_BYTES,
        "transfer_used_bytes": used_transfer,
        "transfer_remaining_bytes": transfer_remaining,
        "transfer_estimated": True,
        "transfer_tracked_from": tracked_from,
    }


STYLE = '<style>body{font-family:system-ui;background:#f2f5f8;color:#142236;margin:0;display:grid;place-items:center;min-height:100vh}main{box-sizing:border-box;background:white;border-radius:20px;padding:30px;width:min(92vw,420px)}label{display:block;margin:18px 0 7px}input,button{box-sizing:border-box;width:100%;padding:13px;font:inherit;border-radius:10px}input{border:1px solid #cdd8e3}button{margin-top:17px;border:0;background:#147a67;color:white;font-weight:700}p{color:#66758a}</style>'
LOGIN = '<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>키움 자동매매 · 로그인</title>'+STYLE+'<main><h1>키움 자동매매</h1><form method="post" action="/login"><label for="username">사용자 이름</label><input id="username" name="username" required autocomplete="username"><label for="password">비밀번호</label><input id="password" name="password" type="password" required autocomplete="current-password"><button>로그인</button></form><p><a href="/signup">초대받아 회원가입하기</a></p></main></html>'
SIGNUP = '<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>키움 자동매매 · 회원가입</title>'+STYLE+'<main><h1>회원가입</h1><p>관리자에게 받은 초대 코드로 가입하고 로그인 ID를 직접 정합니다.</p><form method="post" action="/signup" enctype="multipart/form-data"><label for="invite">초대 코드</label><input id="invite" name="invite" required autocomplete="off"><label for="username">사용할 ID</label><input id="username" name="username" pattern="[a-z][a-z0-9-]{2,30}" minlength="3" maxlength="31" required autocomplete="username"><p>영문 소문자로 시작하는 3~31자의 영문 소문자·숫자·-</p><label for="password">비밀번호 (10자 이상)</label><input id="password" name="password" type="password" minlength="10" required autocomplete="new-password"><label for="confirm_password">비밀번호 확인</label><input id="confirm_password" name="confirm_password" type="password" minlength="10" required autocomplete="new-password"><label for="photo">프로필 사진 (선택)</label><input id="photo" name="photo" type="file" accept="image/jpeg,image/png,image/webp"><div id="photo-preview-wrap" hidden style="margin-top:12px"><img id="photo-preview" alt="선택한 프로필 사진 미리보기" style="width:88px;height:88px;object-fit:cover;border-radius:16px"><p id="photo-name"></p></div><p id="photo-error" role="alert"></p><small>JPG·PNG·WebP, 최대 5MB</small><button>회원가입</button></form><p><a href="/login">로그인으로 돌아가기</a></p></main><script>const photoInput=document.querySelector("#photo"),photoPreview=document.querySelector("#photo-preview"),photoWrap=document.querySelector("#photo-preview-wrap"),photoName=document.querySelector("#photo-name"),photoError=document.querySelector("#photo-error");let photoUrl;photoInput.addEventListener("change",()=>{if(photoUrl)URL.revokeObjectURL(photoUrl);photoUrl=undefined;photoPreview.removeAttribute("src");photoWrap.hidden=true;photoError.textContent="";const file=photoInput.files[0];if(!file)return;if(!["image/jpeg","image/png","image/webp"].includes(file.type)||file.size>5242880){photoInput.value="";photoError.textContent="JPG·PNG·WebP 사진을 5MB 이하로 선택해 주세요.";return}photoUrl=URL.createObjectURL(file);photoPreview.src=photoUrl;photoName.textContent=file.name;photoWrap.hidden=false});</script></html>'


READ_ONLY_POST_PATHS = frozenset({
    "/v1/real/refresh", "/v1/mock/refresh", "/v1/market/investor-flow",
    "/v1/coin/refresh", "/v1/market/quote/domestic", "/v1/market/quote/us/search",
    "/v1/market/quote/us", "/v1/market/chart/domestic", "/v1/market/chart/us",
    "/v1/market/strategy", "/v1/market/news", "/v1/market/ranking",
    "/v1/trade/us/search", "/v1/trade/us/quote",
})
READ_ONLY_ACTIONS = {
    "/v1/trading/auto": frozenset({"status", "performance"}),
    "/v1/trading/control": frozenset({"status"}),
    "/v1/market/signal-validation": frozenset({"status"}),
    # Kakao credentials and OAuth are account-level settings. Permit those
    # explicit actions in dashboard read-only mode while leaving message sends
    # and tests blocked.
    "/v1/notifications/kakao": frozenset({"status", "setup", "authorize", "disconnect"}),
}


def read_only_request_allowed(method: str, path: str, body: bytes | None = None) -> bool:
    """Allow dashboard reads while excluding orders and state-changing controls."""
    path = urlsplit(path).path
    if method == "GET":
        return path == "/v1/market/stock-list"
    if method != "POST":
        return False
    if path in READ_ONLY_POST_PATHS:
        return True
    if path not in READ_ONLY_ACTIONS:
        return False
    try:
        payload = json.loads(body or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return False
    if not isinstance(payload, dict):
        return False
    action = payload.get("action", "status")
    return action in READ_ONLY_ACTIONS[path]


class SharedGateway:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.config = json.loads((self.root / "config.json").read_text())
        self.origin = self.config["origin"]
        self.port = int(self.config["port"])
        self.tenants = self.config["tenants"]
        self.read_only_dashboard = self.config.get("read_only_dashboard", False)
        if not isinstance(self.read_only_dashboard, bool):
            raise ValueError("read_only_dashboard must be boolean")
        if not self.origin.startswith("https://") or self.origin.count("/") != 2 or not 1024 <= self.port <= 65535:
            raise ValueError("invalid shared gateway origin or port")
        for tenant_id, tenant in self.tenants.items():
            if not re.fullmatch(r"[a-z][a-z0-9-]{2,30}", tenant_id):
                raise ValueError("invalid tenant ID")
            if not 1024 <= int(tenant["api_port"]) <= 65535:
                raise ValueError("invalid tenant API port")
            for key in ("dashboard_root", "backend_token_file"):
                if not Path(tenant[key]).is_absolute():
                    raise ValueError("tenant paths must be absolute")
            for key in ("real_credentials_file", "upbit_credentials_file"):
                if tenant.get(key) and not Path(tenant[key]).is_absolute():
                    raise ValueError("tenant credential paths must be absolute")
        token_paths = [Path(t["backend_token_file"]).resolve() for t in self.tenants.values()]
        if len(token_paths) != len(set(token_paths)) or (self.root / "secrets/users.sqlite3").resolve() in token_paths:
            raise ValueError("tenant token files overlap another tenant or auth database")
        credential_paths = []
        protected = {(self.root / "secrets/users.sqlite3").resolve()}
        protected.update(Path(t["backend_token_file"]).resolve() for t in self.tenants.values())
        for tenant in self.tenants.values():
            for key in ("real_credentials_file", "upbit_credentials_file"):
                if tenant.get(key):
                    path = Path(tenant[key])
                    if path.resolve() in protected or path.resolve() in credential_paths or path.parent.is_symlink():
                        raise ValueError("credential path overlaps protected or another tenant file")
                    credential_paths.append(path.resolve())
            if tenant.get("auto_trading_state_file") and not Path(tenant["auto_trading_state_file"]).is_absolute():
                raise ValueError("trading state path must be absolute")
        self.auth = SharedAuth(self.root / "secrets/users.sqlite3")
        self.failures = {}
        self.lock = threading.Lock()

    def tenant_for(self, user):
        return self.tenants.get(user["tenant_id"]) if user else None

    def notify_owner_login(self, username):
        """Queue a login notice through the owner's existing Kakao connection."""
        tenant = self.tenants.get("owner")
        if not tenant:
            return
        try:
            bearer = Path(tenant["backend_token_file"]).read_text().strip()
            body = json.dumps({"action": "login_notice", "username": username}).encode()
            conn = http.client.HTTPConnection("127.0.0.1", int(tenant["api_port"]), timeout=3)
            try:
                conn.request("POST", "/v1/notifications/kakao", body=body, headers={
                    "Authorization": "Bearer " + bearer,
                    "Origin": tenant["backend_origin"],
                    "Content-Type": "application/json",
                })
                response = conn.getresponse()
                response.read(4096)
                if response.status != 200:
                    print("kakao_login_notice_enqueue_failed", flush=True)
            finally:
                conn.close()
        except (OSError, ValueError, KeyError, TypeError):
            # A Kakao outage must not prevent a valid user from logging in.
            print("kakao_login_notice_enqueue_failed", flush=True)


    def handler(self):
        app = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def respond(self, code, body=b"", kind="text/html; charset=utf-8", extra=None):
                if isinstance(body, str):
                    body = body.encode()
                csrf_cookie = None
                if isinstance(body, bytes) and kind.startswith("text/html") and b"<form" in body:
                    csrf = self.csrf_cookie()
                    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", csrf):
                        csrf = secrets.token_urlsafe(32)
                    hidden = '<input type="hidden" name="_csrf" value="' + csrf + '">'
                    body = re.sub(rb"(<form\b[^>]*>)", lambda match: match.group(1) + hidden.encode(), body)
                    csrf_cookie = "__Host-moa_csrf=" + csrf + "; Path=/; Secure; HttpOnly; SameSite=Strict"
                self.send_response(code)
                if csrf_cookie:
                    self.send_header("Set-Cookie", csrf_cookie)
                for key, value in {"Content-Type": kind, "Content-Length": str(len(body)), "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", **(extra or {})}.items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(body)

            def body(self, limit=8192):
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 <= size <= limit:
                    raise ValueError("request too large")
                data = self.rfile.read(size)
                if len(data) != size:
                    raise ValueError("incomplete request")
                return data

            def form(self, path):
                content_type = self.headers.get("Content-Type", "")
                if path not in ("/signup", "/activate") or not content_type.startswith("multipart/form-data;"):
                    return parse_qs(self.body().decode()), None
                if "\r" in content_type or "\n" in content_type or len(content_type) > 200:
                    raise ValueError("invalid multipart header")
                envelope = ("Content-Type: " + content_type + "\r\nMIME-Version: 1.0\r\n\r\n").encode() + self.body(5400000)
                message = BytesParser(policy=policy.default).parsebytes(envelope)
                if not message.is_multipart() or len(message.get_payload()) > 7:
                    raise ValueError("invalid multipart body")
                fields = {}
                photo = None
                for part in message.iter_parts():
                    if part.get_content_disposition() != "form-data":
                        raise ValueError("invalid multipart part")
                    name = part.get_param("name", header="content-disposition")
                    value = part.get_payload(decode=True)
                    if name == "photo":
                        if photo is not None or value is None or len(value) > 5242880:
                            raise ValueError("invalid photo")
                        if value:
                            if image_type(value) != part.get_content_type():
                                raise ValueError("invalid photo")
                            photo = value
                    elif name in ("_csrf", "invite", "username", "password", "confirm_password"):
                        if name in fields or value is None or len(value) > 2048:
                            raise ValueError("invalid form field")
                        fields[name] = [value.decode("utf-8")]
                    else:
                        raise ValueError("unexpected form field")
                return fields, photo

            def photo_file(self, user):
                return app.root / "secrets" / "photos" / (user["tenant_id"] + ".image")

            def save_photo(self, user, data):
                target = self.photo_file(user)
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                temporary = target.with_name(target.name + "." + secrets.token_hex(8))
                fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                try:
                    with os.fdopen(fd, "wb") as handle:
                        handle.write(data)
                        handle.flush()
                        os.fsync(handle.fileno())
                    os.replace(temporary, target)
                finally:
                    temporary.unlink(missing_ok=True)

            def account(self, user, message="", code=200):
                tenant = app.tenant_for(user)
                if not tenant:
                    return self.respond(503, "Tenant unavailable")
                session_cookie = "moa_shared_session=" + self.token() + "; Path=/; Max-Age=604800; Secure; HttpOnly; SameSite=Lax"
                page = account_page(user["username"], tenant, self.photo_file(user).is_file(), message)
                return self.respond(code, page, extra={"Set-Cookie": session_cookie})

            def token(self):
                try:
                    return SimpleCookie(self.headers.get("Cookie", ""))["moa_shared_session"].value
                except (KeyError, ValueError):
                    return ""

            def csrf_cookie(self):
                try:
                    return SimpleCookie(self.headers.get("Cookie", ""))["__Host-moa_csrf"].value
                except (KeyError, ValueError):
                    return ""

            def user(self):
                return app.auth.session_user(self.token())

            def proxy(self, user, kakao_payload=None, capture=False):
                tenant = app.tenant_for(user)
                if not tenant:
                    if capture:
                        return 503, b'{"error":"tenant_unavailable"}'
                    return self.respond(503, json.dumps({"error": "tenant_unavailable"}), "application/json")
                if self.command == "POST" and kakao_payload is None and self.headers.get("Origin") != app.origin:
                    return self.respond(403, "Forbidden")
                try:
                    body = json.dumps(kakao_payload).encode() if kakao_payload is not None else self.body() if self.command == "POST" else None
                    if app.read_only_dashboard or tenant.get("read_only_dashboard", False):
                        allowed = (
                            self.command == "GET"
                            and self.path == "/account/kakao/status"
                            and kakao_payload == {"action": "status"}
                        ) or read_only_request_allowed(self.command, self.path, body)
                        if not allowed:
                            if capture:
                                return 403, b'{"error":"read_only_mode"}'
                            return self.respond(403, json.dumps({"error": "read_only_mode"}), "application/json")
                    bearer = Path(tenant["backend_token_file"]).read_text().strip()
                    headers = {"Authorization": "Bearer " + bearer, "Origin": tenant["backend_origin"]}
                    if kakao_payload is not None:
                        headers["Content-Type"] = "application/json"
                    elif self.headers.get("Content-Type"):
                        headers["Content-Type"] = self.headers["Content-Type"]
                    conn = http.client.HTTPConnection("127.0.0.1", int(tenant["api_port"]), timeout=30)
                    try:
                        conn.request("POST" if kakao_payload is not None else self.command, "/v1/notifications/kakao" if kakao_payload is not None else self.path, body=body, headers=headers)
                        response = conn.getresponse()
                        payload = response.read(1024 * 1024 + 1)
                        if len(payload) > 1024 * 1024:
                            if capture:
                                return 502, b'{"error":"upstream_response_too_large"}'
                            return self.respond(502, "Upstream response too large")
                        if capture:
                            return response.status, payload
                        self.respond(response.status, payload, response.getheader("Content-Type", "application/json"))
                    finally:
                        conn.close()
                except ValueError:
                    if capture:
                        return 400, b'{"error":"invalid_request"}'
                    self.respond(400, "Invalid request")
                except (OSError, http.client.HTTPException):
                    if capture:
                        return 502, b'{"error":"upstream_unavailable"}'
                    self.respond(502, json.dumps({"error": "upstream_unavailable"}), "application/json")

            def redirect(self, location):
                self.send_response(303)
                self.send_header("Location", location)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def backup_status(self, tenant):
                path = tenant.get("backup_status_file")
                if not path or not Path(path).is_file():
                    return self.respond(404, "Not found")
                spec = importlib.util.spec_from_file_location("tenant_backup_status", path)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                self.respond(200, json.dumps(module.read_status()), "application/json")

            def order_cleanup_history(self):
                path = ORDER_CLEANUP_HISTORY
                records = []
                try:
                    lines = path.read_text().splitlines()
                except OSError:
                    lines = []
                for line in reversed(lines):
                    try:
                        item = json.loads(line)
                        if not isinstance(item, dict) or item.get("status") not in {"success", "failure"}:
                            continue
                        datetime.datetime.fromisoformat(item["run_at"])
                        records.append({
                            "run_at": item["run_at"],
                            "status": item["status"],
                            "deleted": max(0, int(item.get("deleted", 0))),
                            "retained": max(0, int(item["retained"])) if item.get("retained") is not None else None,
                            "unverified": max(0, int(item["unverified"])) if item.get("unverified") is not None else None,
                            "message": "실행 중 오류가 발생했습니다." if item["status"] == "failure" else str(item.get("message", "완료"))[:120],
                        })
                    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
                        continue
                    if len(records) >= 30:
                        break
                self.respond(200, json.dumps({"items": records}), "application/json")

            def change_history(self, tenant):
                if tenant.get("tenant_id") not in (None, "owner"):
                    return self.respond(403, json.dumps({"error": "owner_only"}), "application/json")
                roots = (
                    ("대시보드", Path(tenant["dashboard_root"])),
                    ("백업도구", Path("/opt/kiwoom/backup-tools")),
                    ("서버코드", Path("/opt/kiwoom/current")),
                    ("서비스 설정", Path("/etc/systemd/system")),
                )
                allowed = {".py", ".js", ".html", ".css", ".sh", ".service", ".txt", ".md"}
                items = []
                for label, root in roots:
                    if not root.is_dir():
                        continue
                    for directory, dirs, files in os.walk(root, followlinks=False):
                        dirs[:] = [name for name in dirs if not (Path(directory) / name).is_symlink()]
                        for name in files:
                            path = Path(directory) / name
                            if path.suffix.lower() not in allowed or path.is_symlink():
                                continue
                            if root.name == "system" and (path.suffix.lower() not in {".service", ".timer"} or not name.startswith(("moa-", "kiwoom-"))):
                                continue
                            try:
                                stat = path.stat()
                                if not path.is_file():
                                    continue
                                relative = path.relative_to(root).as_posix()
                                items.append({
                                    "name": label + "/" + relative,
                                    "modified_at": datetime.datetime.fromtimestamp(stat.st_mtime, datetime.timezone.utc).isoformat(),
                                    "_mtime": stat.st_mtime,
                                })
                            except OSError:
                                continue
                items.sort(key=lambda item: item["_mtime"], reverse=True)
                for item in items:
                    item.pop("_mtime", None)
                highlights = [
                    {"description": "예산 입력 시 천 단위 콤마 표시·편집", "modified_at": "2026-10-06T02:58:21+00:00"},
                    {"description": "매수 목록에 현재 수익률 배지 표시", "modified_at": "2026-10-06T03:57:08+00:00"},
                    {"description": "매도 목록에 손익 금액 표시", "modified_at": "2026-10-07T01:18:16+00:00"},
                    {"description": "실제매매 수익률 기간 선택 버튼과 당일 선택 추가", "modified_at": "2026-10-06T08:04:13+00:00"},
                    {"description": "수익률 계산에 확인된 수수료·세금 반영", "modified_at": "2026-10-06T05:19:02+00:00"},
                    {"description": "자동 거래비용 수집기 추가", "modified_at": "2026-10-07T07:32:23+00:00"},
                    {"description": "코드·DB 백업 및 비용 수집 서비스·타이머 구성", "modified_at": "2026-10-07T07:32:23+00:00"},
                ]
                change_log_path = app.root / "change-history.json"
                recorded_changes = []
                try:
                    change_log = json.loads(change_log_path.read_text())
                    candidates = change_log.get("items", []) if isinstance(change_log, dict) else []
                    if isinstance(candidates, list):
                        for entry in candidates:
                            if not isinstance(entry, dict):
                                continue
                            description = entry.get("description")
                            name = entry.get("name")
                            modified_at = entry.get("modified_at")
                            if not all(isinstance(value, str) and value.strip() for value in (description, name, modified_at)):
                                continue
                            datetime.datetime.fromisoformat(modified_at)
                            recorded_changes.append({"description": description, "modified_at": modified_at, "name": name})
                except (OSError, ValueError, TypeError):
                    pass
                highlights.extend({"description": item["description"], "modified_at": item["modified_at"]} for item in recorded_changes)
                annotated_files = {(item["name"], item["modified_at"]) for item in recorded_changes}
                kst = datetime.timezone(datetime.timedelta(hours=9))
                today_kst = datetime.datetime.now(kst).date()
                highlights.extend(
                    {"description": "오늘 수정 파일 · " + item["name"], "modified_at": item["modified_at"]}
                    for item in items
                    if datetime.datetime.fromisoformat(item["modified_at"]).astimezone(kst).date() == today_kst
                    and (item["name"], item["modified_at"]) not in annotated_files
                )
                highlights.sort(key=lambda item: item["modified_at"], reverse=True)
                self.respond(200, json.dumps({"highlights": highlights, "items": items[:100]}), "application/json")

            def do_GET(self):
                parsed = urlsplit(self.path)
                path = parsed.path
                query = parse_qs(parsed.query)
                if path == "/login":
                    message = '<p role="status">회원가입이 완료됐습니다. 로그인해 주세요.</p>' if query.get("registered") == ["1"] else ""
                    if query.get("photo") == ["failed"]:
                        message += '<p role="alert">사진 저장에 실패했습니다. 로그인 후 회원정보에서 다시 등록해 주세요.</p>'
                    return self.respond(200, LOGIN.replace("<h1>키움 자동매매</h1>", "<h1>키움 자동매매</h1>" + message))
                if path in ("/signup", "/activate"):
                    return self.respond(200, SIGNUP)
                user = self.user()
                if path == "/" and ("code" in query or "error" in query or "state" in query):
                    if not user:
                        return self.redirect("/login")
                    codes, states = query.get("code", []), query.get("state", [])
                    if query.get("error") or len(codes) != 1 or len(states) != 1 or len(codes[0]) > 1024 or not re.fullmatch(r"[A-Za-z0-9_-]{43}", states[0]):
                        return self.redirect("/account?kakao=failed")
                    status_code, response_body = self.proxy(user, {"action": "exchange", "code": codes[0], "state": states[0]}, capture=True)
                    try:
                        result = json.loads(response_body)
                    except (json.JSONDecodeError, UnicodeDecodeError):
                        result = {}
                    connected = status_code == 200 and isinstance(result, dict) and result.get("connected") is True
                    return self.redirect("/account?kakao=connected" if connected else "/account?kakao=failed")
                if path in ("/admin/users", "/admin/users/list", "/admin/users/job"):
                    if not user:
                        return self.respond(401, LOGIN)
                    if user.get("tenant_id") != "owner":
                        return self.respond(403, json.dumps({"error": "forbidden"}), "application/json")
                    if path == "/admin/users":
                        return self.respond(200, admin_page())
                    try:
                        if path == "/admin/users/list":
                            code, result = provisioning_request("GET", "/users")
                        else:
                            job_id = query.get("id", [""])[0]
                            if not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", job_id):
                                return self.respond(400, json.dumps({"error": "invalid_request"}), "application/json")
                            code, result = provisioning_request("GET", "/jobs/" + job_id)
                        return self.respond(code, json.dumps(result), "application/json")
                    except (OSError, ValueError, http.client.HTTPException):
                        return self.respond(503, json.dumps({"error": "provisioning_unavailable"}), "application/json")
                if path == "/change-password":
                    return self.account(user) if user else self.respond(401, LOGIN)
                if path == "/account/kakao/status":
                    return self.proxy(user, {"action": "status"}) if user else self.respond(401, "Login required")
                if path == "/account":
                    if not user:
                        return self.respond(401, LOGIN)
                    result = query.get("kakao", [""])[0]
                    notice = {
                        "connected": "카카오톡 연결됨. 이제 테스트 메시지를 보낼 수 있습니다.",
                        "failed": "카카오톡 연결을 완료하지 못했습니다. 로그인·메시지 동의와 앱 Redirect URI를 확인한 뒤 다시 연결해 주세요.",
                    }.get(result, "")
                    return self.account(user, notice)
                if path == "/account/photo":
                    if not user:
                        return self.respond(401, "Login required")
                    try:
                        with self.photo_file(user).open("rb") as photo:
                            data = photo.read(5242881)
                        kind = image_type(data)
                        return self.respond(200, data, kind) if kind else self.respond(404, "Not found")
                    except OSError:
                        return self.respond(404, "Not found")
                if path == "/v1/server/status":
                    if not user:
                        return self.respond(401, json.dumps({"error": "login_required"}), "application/json")
                    if user.get("tenant_id") != "owner":
                        return self.respond(403, json.dumps({"error": "forbidden"}), "application/json")
                    try:
                        return self.respond(200, json.dumps(server_resource_status()), "application/json")
                    except (OSError, ValueError, IndexError, ZeroDivisionError):
                        return self.respond(503, json.dumps({"error": "server_status_unavailable"}), "application/json")
                if path == "/v1/backup/status":
                    if not user:
                        return self.respond(401, json.dumps({"error": "login_required"}), "application/json")
                    return self.backup_status(app.tenant_for(user) or {})
                if path == "/v1/backup/changes":
                    if not user:
                        return self.respond(401, json.dumps({"error": "login_required"}), "application/json")
                    tenant = dict(app.tenant_for(user) or {})
                    tenant["tenant_id"] = user.get("tenant_id")
                    return self.change_history(tenant)
                if path == "/v1/order-cleanup/history":
                    if not user:
                        return self.respond(401, json.dumps({"error": "login_required"}), "application/json")
                    if user.get("tenant_id") != "owner":
                        return self.respond(403, json.dumps({"error": "forbidden"}), "application/json")
                    return self.order_cleanup_history()
                if path.startswith("/v1/"):
                    if not user:
                        return self.respond(401, json.dumps({"error": "login_required"}), "application/json")
                    return self.proxy(user)
                # Lotto archive routes
                if path == "/lotto" or path.startswith("/lotto/"):
                    if not user:
                        return self.redirect("/login")
                    if user.get("tenant_id") != "owner":
                        return self.respond(403, "Forbidden")
                    if path == "/lotto":
                        return self.redirect("/lotto/")
                    assets = {
                        "/lotto/": ("index.html", "text/html; charset=utf-8"),
                        "/lotto/style.css": ("style.css", "text/css; charset=utf-8"),
                        "/lotto/pick.html": ("pick.html", "text/html; charset=utf-8"),
                        "/lotto/pick.js": ("pick.js", "text/javascript; charset=utf-8"),
                        "/lotto/app.js": ("app.js", "text/javascript; charset=utf-8"),
                        "/lotto/result.txt": ("result.txt", "text/plain; charset=utf-8"),
                    }
                    asset = assets.get(path)
                    if not asset:
                        return self.respond(404, "Not found")
                    filename, kind = asset
                    try:
                        body = (Path("/opt/kiwoom/dashboard-source/dist") / "lotto-release-5e3f8793085b4789aa25fd44b7a3041f" / filename).read_bytes()
                    except OSError:
                        return self.respond(503, "Lotto archive unavailable")
                    return self.respond(200, body, kind)
                if path not in ("/", "/index.html", "/stock-list.js"):
                    return self.respond(404, "Not found")
                if not user:
                    return self.respond(200 if path == "/" else 401, LOGIN)
                tenant = app.tenant_for(user)
                if not tenant:
                    return self.respond(503, "Tenant unavailable")
                filename = "stock-list.js" if path == "/stock-list.js" else "index.html"
                try:
                    content = (Path(tenant["dashboard_root"]) / filename).read_text()
                    if filename == "index.html":
                        legacy_origin = tenant.get("legacy_dashboard_origin")
                        if legacy_origin:
                            content = content.replace(legacy_origin, app.origin)
                        content, count = re.subn(r"(\bTOKEN\s*=\s*)['\"][^'\"]*['\"]", r"\1''", content)
                        if count != 1 or Path(tenant["backend_token_file"]).read_text().strip() in content:
                            return self.respond(500, "Dashboard configuration error")
                        script = tenant.get("extra_script_file")
                        if script and Path(script).is_file():
                            content = content.replace("</body>", "<script>" + Path(script).read_text() + "</script></body>")
                        if user.get("tenant_id") == "owner":
                            content = content.replace("</body>", settings_script() + "</body>")

                        profile_script = "<script>(()=>{const img=document.querySelector('img.ericgolf-logo, .logo img');if(!img)return;img.style.cursor='pointer';img.title='회원정보 수정';img.tabIndex=0;img.setAttribute('role','link');img.setAttribute('aria-label','회원정보 수정');img.onclick=()=>location.assign('/account');img.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();location.assign('/account')}};" + ("img.src='/account/photo';" if self.photo_file(user).is_file() else "") + "})();</script>"
                        content = content.replace("</body>", profile_script + "</body>")
                        footer = '''<style>
.gateway-footer{width:min(calc(100% - 32px),760px);margin:18px auto 34px;padding:14px;display:grid;grid-template-columns:repeat(4,minmax(0,1fr));align-items:start;gap:10px;border:1px solid #dce8e5;border-radius:18px;background:#fff;box-shadow:0 12px 35px #18304712;color:#526a76;font:13px/1.4 system-ui,-apple-system,"Apple SD Gothic Neo","Noto Sans KR",sans-serif}
.gateway-footer>a,.gateway-footer>form>button{min-width:0;min-height:46px;display:flex;align-items:center;justify-content:center;padding:10px 12px;border:1px solid #d5e2de;border-radius:11px;background:#f8fbfa;color:#315a59;font:inherit;font-weight:700;text-align:center;text-decoration:none;cursor:pointer;transition:background .15s,border-color .15s,transform .15s}
.gateway-footer>a:hover,.gateway-footer>form>button:hover{border-color:#8fc2b3;background:#eff8f4;transform:translateY(-1px)}
.gateway-footer>a:focus-visible,.gateway-footer>form>button:focus-visible{outline:3px solid #8fc2b388;outline-offset:2px}
.gateway-footer>form{display:contents}
.gateway-footer>form>span{display:flex;min-width:0;width:100%;flex-direction:column;align-items:stretch!important;margin:0!important;vertical-align:initial!important}
.gateway-footer #trading-control{width:100%!important;min-height:46px;margin:0!important;padding:10px 12px!important;border-radius:11px!important;font:inherit!important;font-weight:700!important}
.gateway-footer #trading-control-scope{max-width:none!important;margin:6px 2px 0!important;font-size:10px!important;line-height:1.45!important;text-align:center!important}
.gateway-footer>form>div[role=status]{grid-column:1/-1;margin:2px 4px 0!important;text-align:center}
.gateway-footer .creator-credit{grid-column:1/-1;text-align:center}
@media(max-width:620px){.gateway-footer{width:calc(100% - 28px);margin:14px auto 26px;padding:12px;grid-template-columns:repeat(2,minmax(0,1fr));gap:9px;border-radius:16px}.gateway-footer>a,.gateway-footer>form>button,.gateway-footer #trading-control{min-height:44px;padding:9px 7px!important;font-size:13px!important}.gateway-footer #trading-control-scope{font-size:9px!important}}
</style><div class="gateway-footer"><a href="/account">회원정보 수정</a><a href="/account#password">비밀번호 변경</a><form action="/logout" method="post"><button type="submit">로그아웃</button></form></div>'''
                        content = content.replace("</body>", footer + "</body>")
                    self.respond(200, content, "text/javascript; charset=utf-8" if filename.endswith(".js") else "text/html; charset=utf-8")
                except OSError:
                    self.respond(503, "Tenant dashboard unavailable")

            def do_POST(self):
                path = urlsplit(self.path).path
                if path == "/v1/notifications/kakao":
                    user = self.user()
                    if not user:
                        return self.respond(401, json.dumps({"error": "login_required"}), "application/json")
                    if self.headers.get("Origin") != app.origin:
                        return self.respond(403, "Forbidden")
                    try:
                        payload = json.loads(self.body())
                    except (ValueError, UnicodeDecodeError):
                        return self.respond(400, json.dumps({"error": "invalid_request"}), "application/json")
                    if not isinstance(payload, dict):
                        return self.respond(403, json.dumps({"error": "forbidden"}), "application/json")
                    action = payload.get("action", "status")
                    if action == "login_notice":
                        return self.respond(403, json.dumps({"error": "forbidden"}), "application/json")
                    if action not in {"status", "setup", "authorize", "disconnect", "test"}:
                        tenant = app.tenant_for(user) or {}
                        if not (app.read_only_dashboard or tenant.get("read_only_dashboard", False)):
                            return self.respond(403, json.dumps({"error": "forbidden"}), "application/json")
                    return self.proxy(user, kakao_payload=payload)
                if path.startswith("/v1/"):
                    user = self.user()
                    if not user:
                        return self.respond(401, json.dumps({"error": "login_required"}), "application/json")
                    return self.proxy(user)
                if path not in ("/login", "/signup", "/activate", "/logout", "/change-password", "/account/credentials", "/account/photo", "/account/kakao", "/admin/users/invite"):
                    return self.respond(404, "Not found")
                origin = self.headers.get("Origin")
                if origin not in (None, "null", app.origin):
                    return self.respond(403, "Forbidden")
                if self.headers.get("Host", "").lower() != urlsplit(app.origin).netloc.lower():
                    return self.respond(403, "Forbidden")
                if path == "/account/photo":
                    user = self.user()
                    if not user:
                        return self.respond(401, "Login required")
                    supplied_csrf = self.headers.get("X-Moa-CSRF", "")
                    cookie_csrf = self.csrf_cookie()
                    if not (re.fullmatch(r"[A-Za-z0-9_-]{43}", supplied_csrf) and re.fullmatch(r"[A-Za-z0-9_-]{43}", cookie_csrf) and hmac.compare_digest(supplied_csrf, cookie_csrf)):
                        return self.respond(403, "Forbidden")
                    try:
                        data = self.body(5242880)
                        kind = image_type(data)
                        if not kind or kind != self.headers.get("Content-Type"):
                            return self.respond(400, "Invalid image")
                        self.save_photo(user, data)
                        return self.respond(204)
                    except (OSError, ValueError):
                        return self.respond(400, "Invalid image")
                try:
                    data, signup_photo = self.form(path)
                    supplied_csrf = data.get("_csrf", [""])[0]
                    cookie_csrf = self.csrf_cookie()
                    valid_csrf = (
                        bool(re.fullmatch(r"[A-Za-z0-9_-]{43}", supplied_csrf))
                        and bool(re.fullmatch(r"[A-Za-z0-9_-]{43}", cookie_csrf))
                        and hmac.compare_digest(supplied_csrf, cookie_csrf)
                    )
                except (UnicodeError, ValueError):
                    return self.respond(400, "Invalid request")
                if not valid_csrf:
                    return self.respond(403, "Forbidden")
                if path == "/admin/users/invite":
                    user = self.user()
                    if not user or user.get("tenant_id") != "owner":
                        return self.respond(403, json.dumps({"message": "관리자 계정으로 로그인해 주세요."}), "application/json")
                    if not app.auth.verify_session_password(self.token(), data.get("password", [""])[0]):
                        return self.respond(401, json.dumps({"message": "현재 관리자 로그인 비밀번호를 확인해 주세요."}), "application/json")
                    payload = {name: data.get(name, [""])[0] for name in ("action", "request_id", "tenant_id")}
                    try:
                        code, result = provisioning_request("POST", "/invite", payload)
                        return self.respond(code, json.dumps(result), "application/json")
                    except (OSError, ValueError, http.client.HTTPException):
                        return self.respond(503, json.dumps({"message": "초대 서비스를 연결하지 못했습니다. 잠시 후 다시 시도해 주세요."}), "application/json")
                if path == "/account/kakao":
                    user = self.user()
                    if not user:
                        return self.respond(401, "Login required")
                    action = data.get("action", [""])[0]
                    if action not in ("setup", "authorize", "disconnect", "test"):
                        return self.respond(400, "Unsupported Kakao action")
                    if action in ("setup", "disconnect") and not app.auth.verify_session_password(self.token(), data.get("password", [""])[0]):
                        return self.respond(401, json.dumps({"error": "password_required"}), "application/json")
                    payload = {"action": action}
                    if action == "setup":
                        payload.update(client_id=data.get("client_id", [""])[0], client_secret=data.get("client_secret", [""])[0])
                    return self.proxy(user, payload)
                if path == "/account/credentials":
                    user = self.user()
                    if not user:
                        return self.respond(401, LOGIN)
                    if not app.auth.verify_session_password(self.token(), data.get("password", [""])[0]):
                        return self.account(user, "현재 로그인 비밀번호를 확인해 주세요.")
                    tenant = app.tenant_for(user) or {}
                    kind = data.get("kind", [""])[0]
                    key = "real_credentials_file" if kind == "kiwoom-real" else "upbit_credentials_file" if kind == "upbit" else None
                    if not key or not tenant.get(key):
                        return self.respond(400, "Unsupported credential type")
                    try:
                        with app.lock:
                            if kind == "kiwoom-real":
                                with stopped_trading(tenant.get("auto_trading_state_file")) as stopped:
                                    if not stopped:
                                        return self.account(user, "자동매매가 실행 중이거나 미처리 주문이 있어 키움 연결정보를 변경할 수 없습니다.")
                                    save_credentials(Path(tenant[key]), kind, data.get("key", [""])[0], data.get("secret", [""])[0], read_gid=tenant.get("credential_read_gid"))
                            else:
                                save_credentials(Path(tenant[key]), kind, data.get("key", [""])[0], data.get("secret", [""])[0], read_gid=tenant.get("credential_read_gid"))
                    except (OSError, ValueError):
                        return self.account(user, "연결정보를 저장하지 못했습니다. 값을 확인해 주세요.")
                    return self.respond(303, extra={"Location": "/account"})
                if path == "/logout":
                    app.auth.logout(self.token())
                    return self.respond(303, extra={"Location": "/", "Set-Cookie": "moa_shared_session=; Path=/; Max-Age=0; Secure; HttpOnly; SameSite=Lax"})
                if path == "/change-password":
                    user = self.user()
                    if not user:
                        return self.respond(401, LOGIN)
                    if data.get("new_password", [""])[0] != data.get("confirm_password", [""])[0]:
                        return self.account(user, "새 비밀번호와 확인 값이 일치하지 않습니다.", 400)
                    try:
                        changed = app.auth.change_password(self.token(), data.get("current_password", [""])[0], data.get("new_password", [""])[0])
                    except (UnicodeError, ValueError):
                        return self.respond(400, "Invalid request")
                    if not changed:
                        return self.account(user, "현재 비밀번호 또는 새 비밀번호를 확인해 주세요.", 401)
                    return self.respond(303, extra={"Location": "/login", "Set-Cookie": "moa_shared_session=; Path=/; Max-Age=0; Secure; HttpOnly; SameSite=Lax"})
                try:
                    username = data.get("username", [""])[0]
                    password = data.get("password", [""])[0]
                except (UnicodeError, ValueError):
                    return self.respond(400, "Invalid request")
                with app.lock:
                    now = time.time()
                    app.failures = {k: v for k, v in app.failures.items() if now - v[0] < 300}
                    key = ("signup" if path in ("/signup", "/activate") else username, self.client_address[0])
                    if app.failures.get(key, (0, 0))[1] >= 10:
                        return self.respond(429, "잠시 후 다시 시도해 주세요.")
                if path in ("/signup", "/activate"):
                    if password != data.get("confirm_password", [""])[0]:
                        return self.respond(400, SIGNUP.replace("<h1>회원가입</h1>", "<h1>회원가입</h1><p role='alert'>비밀번호 확인 값이 일치하지 않습니다.</p>"))
                    if app.auth.activate(username, data.get("invite", [""])[0], password):
                        location = "/login?registered=1"
                        if signup_photo:
                            try:
                                with app.auth.connect() as db:
                                    row = db.execute("SELECT tenant_id FROM users WHERE username=? AND enabled=1", (username,)).fetchone()
                                if not row:
                                    raise OSError("activated tenant missing")
                                self.save_photo({"tenant_id": row[0]}, signup_photo)
                            except OSError:
                                location += "&photo=failed"
                        return self.respond(303, extra={"Location": location})
                else:
                    token = app.auth.login(username, password)
                    if token:
                        app.notify_owner_login(username)
                        return self.respond(303, extra={"Location": "/", "Set-Cookie": "moa_shared_session=" + token + "; Path=/; Max-Age=604800; Secure; HttpOnly; SameSite=Lax"})
                with app.lock:
                    when, count = app.failures.get(key, (now, 0))
                    app.failures[key] = (when, count + 1)
                self.respond(401, SIGNUP.replace("<h1>회원가입</h1>", "<h1>회원가입</h1><p role='alert'>초대 정보 또는 비밀번호를 확인해 주세요.</p>") if path in ("/signup", "/activate") else LOGIN)

        return Handler

    def serve(self):
        ThreadingHTTPServer(("127.0.0.1", self.port), self.handler()).serve_forever()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    SharedGateway(parser.parse_args().root).serve()
