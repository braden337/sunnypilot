"""Recent archive trips and live encoding status for the parked home screen."""
from contextlib import closing
from datetime import datetime, timezone
from http.client import HTTPConnection, HTTPException
import json
from math import floor, isfinite
from queue import Empty, SimpleQueue
import sqlite3
from threading import Thread
from time import monotonic

import raylib_nb as rl

from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.sunnypilot.system.drive_archive_auth import STATE
from openpilot.system.ui.lib.application import FontWeight
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.button import Button
from openpilot.system.ui.widgets.label import gui_label
from openpilot.system.ui.widgets.scroller_tici import Scroller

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


def plus_code(latitude, longitude):
  # A ten-character Open Location Code uses five base-20 coordinate pairs.
  alphabet = "23456789CFGHJMPQRVWX"
  lat = min(1_439_999, floor((latitude + 90) * 8000 + 1e-8))
  lon = floor(((longitude + 180) % 360) * 8000 + 1e-8) % 2_880_000
  pairs = []
  for _ in range(5):
    lat, a = divmod(lat, 20)
    lon, b = divmod(lon, 20)
    pairs.append(alphabet[a] + alphabet[b])
  code = "".join(reversed(pairs))
  return code[:8] + "+" + code[8:]


def current_position(sm, now):
  for service in ("gpsLocationExternal", "gpsLocation"):
    if not 0 < sm.recv_time[service] <= now < sm.recv_time[service] + 3 or not sm.valid[service]:
      continue
    gps = sm[service]
    if gps.hasFix and -90 <= gps.latitude <= 90 and -180 <= gps.longitude <= 180:
      return gps
  return None


class DashboardCard(Widget):
  def __init__(self, title, callback=None):
    super().__init__()
    self.title = title
    self.lines = []
    self.set_click_callback(callback)

  def _render(self, rect):
    bg = TRACK if self.is_pressed else CARD
    rl.draw_rectangle_rounded(rect, .18, 12, bg)
    gui_label(rl.Rectangle(rect.x + 24, rect.y + 8, rect.width - 48, 54),
              self.title, font_size=40, font_weight=FontWeight.MEDIUM)
    if self._click_callback is not None:
      gui_label(rl.Rectangle(rect.x + rect.width - 54, rect.y + 8, 34, 54), "›", font_size=42)
    for i, line in enumerate(self.lines):
      gui_label(rl.Rectangle(rect.x + 24, rect.y + 66 + i * 43, rect.width - 48, 43),
                line, font_size=32, color=MUTED)


class TripRow(Widget):
  def __init__(self, trip):
    super().__init__()
    self._rect.height = 116
    self.trip = trip

  def set_parent_rect(self, rect):
    super().set_parent_rect(rect)
    self._rect.width = rect.width

  def _render(self, rect):
    rl.draw_rectangle_rounded(rect, .18, 12, CARD)
    gui_label(rl.Rectangle(rect.x + 24, rect.y + 8, rect.width - 48, 52),
              self.trip["title"], font_size=36, font_weight=FontWeight.MEDIUM)
    gui_label(rl.Rectangle(rect.x + 24, rect.y + 62, rect.width - 48, 44),
              trip_details(self.trip), font_size=29, color=MUTED)


class ArchiveDashboard(Widget):
  def __init__(self):
    super().__init__()
    self._results = SimpleQueue()
    self._request = None
    self._next_poll = 0.0
    self._state = {"trips": [], "job": None}
    self._page = None
    self._trips_card = DashboardCard(tr("Recent trips"), lambda: self._open("trips"))
    self._gps_card = DashboardCard(tr("GPS"), lambda: self._open("gps"))
    self._clock_card = DashboardCard(tr("Date and time"))
    self._back = Button(tr("Back"), self.reset)
    self._trip_rows = Scroller([], spacing=12)

  def reset(self):
    self._page = None

  def _open(self, page):
    self._page = page
    if page == "trips":
      self._trip_rows.show_event()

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
      state = self._results.get_nowait()
      if state["trips"] != self._state["trips"]:
        self._trip_rows = Scroller([TripRow(trip) for trip in state["trips"]], spacing=12)
      self._state = state
    except Empty:
      pass

    gps = current_position(ui_state.sm, now)
    accuracy = gps.horizontalAccuracy if gps else 0
    recent_receiver = any(0 < ui_state.sm.recv_time[s] <= now < ui_state.sm.recv_time[s] + 3
                          for s in ("gpsLocation", "gpsLocationExternal"))
    status = tr("GPS fix acquired") if gps else tr("Acquiring GPS") if recent_receiver else tr("No GPS data")
    if gps and isfinite(accuracy) and accuracy > 0:
      status += f"  ·  ±{accuracy:.1f} m"
    street = ""
    road = "liveMapDataSP"
    sm = ui_state.sm
    if gps and 0 < sm.recv_time[road] <= now < sm.recv_time[road] + 3 and sm.valid[road]:
      street = str(sm[road].roadName)

    if self._page:
      self._back.render(rl.Rectangle(rect.x, rect.y, 180, 78))
      title = tr("Recent trips") if self._page == "trips" else tr("GPS")
      gui_label(rl.Rectangle(rect.x + 214, rect.y, rect.width - 214, 78),
                title, font_size=52, font_weight=FontWeight.MEDIUM)
      body = rl.Rectangle(rect.x, rect.y + 100, rect.width, rect.height - 100)
      if self._page == "trips" and self._state["trips"]:
        self._trip_rows.render(body)
      else:
        lines = [tr("No trips recorded yet")] if self._page == "trips" else [status]
        if self._page == "gps" and gps:
          lines += [street or tr("Street unavailable"),
                    f"{tr('Coordinates')}  ·  {gps.latitude:.6f}, {gps.longitude:.6f}",
                    f"{tr('Plus Code')}  ·  {plus_code(gps.latitude, gps.longitude)}"]
          if gps.unixTimestampMillis > 0:
            utc = datetime.fromtimestamp(gps.unixTimestampMillis / 1000, timezone.utc)
            lines.append(f"{tr('GPS time')}  ·  {utc:%Y-%m-%d %H:%M:%S} UTC")
        for i, line in enumerate(lines):
          gui_label(rl.Rectangle(body.x, body.y + i * 68, body.width, 64), line, font_size=38, color=MUTED)
      return

    job = self._state["job"]
    active = job and job["state"] in ACTIVE
    trips = self._state["trips"]
    self._trips_card.lines = [trips[0]["title"], trip_details(trips[0])] if trips else [tr("No trips recorded yet")]
    self._gps_card.lines = [status] + ([street] if street else [])
    clock = datetime.now().astimezone()
    self._clock_card.lines = [clock.strftime("%H:%M:%S"), clock.strftime("%a, %b %d, %Y %Z")]
    width = (rect.width - 18) / 2
    self._trips_card.render(rl.Rectangle(rect.x, rect.y, width, 180))
    self._gps_card.render(rl.Rectangle(rect.x + width + 18, rect.y, width, 180))
    self._clock_card.render(rl.Rectangle(rect.x, rect.y + 198, width, 180))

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
