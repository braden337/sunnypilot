"""OAuth desktop loopback connection and private macOS Keychain storage."""
import hmac
import json
from pathlib import Path
import secrets
import re
import subprocess
import threading
import time
from urllib.parse import urlsplit

import requests
from google.auth.transport.requests import AuthorizedSession, Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow

SCOPES = ["https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube.readonly"]
SERVICE = "comma-drive-archive-youtube"
CHANNELS = "https://www.googleapis.com/youtube/v3/channels"


class AuthError(Exception):
    pass


class Keychain:
    def __init__(self, account):
        self.account = account

    def read(self):
        result = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", SERVICE,
                                 "-a", self.account, "-w"], capture_output=True, timeout=15)
        if result.returncode:
            return None
        return json.loads(result.stdout)

    def save(self, value):
        # Feed the password to the security command on stdin, avoiding token
        # exposure in command-line arguments or output.
        encoded = json.dumps(value, separators=(",", ":")).encode().hex()
        command = f"add-generic-password -U -s {SERVICE} -a {self.account} -X {encoded}\n"
        result = subprocess.run(["/usr/bin/security", "-i"], input=command.encode(),
                                capture_output=True, timeout=20)
        if result.returncode or self.read() != value:
            raise AuthError("Could not save authorization in the macOS Keychain. Launch from regular Terminal.")

    def delete(self):
        subprocess.run(["/usr/bin/security", "delete-generic-password", "-s", SERVICE, "-a", self.account],
                       capture_output=True, timeout=15)


def load_config(path):
    config = json.loads(Path(path).read_text())
    client = config.get("installed", {})
    auth = urlsplit(client.get("auth_uri", ""))
    token = urlsplit(client.get("token_uri", ""))
    if (auth.scheme, auth.netloc) != ("https", "accounts.google.com") or (
            token.scheme, token.netloc) not in {("https", "oauth2.googleapis.com"), ("https", "accounts.google.com")}:
        raise AuthError("Use a Google Cloud Desktop OAuth client JSON.")
    if not re.fullmatch(r"[A-Za-z0-9.-]+", client.get("client_id", "")) or not client.get("client_secret"):
        raise AuthError("OAuth client JSON is incomplete.")
    return config


def channel_for(session):
    response = session.get(CHANNELS, params={"part": "id,snippet", "mine": "true"},
                           timeout=(10, 30))
    if response.status_code != 200:
        raise AuthError(f"Could not verify YouTube channel (HTTP {response.status_code}).")
    channels = response.json().get("items", [])
    if len(channels) != 1:
        raise AuthError("Choose a Google account with exactly one authorized YouTube channel.")
    return {"id": channels[0]["id"], "name": channels[0]["snippet"]["title"]}


class YouTubeAuth:
    def __init__(self, client_path, url, store=None):
        self.url = url
        self.config = load_config(client_path) if client_path else None
        self.lock = threading.Lock()
        self.flow = None
        self.credentials = None
        self.channel = None
        self.message = None
        self.persisted = False
        self.store = store or (Keychain(self.config["installed"]["client_id"]) if self.config else None)
        if self.store:
            try:
                saved = self.store.read()
                if saved:
                    self.credentials = Credentials.from_authorized_user_info(saved["credentials"], SCOPES)
                    self.channel = saved["channel"]
                    self.persisted = True
            except Exception:
                self.message = "Could not read saved authorization. Connect YouTube again."

    def snapshot(self):
        with self.lock:
            return {"configured": bool(self.config), "connected": self.credentials is not None,
                    "channel": self.channel, "message": self.message, "persistent": self.persisted}

    def begin(self):
        with self.lock:
            if not self.config:
                raise AuthError("No Desktop OAuth client JSON was found. Start v12 with --client FILE.")
            state = secrets.token_urlsafe(32)
            flow = Flow.from_client_config(self.config, SCOPES, state=state, autogenerate_code_verifier=True)
            flow.redirect_uri = self.url + "/oauth/callback"
            url, issued_state = flow.authorization_url(access_type="offline", prompt="consent select_account",
                                                      include_granted_scopes="true")
            self.flow = (flow, issued_state, time.monotonic() + 600)
            self.message = "Complete sign-in in the Google window."
            return url

    def complete(self, query):
        with self.lock:
            pending = self.flow
            if not pending or time.monotonic() > pending[2] or not hmac.compare_digest(query.get("state", [""])[0], pending[1]):
                raise AuthError("Sign-in session expired or did not match. Connect again.")
            self.flow = None
        if query.get("error") or not query.get("code"):
            raise AuthError("Google authorization was declined or did not finish.")
        flow = pending[0]
        try:
            flow.fetch_token(code=query["code"][0], timeout=30)
            credentials = flow.credentials
            if not credentials.refresh_token:
                raise AuthError("Google did not issue an offline refresh token. Connect again.")
            with AuthorizedSession(credentials) as session:
                channel = channel_for(session)
            persisted = True
            message = "YouTube connected."
            try:
                self.store.save({"credentials": json.loads(credentials.to_json()), "channel": channel})
            except Exception:
                persisted = False
                message = "Connected for this session. Keychain storage is unavailable; use regular macOS Terminal."
            with self.lock:
                self.credentials, self.channel = credentials, channel
                self.message, self.persisted = message, persisted
        except AuthError:
            raise
        except Exception as error:
            raise AuthError(f"Google authorization failed ({type(error).__name__}).") from None

    def set_error(self, message):
        with self.lock:
            self.message = message

    def session(self, expected_channel):
        with self.lock:
            credentials = self.credentials
        if credentials is None:
            raise AuthError("Connect your YouTube channel first.")
        try:
            if not credentials.valid:
                credentials.refresh(Request())
            session = AuthorizedSession(credentials)
            try:
                channel = channel_for(session)
                if channel["id"] != expected_channel:
                    raise AuthError("The authorized channel changed. Select the drive again.")
            except Exception:
                session.close()
                raise
            return session
        except AuthError:
            raise
        except Exception:
            with self.lock:
                self.credentials = None
                self.channel = None
                self.message = "YouTube authorization expired. Connect again."
            raise AuthError("Your YouTube authorization needs to be renewed.") from None

    def remember(self):
        with self.lock:
            if not self.credentials or not self.persisted:
                return
            saved = {"credentials": json.loads(self.credentials.to_json()), "channel": self.channel}
        try:
            self.store.save(saved)
        except Exception:
            with self.lock:
                self.persisted = False
                self.message = "Authorization could not be updated in Keychain."

    def disconnect(self):
        with self.lock:
            credentials = self.credentials
            self.credentials = None
            self.channel = None
            self.flow = None
            self.persisted = False
            self.message = "YouTube disconnected."
        if self.store:
            self.store.delete()
        if credentials and credentials.refresh_token:
            try:
                response = requests.post("https://oauth2.googleapis.com/revoke",
                                         data={"token": credentials.refresh_token}, timeout=15)
                if response.status_code != 200:
                    self.set_error("Local authorization removed. Revoke access from your Google account if needed.")
            except requests.RequestException:
                self.set_error("Local authorization removed. Google revocation did not complete.")
