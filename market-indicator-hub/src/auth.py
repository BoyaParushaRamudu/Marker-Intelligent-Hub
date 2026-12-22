from datetime import datetime, timezone
import hashlib
import secrets
from storage import get_connection


def _hash_password(password: str, salt: str = None) -> tuple[str, str]:
  if not salt:
    salt = secrets.token_hex(16)
  pwd_hash = hashlib.pbkdf2_hmac(
      "sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000
  ).hex()
  return f"{salt}${pwd_hash}", salt


def verify_password(password: str, stored_hash: str) -> bool:
  salt, _ = stored_hash.split("$", 1)
  computed, _ = _hash_password(password, salt)
  return secrets.compare_digest(computed, stored_hash)


def init_auth_tables():
  conn = get_connection()
  conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            username TEXT PRIMARY KEY,
            full_name TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'analyst',   -- 'admin' or 'analyst'
            password_hash TEXT NOT NULL,
            created_at_utc TEXT NOT NULL
        )
    """)
  conn.execute("""
        CREATE TABLE IF NOT EXISTS audit_logs (
            log_id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp_utc TEXT NOT NULL,
            username TEXT NOT NULL,
            action TEXT NOT NULL,
            details TEXT
        )
    """)
  conn.commit()
  conn.close()

  # Create a default admin account if none exists
  create_user(
      "admin", "System Administrator", "admin123", role="admin", silent=True
  )


def create_user(
    username: str,
    full_name: str,
    password: str,
    role: str = "analyst",
    silent: bool = False,
) -> tuple[bool, str]:
  username = username.strip().lower()
  if not username or not password:
    return False, "Username and password are required."

  pwd_hash, _ = _hash_password(password)
  now_utc = datetime.now(timezone.utc).isoformat()
  conn = get_connection()
  try:
    conn.execute(
        """
            INSERT INTO users (username, full_name, role, password_hash, created_at_utc)
            VALUES (?, ?, ?, ?, ?)
            """,
        (username, full_name.strip() or username, role, pwd_hash, now_utc),
    )
    conn.commit()
    if not silent:
      log_action(username, "USER_REGISTER", f"Registered with role={role}")
    return True, "Account created successfully! You can now log in."
  except Exception:
    return False, "Username already exists."
  finally:
    conn.close()


def authenticate(username: str, password: str) -> dict | None:
  conn = get_connection()
  row = conn.execute(
      "SELECT * FROM users WHERE username = ?", (username.strip().lower(),)
  ).fetchone()
  conn.close()
  if row and verify_password(password, row["password_hash"]):
    log_action(row["username"], "LOGIN", f"Role={row['role']}")
    return dict(row)
  return None


def log_action(username: str, action: str, details: str = ""):
  conn = get_connection()
  now_utc = datetime.now(timezone.utc).isoformat()
  conn.execute(
      "INSERT INTO audit_logs (timestamp_utc, username, action, details) VALUES (?, ?, ?, ?)",
      (now_utc, username, action, details),
  )
  conn.commit()
  conn.close()