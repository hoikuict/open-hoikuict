"""Connection settings shared by the kiosk gate, management link and QR."""
import os
from urllib.parse import urlsplit

from security_config import public_origin


def access_mode():
    mode = os.getenv("HOIKUICT_CLASS_KIOSK_ACCESS_MODE", "private_ingress").strip()
    if mode not in {"private_ingress", "registered_device"}:
        raise ValueError("クラス端末の接続方式が不正です。")
    return mode


def origin():
    if access_mode() == "private_ingress":
        return os.getenv("HOIKUICT_CLASS_KIOSK_ORIGIN", "").strip().rstrip("/")
    value = public_origin()
    try:
        parsed = urlsplit(value)
        valid = (parsed.scheme == "https" and parsed.hostname
                 and not parsed.username and not parsed.password
                 and not parsed.path and not parsed.query and not parsed.fragment
                 and "\\" not in value and not any(c.isspace() for c in value))
        parsed.port
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("クラス端末にはHTTPSのHOIKUICT_PUBLIC_ORIGINを設定してください。")
    return value
