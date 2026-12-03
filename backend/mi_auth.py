"""
MI (Master Information) authentication integration.

Verifies user credentials against the MI MSSQL database.
Source view: MI2_AUTHEN.dbo.vw_AUTHEN_user_account (MD5 lowercase hashed passwords).

If MI env vars are NOT set, MI verification is silently skipped.
This makes the feature opt-in per environment.
"""

import hashlib
import logging
import os

from jose import JWTError, jwt

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
# MI single-sign-on (SSO) — the central MI portal issues an HS256 JWT signed
# with a secret shared between MI and this app, and redirects the browser to
# our /sso page with ?token=<JWT>. We verify the signature + expiry and read
# the employee id from the payload. MI's token shape:
#   {user_id, user_name, user_account, emp_id, user_expired, iat, exp}
# ─────────────────────────────────────────────────────────────────────────────

MI_JWT_SECRET = os.getenv("MI_JWT_SECRET", "").strip()
MI_JWT_ALG = "HS256"


def mi_sso_enabled() -> bool:
    """True if the shared MI SSO secret is configured."""
    return bool(MI_JWT_SECRET)


def decode_mi_sso_token(token: str) -> dict | None:
    """Verify an MI SSO JWT and return its payload.

    Returns None on: no secret configured, empty token, bad signature, or
    expired token (jose checks `exp` automatically). Never raises.
    """
    if not MI_JWT_SECRET or not token:
        return None
    try:
        return jwt.decode(token, MI_JWT_SECRET, algorithms=[MI_JWT_ALG])
    except JWTError as exc:
        logger.info("MI SSO token rejected: %s", exc)
        return None


MI_DB_SERVER = os.getenv("MI_DB_SERVER", "").strip()
MI_DB_USER = os.getenv("MI_DB_USER", "").strip()
MI_DB_PASSWORD = os.getenv("MI_DB_PASSWORD", "").strip()
MI_DB_NAME = os.getenv("MI_DB_NAME", "MI2_AUTHEN").strip()
MI_DB_PORT = int(os.getenv("MI_DB_PORT", "1433"))
MI_CONNECT_TIMEOUT = int(os.getenv("MI_CONNECT_TIMEOUT", "5"))


def mi_enabled() -> bool:
    """True if MI integration env vars are configured."""
    return bool(MI_DB_SERVER and MI_DB_USER and MI_DB_PASSWORD)


def _md5_lower(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest().lower()


def verify_mi_credentials(username: str, password: str) -> dict | None:
    """
    Verify username/password against MI2_AUTHEN.dbo.vw_AUTHEN_user_account.

    Returns dict {username, display_name, emp_id} if credentials match an
    ACTIVE MI user (status = 'ACTIVE'), otherwise None.

    Returns None silently on any error (DB down, bad query, etc.) so that
    the caller can fall through to its normal "invalid credentials" response
    rather than leaking infrastructure details.
    """
    if not mi_enabled():
        return None

    if not username or not password:
        return None

    try:
        import pymssql  # imported lazily so the dependency is only needed when MI is enabled
    except ImportError:
        logger.warning("MI integration is enabled but pymssql is not installed")
        return None

    md5_hash = _md5_lower(password)

    try:
        conn = pymssql.connect(
            server=MI_DB_SERVER,
            port=MI_DB_PORT,
            user=MI_DB_USER,
            password=MI_DB_PASSWORD,
            database=MI_DB_NAME,
            timeout=MI_CONNECT_TIMEOUT,
            login_timeout=MI_CONNECT_TIMEOUT,
        )
    except Exception as exc:
        logger.warning("MI DB connect failed: %s", exc)
        return None

    try:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT TOP 1 user_account, user_name, emp_id
            FROM dbo.vw_AUTHEN_user_account
            WHERE (user_account = %s OR emp_id = %s)
              AND LOWER(user_password) = %s
              AND status = 'ACTIVE'
            """,
            (username, username, md5_hash),
        )
        row = cur.fetchone()
    except Exception as exc:
        logger.warning("MI DB query failed: %s", exc)
        row = None
    finally:
        try:
            conn.close()
        except Exception:
            pass

    if not row:
        return None

    return {
        "username": str(row[0]).strip(),
        "display_name": (row[1] or row[0] or "").strip(),
        "emp_id": str(row[2]).strip() if row[2] is not None else None,
    }


_EMP_IDS: dict[str, str] = {}


def emp_id_for(username: str | None) -> str | None:
    """The MI employee id of a chatbot user (whose username is the MI user_account
    or, after SSO, the emp_id). Used to scope prices to the user's AE team
    (2026-12-03). Successful lookups are cached; None when MI can't say."""
    name = (username or "").strip()
    if not name:
        return None
    if name in _EMP_IDS:
        return _EMP_IDS[name]
    if not mi_enabled():
        return None
    try:
        import pymssql

        conn = pymssql.connect(server=MI_DB_SERVER, port=MI_DB_PORT, user=MI_DB_USER, password=MI_DB_PASSWORD,
                               database=MI_DB_NAME, timeout=MI_CONNECT_TIMEOUT, login_timeout=MI_CONNECT_TIMEOUT)
    except Exception as exc:
        logger.warning("MI DB connect failed (emp id): %s", exc)
        return None
    try:
        cur = conn.cursor()
        cur.execute("SELECT TOP 1 emp_id FROM dbo.vw_AUTHEN_user_account WHERE user_account = %s OR emp_id = %s",
                    (name, name))
        row = cur.fetchone()
    except Exception as exc:
        logger.warning("MI DB query failed (emp id): %s", exc)
        row = None
    finally:
        try:
            conn.close()
        except Exception:
            pass
    emp = str(row[0]).strip() if row and row[0] is not None else None
    if emp:
        _EMP_IDS[name] = emp
    return emp
