"""Google limited-input authorization for the local archive."""
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import monotonic
from urllib.parse import urlsplit

import requests

STATE = Path("/data/comma-archive/state")
CLIENT = STATE / "device-client.json"
AUTH = STATE / "youtube-auth.json"
ENABLED = STATE / "enabled"


def archive_enabled():
  return ENABLED.is_file()


def set_archive_enabled(enabled):
  if enabled:
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(ENABLED, os.O_CREAT | os.O_WRONLY, 0o600)
    os.close(fd)
  else:
    ENABLED.unlink(missing_ok=True)
SCOPE = "https://www.googleapis.com/auth/youtube"
TOKEN = "https://oauth2.googleapis.com/token"


def authorize(publish, cancel, allowed):
  try:
    if not allowed() or AUTH.exists():
      return
    client = json.loads(CLIENT.read_text())["installed"]
    client_id = client["client_id"]
    secret = client["client_secret"]
    with requests.Session() as session:
      response = session.post("https://oauth2.googleapis.com/device/code",
                              data={"client_id": client_id, "scope": SCOPE}, timeout=8)
      response.raise_for_status()
      device = response.json()
      url = device["verification_url"]
      parsed = urlsplit(url)
      if parsed.scheme != "https" or parsed.netloc not in {"www.google.com", "google.com", "accounts.google.com"}:
        raise ValueError("Invalid verification URL")
      publish(("scan", url, device["user_code"]))
      deadline = monotonic() + int(device["expires_in"])
      interval = max(5, int(device.get("interval", 5)))
      while monotonic() < deadline and not cancel.wait(interval) and allowed():
        token = session.post(TOKEN, data={"client_id": client_id, "client_secret": secret,
                             "device_code": device["device_code"],
                             "grant_type": "urn:ietf:params:oauth:grant-type:device_code"}, timeout=8).json()
        if token.get("error") in ("authorization_pending", "slow_down"):
          interval += 5 if token["error"] == "slow_down" else 0
          continue
        response = session.get("https://www.googleapis.com/youtube/v3/channels",
                               params={"part": "snippet", "mine": "true"},
                               headers={"Authorization": f"Bearer {token['access_token']}"}, timeout=8)
        response.raise_for_status()
        channels = response.json()["items"]
        if len(channels) != 1:
          raise ValueError("Expected one channel")
        channel = {"id": channels[0]["id"], "name": channels[0]["snippet"]["title"]}
        if cancel.is_set() or not allowed():
          return
        with NamedTemporaryFile(mode="w", dir=STATE) as out:
          json.dump({"channel": channel, "credentials": {"refresh_token": token["refresh_token"],
                     "client_id": client_id, "client_secret": secret, "token_uri": TOKEN, "scopes": [SCOPE]}}, out)
          out.flush()
          os.fsync(out.fileno())
          os.link(out.name, AUTH)
        publish(("connected", channel["name"]))
        return
      publish(("expired",))
  except (OSError, ValueError, KeyError, TypeError, requests.RequestException):
    publish(("error",))
