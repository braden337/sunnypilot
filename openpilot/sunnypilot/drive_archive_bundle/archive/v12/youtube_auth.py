"""YouTube sessions for the locally authorized archive channel."""
import json
import threading

import requests
from google.auth.exceptions import RefreshError
from google.auth.transport.requests import AuthorizedSession, Request

CHANNELS = "https://www.googleapis.com/youtube/v3/channels"


class AuthError(Exception):
    pass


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
    def __init__(self, store=None):
        self.lock = threading.Lock()
        self.credentials = None
        self.channel = None
        self.message = None
        self.persisted = False
        self.store = store

    def snapshot(self):
        with self.lock:
            return {"connected": self.credentials is not None, "channel": self.channel,
                    "message": self.message, "persistent": self.persisted}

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
        except RefreshError as error:
            details = error.args[1] if len(error.args) > 1 else None
            if isinstance(details, dict) and details.get("error") == "invalid_grant":
                with self.lock:
                    if self.credentials is credentials:
                        self.invalidate_authorization()
                raise AuthError("Your YouTube authorization needs to be renewed.") from None
            raise AuthError("Could not refresh YouTube authorization. Retrying may help.") from None
        except Exception:
            raise AuthError("Could not reach or verify your YouTube channel. Retrying may help.") from None

    def invalidate_authorization(self):
        # Called with self.lock held.
        self.credentials = None
        self.channel = None
        self.persisted = False
        self.message = "YouTube authorization expired. Connect again."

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
                self.message = "Authorization could not be saved on the device."

    def disconnect(self):
        with self.lock:
            credentials = self.credentials
            self.credentials = None
            self.channel = None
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
