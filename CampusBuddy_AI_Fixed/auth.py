import base64
import hashlib
import hmac
import os
import re
import secrets
import smtplib
import sqlite3
import time
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import urlencode

import requests

try:
    import bcrypt
except ImportError:
    bcrypt = None

DB_PATH = Path(__file__).resolve().parent / "campusbuddy.db"
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
OTP_TTL_SECONDS = 15 * 60
REMEMBER_ME_TTL_SECONDS = 30 * 24 * 60 * 60
OAUTH_STATE_TTL_SECONDS = 10 * 60


def _get_conn(db_path=None):
    conn = sqlite3.connect(str(db_path or DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


def init_db(db_path=None):
    """Initialize SQLite tables for users, persistent sessions, and OAuth state."""
    with _get_conn(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                full_name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT,
                avatar_url TEXT DEFAULT '',
                provider TEXT NOT NULL DEFAULT 'email',
                is_verified INTEGER NOT NULL DEFAULT 0,
                verification_code TEXT DEFAULT '',
                verification_expires_at INTEGER DEFAULT 0,
                reset_code TEXT DEFAULT '',
                reset_expires_at INTEGER DEFAULT 0,
                created_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                expires_at INTEGER NOT NULL,
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS oauth_states (
                state TEXT PRIMARY KEY,
                provider TEXT NOT NULL,
                expires_at INTEGER NOT NULL
            );
            """
        )


def normalize_email(email):
    return (email or "").strip().lower()


def validate_email(email):
    return bool(EMAIL_RE.match(normalize_email(email)))


def evaluate_password_strength(password):
    """Return (score_0_to_4, label, rule_flags) for live strength UI & validation."""
    pw = password or ""
    rules = {
        "min_length": len(pw) >= 8,
        "has_upper": any(ch.isupper() for ch in pw),
        "has_number": any(ch.isdigit() for ch in pw),
        "has_special": any(not ch.isalnum() for ch in pw),
    }
    required_ok = rules["min_length"] and rules["has_upper"] and rules["has_number"]
    if not pw:
        return 0, "Enter a password", rules
    score = sum(
        [
            rules["min_length"],
            rules["has_upper"],
            rules["has_number"],
            rules["has_special"] or len(pw) >= 12,
        ]
    )
    if not required_ok:
        label = "Weak" if score <= 1 else "Fair"
        return min(score, 2), label, rules
    if score >= 4:
        return 4, "Strong", rules
    return 3, "Good", rules


def password_meets_requirements(password):
    _, _, rules = evaluate_password_strength(password)
    return rules["min_length"] and rules["has_upper"] and rules["has_number"]


def hash_password(password):
    """Hash password with bcrypt when available, else PBKDF2-HMAC-SHA256."""
    if bcrypt is not None:
        return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
    salt = base64.b64encode(secrets.token_bytes(16)).decode("ascii")
    iterations = 600_000
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("ascii"), iterations)
    digest_b64 = base64.b64encode(digest).decode("ascii")
    return f"pbkdf2_sha256${iterations}${salt}${digest_b64}"


def verify_password(password, stored_hash):
    """Verify password against a bcrypt or PBKDF2-HMAC-SHA256 hash."""
    if not password or not stored_hash:
        return False
    if stored_hash.startswith("$2"):
        if bcrypt is None:
            return False
        return bcrypt.checkpw(password.encode("utf-8"), stored_hash.encode("utf-8"))
    if stored_hash.startswith("pbkdf2_sha256$"):
        try:
            _, iter_str, salt, expected_b64 = stored_hash.split("$", 3)
            digest = hashlib.pbkdf2_hmac(
                "sha256",
                password.encode("utf-8"),
                salt.encode("ascii"),
                int(iter_str),
            )
            actual_b64 = base64.b64encode(digest).decode("ascii")
            return hmac.compare_digest(actual_b64, expected_b64)
        except Exception:
            return False
    return False


def _generate_otp():
    return f"{secrets.randbelow(900000) + 100000}"


def send_otp_email(recipient_email, subject, body_text, read_setting):
    """Send verification/reset email if SMTP settings exist; return (sent, info)."""
    host = read_setting("SMTP_HOST")
    port = read_setting("SMTP_PORT") or "587"
    user = read_setting("SMTP_USER")
    password = read_setting("SMTP_PASSWORD")
    sender = read_setting("SMTP_FROM") or user

    if not (host and user and password and sender):
        return False, "SMTP not configured"

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = recipient_email
    msg.set_content(body_text)

    try:
        with smtplib.SMTP(host, int(port), timeout=10) as server:
            server.starttls()
            server.login(user, password)
            server.send_message(msg)
        return True, "Email sent"
    except Exception as exc:
        return False, str(exc)


def _row_to_user(row):
    if row is None:
        return None
    return {
        "id": row["id"],
        "full_name": row["full_name"],
        "email": row["email"],
        "avatar_url": row["avatar_url"] or "",
        "provider": row["provider"],
        "is_verified": bool(row["is_verified"]),
    }


def get_user_by_email(email, db_path=None):
    init_db(db_path)
    norm = normalize_email(email)
    with _get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM users WHERE email = ?", (norm,)).fetchone()
    return _row_to_user(row)


def create_user(full_name, email, password, confirm_password, read_setting, db_path=None):
    """Validate and register a new email/password account with OTP verification."""
    init_db(db_path)
    name = (full_name or "").strip()
    norm_email = normalize_email(email)

    if len(name) < 2:
        return False, "Please enter your full name (at least 2 characters).", None
    if not validate_email(norm_email):
        return False, "Please enter a valid email address.", None
    if not password_meets_requirements(password):
        return (
            False,
            "Password must be at least 8 characters and include at least 1 uppercase letter and 1 number.",
            None,
        )
    if password != confirm_password:
        return False, "Passwords do not match.", None

    pw_hash = hash_password(password)
    otp = _generate_otp()
    now = int(time.time())
    expires_at = now + OTP_TTL_SECONDS

    try:
        with _get_conn(db_path) as conn:
            conn.execute(
                """
                INSERT INTO users (
                    full_name, email, password_hash, provider,
                    is_verified, verification_code, verification_expires_at, created_at
                ) VALUES (?, ?, ?, 'email', 0, ?, ?, ?)
                """,
                (name, norm_email, pw_hash, otp, expires_at, now),
            )
    except sqlite3.IntegrityError:
        return (
            False,
            "An account with this email already exists. Please sign in or reset your password.",
            None,
        )

    sent, _ = send_otp_email(
        norm_email,
        "CampusBuddy AI — Verify your email",
        f"Hi {name},\n\nYour CampusBuddy AI verification code is: {otp}\n\nThis code expires in 15 minutes.",
        read_setting,
    )
    if sent:
        return True, f"We sent a 6-digit verification code to {norm_email}.", None
    return (
        True,
        f"Account created for {norm_email}. Enter the 6-digit verification code below to activate your account.",
        otp,
    )


def verify_email_otp(email, code, db_path=None):
    init_db(db_path)
    norm_email = normalize_email(email)
    clean_code = (code or "").strip()
    if not clean_code:
        return False, "Please enter the 6-digit verification code.", None

    with _get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM users WHERE email = ?", (norm_email,)).fetchone()
        if row is None:
            return False, "No account found for that email.", None
        if row["is_verified"]:
            return True, "Email is already verified.", _row_to_user(row)
        if int(time.time()) > int(row["verification_expires_at"] or 0):
            return False, "Verification code expired. Please request a new code.", None
        if not hmac.compare_digest(clean_code, row["verification_code"] or ""):
            return False, "Invalid verification code. Please check and try again.", None

        conn.execute(
            """
            UPDATE users
            SET is_verified = 1, verification_code = '', verification_expires_at = 0
            WHERE id = ?
            """,
            (row["id"],),
        )
        updated = conn.execute("SELECT * FROM users WHERE id = ?", (row["id"],)).fetchone()
    return True, "Email verified! Welcome to CampusBuddy AI.", _row_to_user(updated)


def resend_verification_otp(email, read_setting, db_path=None):
    init_db(db_path)
    norm_email = normalize_email(email)
    otp = _generate_otp()
    expires_at = int(time.time()) + OTP_TTL_SECONDS

    with _get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM users WHERE email = ?", (norm_email,)).fetchone()
        if row is None:
            return False, "No account found for that email.", None
        conn.execute(
            "UPDATE users SET verification_code = ?, verification_expires_at = ? WHERE id = ?",
            (otp, expires_at, row["id"]),
        )

    sent, _ = send_otp_email(
        norm_email,
        "CampusBuddy AI — New verification code",
        f"Your new CampusBuddy AI verification code is: {otp}\n\nThis code expires in 15 minutes.",
        read_setting,
    )
    if sent:
        return True, f"A new verification code was sent to {norm_email}.", None
    return True, "Generated a new verification code.", otp


def authenticate_user(email, password, db_path=None):
    """Authenticate email/password user; returns (status, message, user_dict)."""
    init_db(db_path)
    norm_email = normalize_email(email)
    if not validate_email(norm_email):
        return "error", "Please enter a valid email address.", None
    if not password:
        return "error", "Please enter your password.", None

    with _get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM users WHERE email = ?", (norm_email,)).fetchone()

    if row is None:
        return "error", "Invalid email or password.", None
    if not row["password_hash"]:
        return (
            "error",
            f"This email is registered with {row['provider'].title()}. Please use Continue with {row['provider'].title()}.",
            None,
        )
    if not verify_password(password, row["password_hash"]):
        return "error", "Invalid email or password.", None
    if not row["is_verified"]:
        return "unverified", "Please verify your email address before signing in.", _row_to_user(row)
    return "ok", "Signed in successfully.", _row_to_user(row)


def request_password_reset(email, read_setting, db_path=None):
    init_db(db_path)
    norm_email = normalize_email(email)
    if not validate_email(norm_email):
        return False, "Please enter a valid email address.", None

    with _get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM users WHERE email = ?", (norm_email,)).fetchone()
        if row is None:
            return True, "If an account exists for that email, a reset code has been generated.", None
        otp = _generate_otp()
        expires_at = int(time.time()) + OTP_TTL_SECONDS
        conn.execute(
            "UPDATE users SET reset_code = ?, reset_expires_at = ? WHERE id = ?",
            (otp, expires_at, row["id"]),
        )

    sent, _ = send_otp_email(
        norm_email,
        "CampusBuddy AI — Password reset code",
        f"Your password reset code is: {otp}\n\nThis code expires in 15 minutes.",
        read_setting,
    )
    if sent:
        return True, f"Password reset code sent to {norm_email}.", None
    return True, "Password reset code generated. Enter it below to choose a new password.", otp


def reset_password_with_otp(email, code, new_password, confirm_password, db_path=None):
    init_db(db_path)
    norm_email = normalize_email(email)
    clean_code = (code or "").strip()

    if not password_meets_requirements(new_password):
        return (
            False,
            "New password must be at least 8 characters with at least 1 uppercase letter and 1 number.",
        )
    if new_password != confirm_password:
        return False, "Passwords do not match."

    with _get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM users WHERE email = ?", (norm_email,)).fetchone()
        if row is None or not row["reset_code"]:
            return False, "Invalid or expired reset code."
        if int(time.time()) > int(row["reset_expires_at"] or 0):
            return False, "Reset code has expired. Please request a new one."
        if not hmac.compare_digest(clean_code, row["reset_code"]):
            return False, "Invalid reset code."

        conn.execute(
            """
            UPDATE users
            SET password_hash = ?, is_verified = 1, reset_code = '', reset_expires_at = 0
            WHERE id = ?
            """,
            (hash_password(new_password), row["id"]),
        )
    return True, "Password updated! You can now sign in with your new password."


def _hash_token(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_remember_session(user_id, db_path=None):
    init_db(db_path)
    raw_token = secrets.token_urlsafe(32)
    expires_at = int(time.time()) + REMEMBER_ME_TTL_SECONDS
    with _get_conn(db_path) as conn:
        conn.execute(
            "INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
            (_hash_token(raw_token), user_id, expires_at),
        )
    return raw_token


def get_user_by_session_token(raw_token, db_path=None):
    if not raw_token:
        return None
    init_db(db_path)
    now = int(time.time())
    with _get_conn(db_path) as conn:
        row = conn.execute(
            """
            SELECT u.* FROM sessions s
            JOIN users u ON u.id = s.user_id
            WHERE s.token_hash = ? AND s.expires_at > ?
            """,
            (_hash_token(raw_token), now),
        ).fetchone()
    return _row_to_user(row)


def revoke_session_token(raw_token, db_path=None):
    if not raw_token:
        return
    init_db(db_path)
    with _get_conn(db_path) as conn:
        conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_hash_token(raw_token),))


def get_oauth_config(provider, read_setting):
    """Return OAuth client configuration for 'google' or 'github'."""
    app_url = (read_setting("APP_URL") or "http://localhost:8501").rstrip("/")
    if provider == "google":
        client_id = read_setting("GOOGLE_CLIENT_ID")
        client_secret = read_setting("GOOGLE_CLIENT_SECRET")
        return {
            "provider": "google",
            "configured": bool(client_id and client_secret),
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": app_url,
        }
    if provider == "github":
        client_id = read_setting("GITHUB_CLIENT_ID")
        client_secret = read_setting("GITHUB_CLIENT_SECRET")
        return {
            "provider": "github",
            "configured": bool(client_id and client_secret),
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": app_url,
        }
    return {"provider": provider, "configured": False}


def create_oauth_authorization_url(provider, config, db_path=None):
    """Generate and persist CSRF state and return provider OAuth authorization URL."""
    init_db(db_path)
    state = f"{provider}:{secrets.token_urlsafe(24)}"
    expires_at = int(time.time()) + OAUTH_STATE_TTL_SECONDS
    with _get_conn(db_path) as conn:
        conn.execute("DELETE FROM oauth_states WHERE expires_at < ?", (int(time.time()),))
        conn.execute(
            "INSERT INTO oauth_states (state, provider, expires_at) VALUES (?, ?, ?)",
            (state, provider, expires_at),
        )

    if provider == "google":
        params = urlencode(
            {
                "client_id": config["client_id"],
                "redirect_uri": config["redirect_uri"],
                "response_type": "code",
                "scope": "openid email profile",
                "state": state,
                "access_type": "online",
                "prompt": "select_account",
            }
        )
        return f"https://accounts.google.com/o/oauth2/v2/auth?{params}"

    params = urlencode(
        {
            "client_id": config["client_id"],
            "redirect_uri": config["redirect_uri"],
            "scope": "read:user user:email",
            "state": state,
        }
    )
    return f"https://github.com/login/oauth/authorize?{params}"


def verify_and_consume_oauth_state(state, db_path=None):
    if not state:
        return None
    init_db(db_path)
    now = int(time.time())
    with _get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT provider, expires_at FROM oauth_states WHERE state = ?", (state,)
        ).fetchone()
        conn.execute("DELETE FROM oauth_states WHERE state = ?", (state,))
    if row is None or int(row["expires_at"]) < now:
        return None
    return row["provider"]


def upsert_oauth_user(full_name, email, avatar_url, provider, db_path=None):
    init_db(db_path)
    norm_email = normalize_email(email)
    name = (full_name or norm_email.split("@")[0]).strip()
    now = int(time.time())

    with _get_conn(db_path) as conn:
        existing = conn.execute("SELECT * FROM users WHERE email = ?", (norm_email,)).fetchone()
        if existing is None:
            conn.execute(
                """
                INSERT INTO users (
                    full_name, email, password_hash, avatar_url, provider, is_verified, created_at
                ) VALUES (?, ?, '', ?, ?, 1, ?)
                """,
                (name, norm_email, avatar_url or "", provider, now),
            )
        else:
            conn.execute(
                """
                UPDATE users
                SET full_name = COALESCE(NULLIF(?, ''), full_name),
                    avatar_url = COALESCE(NULLIF(?, ''), avatar_url),
                    is_verified = 1
                WHERE id = ?
                """,
                (name, avatar_url or "", existing["id"]),
            )
        row = conn.execute("SELECT * FROM users WHERE email = ?", (norm_email,)).fetchone()
    return _row_to_user(row)


def exchange_oauth_code(provider, code, config, db_path=None):
    """Exchange OAuth authorization code for profile and upsert user."""
    try:
        if provider == "google":
            token_resp = requests.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "client_id": config["client_id"],
                    "client_secret": config["client_secret"],
                    "code": code,
                    "grant_type": "authorization_code",
                    "redirect_uri": config["redirect_uri"],
                },
                timeout=12,
            )
            token_resp.raise_for_status()
            access_token = token_resp.json().get("access_token")
            if not access_token:
                return False, "Google did not return an access token.", None

            info_resp = requests.get(
                "https://www.googleapis.com/oauth2/v2/userinfo",
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=12,
            )
            info_resp.raise_for_status()
            info = info_resp.json()
            email = info.get("email")
            if not email:
                return False, "Google account did not provide an email address.", None
            user = upsert_oauth_user(
                info.get("name") or email.split("@")[0],
                email,
                info.get("picture", ""),
                "google",
                db_path=db_path,
            )
            return True, "Signed in with Google.", user

        if provider == "github":
            token_resp = requests.post(
                "https://github.com/login/oauth/access_token",
                headers={"Accept": "application/json"},
                data={
                    "client_id": config["client_id"],
                    "client_secret": config["client_secret"],
                    "code": code,
                    "redirect_uri": config["redirect_uri"],
                },
                timeout=12,
            )
            token_resp.raise_for_status()
            access_token = token_resp.json().get("access_token")
            if not access_token:
                return False, "GitHub did not return an access token.", None

            headers = {
                "Authorization": f"Bearer {access_token}",
                "Accept": "application/vnd.github+json",
            }
            user_resp = requests.get("https://api.github.com/user", headers=headers, timeout=12)
            user_resp.raise_for_status()
            profile = user_resp.json()
            email = profile.get("email")
            if not email:
                emails_resp = requests.get(
                    "https://api.github.com/user/emails", headers=headers, timeout=12
                )
                if emails_resp.ok:
                    emails = emails_resp.json()
                    primary = next(
                        (e["email"] for e in emails if e.get("primary") and e.get("verified")),
                        None,
                    )
                    fallback = next((e["email"] for e in emails if e.get("verified")), None)
                    email = primary or fallback
            if not email:
                return False, "GitHub account has no verified public/primary email.", None

            user = upsert_oauth_user(
                profile.get("name") or profile.get("login") or email.split("@")[0],
                email,
                profile.get("avatar_url", ""),
                "github",
                db_path=db_path,
            )
            return True, "Signed in with GitHub.", user

        return False, f"Unsupported OAuth provider: {provider}", None
    except requests.RequestException as exc:
        return False, f"OAuth authentication failed: {exc}", None
