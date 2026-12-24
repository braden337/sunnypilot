"""Bounded, diskless upload pilot for a private YouTube Data API video."""

import re
import time
from urllib.parse import urlsplit

import requests

ENDPOINT = "https://www.googleapis.com/upload/youtube/v3/videos"
CHUNK_SIZE = 8 * 1024 * 1024
RETRYABLE = {429, 500, 502, 503, 504}
TIMEOUT = (15, 120)


class UploadError(Exception):
    pass


def open_session(client, title, endpoint=ENDPOINT, *, description=None, recording_date=None):
    metadata = {
        "snippet": {"title": title},
        "status": {"privacyStatus": "private", "selfDeclaredMadeForKids": False},
    }
    parts = "snippet,status"
    if description is not None:
        metadata["snippet"]["description"] = description
    if recording_date:
        metadata["recordingDetails"] = {"recordingDate": recording_date}
        parts += ",recordingDetails"
    with client.post(
        endpoint,
        params={"uploadType": "resumable", "part": parts, "notifySubscribers": "false"},
        headers={"X-Upload-Content-Type": "video/mp4"},
        json=metadata,
        allow_redirects=False,
        timeout=TIMEOUT,
    ) as response:
        if response.status_code != 200 or not response.headers.get("Location"):
            raise UploadError(f"YouTube rejected the private upload session (HTTP {response.status_code}).")
        location = response.headers["Location"]

    url, api = urlsplit(location), urlsplit(endpoint)
    if api.hostname == "127.0.0.1":
        valid_url = url.scheme == "http" and url.netloc == api.netloc
    else:
        valid_url = url.scheme == "https" and url.netloc in {
            "www.googleapis.com", "youtube.googleapis.com", "upload.youtube.com",
        }
    if not valid_url:
        raise UploadError("Upload session returned an unexpected destination.")
    return location


def verify_recording_date(client, video_id, expected):
    """Read the persisted calendar date after YouTube accepts the upload."""
    try:
        response = client.get(
            "https://www.googleapis.com/youtube/v3/videos",
            params={"part": "recordingDetails", "id": video_id},
            timeout=TIMEOUT,
        )
        if response.status_code != 200:
            return f"Recording date could not be verified (HTTP {response.status_code})."
        items = response.json().get("items", [])
        actual = (items[0].get("recordingDetails", {}).get("recordingDate") or "") if items else ""
        if actual[:10] == expected[:10]:
            return f"Recording date verified: {expected[:10]}."
        return f"Recording date differs: expected {expected[:10]}, YouTube returned {actual[:10] or 'no date'}."
    except (requests.RequestException, ValueError, TypeError, KeyError):
        return "Recording date could not be verified."


def acknowledge(response):
    if response.status_code in (200, 201):
        video = response.json()
        if video.get("status", {}).get("privacyStatus") != "private" or not video.get("id"):
            raise UploadError("The upload response did not confirm Private visibility and a video ID.")
        return None, video
    if response.status_code == 308:
        accepted = response.headers.get("Range")
        if not accepted:
            return 0, None
        match = re.fullmatch(r"bytes=0-(\d+)", accepted)
        if match is None:
            raise UploadError("Upload session returned an invalid acknowledged byte range.")
        return int(match[1]) + 1, None
    raise UploadError(f"YouTube rejected the upload chunk (HTTP {response.status_code}).")


def send_chunk(client, location, data, offset, total):
    size = str(total) if total is not None else "*"
    content_range = f"bytes {offset}-{offset + len(data) - 1}/{size}" if data else f"bytes */{size}"
    body = data
    for attempt in range(5):
        try:
            with client.put(
                location,
                headers={"Content-Type": "video/mp4", "Content-Range": content_range},
                data=body,
                allow_redirects=False,
                timeout=TIMEOUT,
            ) as response:
                if response.status_code not in RETRYABLE:
                    return acknowledge(response)
        except (requests.ConnectionError, requests.Timeout):
            pass

        # The server may have accepted part of the body before the failure.
        # Query its offset before resending any bytes.
        time.sleep(2**attempt)
        content_range = f"bytes */{size}"
        body = b""
    raise UploadError("Could not recover the YouTube resumable session.")


def upload(client, source, verify_source, title, endpoint=ENDPOINT, chunk_size=CHUNK_SIZE, progress=None):
    # A one-byte lookahead distinguishes the final chunk without saving a file.
    pending = source.read(chunk_size + 1)
    if not pending:
        verify_source()
        raise UploadError("FFmpeg did not produce a video stream.")
    location = open_session(client, title, endpoint)
    offset = 0
    stalled = 0
    verified = False
    while True:
        remaining = chunk_size + 1 - len(pending)
        if remaining and not verified:
            pending += source.read(remaining)
        final = len(pending) <= chunk_size
        if final and not verified:
            verify_source()
            verified = True

        data = pending[:chunk_size]
        total = offset + len(pending) if final else None
        next_offset, video = send_chunk(client, location, data, offset, total)
        if video is not None:
            if not verified:
                raise UploadError("The server completed the upload before FFmpeg finished.")
            if progress:
                progress(total)
            return video
        if not offset <= next_offset <= offset + len(data):
            raise UploadError("The session requires bytes outside the in-memory retry buffer.")
        if next_offset == offset:
            stalled += 1
            if stalled >= 5:
                raise UploadError("The upload stopped making progress.")
            time.sleep(2 ** (stalled - 1))
        else:
            stalled = 0
        pending = pending[next_offset - offset:]
        offset = next_offset
        if progress:
            progress(offset)
