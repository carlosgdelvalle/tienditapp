"""Isolated Apple Containers QA factory with a private SIMULADO SMS inbox.

Never use this factory in production. It requires an explicit opt-in and keeps
OTP material in a host-mounted private file, outside HTTP responses and logs.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

from .owner_phone import PhoneSettings
from .runtime import create_production_app

_TRUE_VALUES = {"1", "true", "yes", "on"}
_LOCK = threading.Lock()


def create_staging_app():
    env = os.environ
    if env.get("ABARPAY_STAGING_SIMULATED_SMS", "").strip().lower() not in _TRUE_VALUES:
        raise RuntimeError("staging SIMULADO SMS requires ABARPAY_STAGING_SIMULATED_SMS=true")
    pepper = env.get("ABARPAY_OWNER_CODE_KEY", "").encode()
    if len(pepper) < 32:
        raise RuntimeError("staging requires a random ABARPAY_OWNER_CODE_KEY of at least 32 bytes")
    inbox = Path(env.get("ABARPAY_STAGING_INBOX", "")).expanduser()
    if not inbox.is_absolute():
        raise RuntimeError("ABARPAY_STAGING_INBOX must be an absolute private-file path")
    inbox.parent.mkdir(parents=True, exist_ok=True)

    def send(phone: str, code: str) -> None:
        # QA uses synthetic numbers only. Do not log this record or expose it as
        # an API route. The host reads it over the private bind mount for ADB.
        record = {"phone": phone, "code": code, "createdAt": time.time(), "simulado": True}
        with _LOCK:
            temporary = inbox.with_name(inbox.name + ".tmp")
            temporary.write_text(json.dumps(record), encoding="utf-8")
            os.chmod(temporary, 0o600)
            temporary.replace(inbox)
            os.chmod(inbox, 0o600)

    app = create_production_app(
        env=env,
        phone_settings=PhoneSettings(pepper=pepper, send=send),
    )
    app.title = "Abarpay QA (SMS SIMULADO)"

    @app.middleware("http")
    async def mark_simulated_sms(request, call_next):
        response = await call_next(request)
        response.headers["X-Abarpay-Simulated-Sms"] = "true"
        return response

    return app
