"""Recent archive trips and live encoding status for the parked home screen."""
from contextlib import closing
from http.client import HTTPConnection, HTTPException
import json
from queue import Empty, SimpleQueue
import sqlite3
from threading import Thread
from time import monotonic

import raylib_nb as rl

from openpilot.sunnypilot.system.drive_archive_auth import STATE
from openpilot.system.ui.lib.application import FontWeight
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.label import gui_label

CARD = rl.Color(28, 28, 28, 255)
MUTED = rl.Color(188, 188, 188, 255)
TRACK = rl.Color(66, 66, 66, 255)
PROGRESS = rl.Color(101, 207, 161, 255)
ACTIVE = {"preflight", "audio", "recovering", "rendering", "uploading", "finalizing"}


def saved_trips():
  uri = (STATE / "archive-v12.sqlite3").as_uri() + "?mode=ro"
  try:
    with closing(sqlite3.connect(uri, uri=True, timeout=0.25)) as db:
      row = db.execute("SELECT value FROM preferences WHERE key='native:recent-trips'").fetchone()
      return json.loads(row[0]) if row else []
  except (sqlite3.Error, ValueError):
    return []


def trip_details(trip):
  minutes = round(trip["duration"] / 60)
  hours, minutes = divmod(minutes, 60)
  duration = f"{hours} h {minutes} min" if hours else f"{minutes} min"
  parts = [part for part in (trip["date"], duration) if part]
  if trip["distance_km"] is not None:
    parts.append(f"≈{trip['distance_km']:g} km")
  return "  ·  ".join(parts)


def encoding_progress(job):
  total = job.get("total_frames") or 0
  frame = max(0, min(job.get("frames") or 0, total))
  segment_total = job.get("segment_total_frames") or 0
  segment = max(0, min(job.get("segment_frames") or 0, segment_total))
  if not total:
    return tr("Preparing video"), None
  if frame == total:
    return tr("Encoding complete"), 1.0
  text = f"{segment:,} / {segment_total:,} {tr('frames in this segment')}" if segment_total else f"{frame:,} / {total:,} {tr('frames encoded')}"
  return text, frame / total


def draw_encoding_bar(x, y, width, fraction):
  rl.draw_rectangle_rounded(rl.Rectangle(x, y, width, 12), 1.0, 8, TRACK)
  if fraction:
    rl.draw_rectangle_rounded(rl.Rectangle(x, y, width * fraction, 12), 1.0, 8, PROGRESS)


class ArchiveDashboard(Widget):
  def __init__(self):
    super().__init__()
    self._results = SimpleQueue()
    self._request = None
    self._next_poll = 0.0
    self._state = {"trips": [], "job": None}

  def _fetch(self):
    connection = HTTPConnection("127.0.0.1", 8790, timeout=1.5)
    try:
      connection.request("GET", "/api/native/dashboard")
      response = connection.getresponse()
      if response.status == 200:
        self._results.put(json.load(response))
        return
    except (OSError, HTTPException, ValueError):
      pass
    finally:
      connection.close()
    self._results.put({"trips": saved_trips(), "job": None})

  def _render(self, rect):
    now = monotonic()
    if now >= self._next_poll and (self._request is None or not self._request.is_alive()):
      self._next_poll = now + 3
      self._request = Thread(target=self._fetch, daemon=True)
      self._request.start()
    try:
      self._state = self._results.get_nowait()
    except Empty:
      pass

    job = self._state["job"]
    active = job and job["state"] in ACTIVE
    reserved = 128 if active else 0
    gui_label(rl.Rectangle(rect.x, rect.y, rect.width, 58), tr("Recent trips"), font_size=48, font_weight=FontWeight.MEDIUM)
    trips = self._state["trips"]
    if not trips:
      gui_label(rl.Rectangle(rect.x, rect.y + 72, rect.width, 54), tr("No trips recorded yet"), font_size=34, color=MUTED)
    else:
      row_height = min(112, (rect.height - 75 - reserved) / len(trips) - 10)
      for i, trip in enumerate(trips):
        y = rect.y + 70 + i * (row_height + 10)
        rl.draw_rectangle_rounded(rl.Rectangle(rect.x, y, rect.width, row_height), 0.20, 12, CARD)
        gui_label(rl.Rectangle(rect.x + 24, y + 5, rect.width - 48, row_height * .52),
                  trip["title"], font_size=38, font_weight=FontWeight.MEDIUM)
        gui_label(rl.Rectangle(rect.x + 24, y + row_height * .55, rect.width - 48, row_height * .40),
                  trip_details(trip), font_size=28, color=MUTED)

    if active:
      y = rect.y + rect.height - 116
      padding = 24
      width = rect.width - 2 * padding
      x = rect.x + padding
      rl.draw_rectangle_rounded(rl.Rectangle(rect.x, y, rect.width, 116), 0.20, 12, CARD)
      gui_label(rl.Rectangle(x, y + 8, width, 42), job["title"], font_size=33, font_weight=FontWeight.MEDIUM)
      detail, fraction = encoding_progress(job)
      gui_label(rl.Rectangle(x, y + 50, width, 36), detail, font_size=27, color=MUTED)
      if fraction is not None:
        draw_encoding_bar(x, y + 92, width, fraction)
