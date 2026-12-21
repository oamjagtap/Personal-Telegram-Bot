"""Fyers login: generate, store and validate the daily access token.

Two ways to log in:
  * Manual  - send a login link, user logs in, pastes the redirected URL back.
  * Auto    - uses client id + PIN + TOTP secret to log in with no browser.
"""
import base64
import json
import time
from datetime import datetime
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import pyotp
import requests
from fyers_apiv3 import fyersModel

import config

IST = ZoneInfo("Asia/Kolkata")
TOKEN_FILE = config.DATA_DIR / "fyers_token.json"

# Endpoints used by the Fyers web login (for the automatic flow)
_VAGATOR = "https://api-t2.fyers.in/vagator/v2"
_API_V3 = "https://api-t1.fyers.in/api/v3"


class LoginError(Exception):
    pass


class CredentialError(LoginError):
    """Wrong client id / PIN / TOTP. Retrying would burn attempts and can lock the account."""


# ---------------------------------------------------------------- storage
def save_token(token: str) -> None:
    now = datetime.now(IST)
    TOKEN_FILE.write_text(json.dumps({
        "access_token": token,
        "date": now.date().isoformat(),
        "created_at": now.isoformat(timespec="seconds"),
    }, indent=2))


def load_token() -> dict | None:
    if not TOKEN_FILE.exists():
        return None
    try:
        return json.loads(TOKEN_FILE.read_text())
    except json.JSONDecodeError:
        return None


def fyers_client(token: str) -> fyersModel.FyersModel:
    return fyersModel.FyersModel(
        client_id=config.FYERS_APP_ID, token=token, is_async=False,
        log_path=str(config.DATA_DIR),
    )


def get_profile(token: str) -> dict | None:
    """Returns the Fyers profile if the token works, else None."""
    try:
        resp = fyers_client(token).get_profile()
    except Exception:
        return None
    if isinstance(resp, dict) and resp.get("s") == "ok":
        return resp.get("data") or {}
    return None


def current_session() -> tuple[str, dict] | None:
    """(token, profile) if the stored token is from today and still accepted by Fyers."""
    saved = load_token()
    if not saved or saved.get("date") != datetime.now(IST).date().isoformat():
        return None
    profile = get_profile(saved["access_token"])
    return (saved["access_token"], profile) if profile is not None else None


# ---------------------------------------------------------------- manual login
def _session_model() -> fyersModel.SessionModel:
    return fyersModel.SessionModel(
        client_id=config.FYERS_APP_ID,
        secret_key=config.FYERS_SECRET_KEY,
        redirect_uri=config.FYERS_REDIRECT_URL,
        response_type="code",
        grant_type="authorization_code",
        state="tgbot",
    )


def login_url() -> str:
    return _session_model().generate_authcode()


def extract_auth_code(text: str) -> str | None:
    """Pulls auth_code out of a pasted redirect URL (or accepts a bare code)."""
    text = text.strip()
    if "auth_code=" in text:
        code = parse_qs(urlparse(text).query).get("auth_code", [None])[0]
        if code:
            return code
    # A bare auth code is a JWT: three dot-separated parts, no spaces
    if " " not in text and text.count(".") == 2 and len(text) > 50:
        return text
    return None


def exchange_auth_code(auth_code: str) -> str:
    session = _session_model()
    session.set_token(auth_code)
    resp = session.generate_token()
    token = resp.get("access_token") if isinstance(resp, dict) else None
    if not token:
        msg = resp.get("message") if isinstance(resp, dict) else resp
        raise LoginError(f"Fyers rejected the auth code: {msg}")
    save_token(token)
    return token


# ---------------------------------------------------------------- auto login
def _b64(value: str) -> str:
    return base64.b64encode(str(value).encode()).decode()


def _post(http: requests.Session, url: str, step: str, **kwargs) -> dict:
    try:
        r = http.post(url, timeout=20, **kwargs)
        data = r.json()
    except (requests.RequestException, ValueError) as e:
        raise LoginError(f"{step}: network/response error ({e})") from e
    _post.last_response = r
    return data


def _server_clock_offset(response: requests.Response | None) -> float:
    """Seconds to add to local time to get Fyers server time (0 if unknown)."""
    try:
        server = parsedate_to_datetime(response.headers["Date"]).timestamp() + 0.5
        return server - time.time()
    except Exception:
        return 0.0


def _fresh_totp(offset: float) -> str:
    """TOTP for Fyers' clock, kept well away from the 30 s window edges."""
    totp = pyotp.TOTP(config.FYERS_TOTP_SECRET)
    pos = (time.time() + offset) % totp.interval
    if pos < 3 or pos > totp.interval - 8:
        time.sleep((totp.interval - pos) % totp.interval + 3)
    return totp.at(time.time() + offset)


def auto_login() -> str:
    if not config.AUTO_LOGIN_ENABLED:
        raise LoginError("auto-login is not configured (FYERS_CLIENT_ID / FYERS_PIN / FYERS_TOTP_SECRET)")

    http = requests.Session()

    # 1. client id -> request key
    d1 = _post(http, f"{_VAGATOR}/send_login_otp_v2", "Step 1 (client id)",
               json={"fy_id": _b64(config.FYERS_CLIENT_ID), "app_id": "2"})
    if "request_key" not in d1:
        raise CredentialError(f"Step 1 (client id): {d1.get('message', d1)}")

    # 2. TOTP, computed on Fyers' clock (local PC clocks drift)
    otp = _fresh_totp(_server_clock_offset(getattr(_post, "last_response", None)))
    d2 = _post(http, f"{_VAGATOR}/verify_otp", "Step 2 (TOTP)",
               json={"request_key": d1["request_key"], "otp": otp})
    if "request_key" not in d2:
        raise CredentialError(f"Step 2 (TOTP): {d2.get('message', d2)}")

    # 3. PIN -> temporary login token
    d3 = _post(http, f"{_VAGATOR}/verify_pin_v2", "Step 3 (PIN)",
               json={"request_key": d2["request_key"], "identity_type": "pin",
                     "identifier": _b64(config.FYERS_PIN)})
    login_token = (d3.get("data") or {}).get("access_token")
    if not login_token:
        msg = str(d3.get("message", d3))
        err = CredentialError if "pin" in msg.lower() else LoginError
        raise err(f"Step 3 (PIN): {msg}")

    # 4. Authorise our API app -> auth_code
    app_id, _, app_type = config.FYERS_APP_ID.partition("-")
    d4 = _post(http, f"{_API_V3}/token", "Step 4 (app authorisation)",
               headers={"Authorization": f"Bearer {login_token}"},
               json={"fyers_id": config.FYERS_CLIENT_ID, "app_id": app_id,
                     "redirect_uri": config.FYERS_REDIRECT_URL, "appType": app_type or "100",
                     "code_challenge": "", "state": "None", "scope": "", "nonce": "",
                     "response_type": "code", "create_cookie": True})
    auth_code = extract_auth_code(d4.get("Url", "")) if d4.get("Url") else None
    if not auth_code:
        raise LoginError(
            f"Step 4 (app authorisation): {d4.get('message', d4)}. "
            "If this is the first time, log in once with the link so you can approve the app."
        )

    # 5. auth_code -> access token
    return exchange_auth_code(auth_code)
