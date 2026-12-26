"""Native settings for the offroad drive archive."""
from fcntl import ioctl
from http.client import HTTPConnection, HTTPException
from ipaddress import IPv4Address
import json
from queue import Empty, SimpleQueue
from socket import AF_INET, SOCK_DGRAM, inet_ntoa, socket
from threading import Event, Thread
from time import monotonic

import raylib_nb as rl

from openpilot.common.params import Params
from openpilot.common.qrcode import make_texture
from openpilot.sunnypilot.system.drive_archive_auth import AUTH, archive_enabled, authorize, device_client_status, set_archive_enabled
from openpilot.sunnypilot.system.drive_archive_power import on_bench_power
from openpilot.system.ui.lib.application import FontWeight
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.sunnypilot.widgets.list_view import toggle_item_sp
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.label import gui_label
from openpilot.system.ui.widgets.list_view import button_item, text_item
from openpilot.system.ui.widgets.scroller_tici import Scroller


class UploadProgressCard(Widget):
  def __init__(self):
    super().__init__()
    self._rect.height = 232
    self._results = SimpleQueue()
    self._request = None
    self._next_poll = 0.0
    self._summary = None

  def _fetch(self):
    connection = HTTPConnection("127.0.0.1", 8790, timeout=1.5)
    try:
      connection.request("GET", "/api/native/upload-progress")
      response = connection.getresponse()
      self._results.put(json.load(response) if response.status == 200 else None)
    except (OSError, HTTPException, ValueError):
      self._results.put(None)
    finally:
      connection.close()

  def _render(self, rect):
    if monotonic() >= self._next_poll and (self._request is None or not self._request.is_alive()):
      self._next_poll = monotonic() + 3
      self._request = Thread(target=self._fetch, daemon=True)
      self._request.start()
    try:
      self._summary = self._results.get_nowait()
    except Empty:
      pass

    card = rl.Rectangle(rect.x + 24, rect.y + 12, self._parent_rect.width - 48, rect.height - 24)
    rl.draw_rectangle_rounded(card, 0.20, 12, rl.Color(28, 28, 28, 255))
    x = card.x + 24
    y = card.y + 10
    width = card.width - 48
    muted = rl.Color(190, 190, 190, 255)
    gui_label(rl.Rectangle(x, y, width, 38), tr("Uploads"), font_size=29, color=muted)

    if self._summary is None:
      gui_label(rl.Rectangle(x, y + 49, width, 44), tr("Waiting for the archive server"), font_size=34)
      return
    job = self._summary["job"]
    title = job["title"] if job else tr("No active upload")
    gui_label(rl.Rectangle(x, y + 39, width, 44), title, font_size=36, font_weight=FontWeight.MEDIUM)
    if job:
      total = job["total_segments"] or 0
      encoded = job["completed_segments"] or 0
      sent = job["acknowledged_segments"] or 0
      phase = tr(job["state"].capitalize())
      detail = f"{phase}  ·  {encoded}/{total} {tr('encoded')}  ·  {sent}/{total} {tr('uploaded')}" if total else (job["message"] or phase)
      gui_label(rl.Rectangle(x, y + 85, width, 36), detail, font_size=27, color=muted)
      if total:
        bar = rl.Rectangle(x, y + 127, width, 12)
        rl.draw_rectangle_rounded(bar, 1.0, 8, rl.Color(66, 66, 66, 255))
        if sent:
          bar.width *= min(sent / total, 1)
          rl.draw_rectangle_rounded(bar, 1.0, 8, rl.Color(101, 207, 161, 255))

    pending = self._summary["pending"]
    if pending:
      label = f"{pending} {tr('pending')}"
      if self._summary["next"]:
        label += f"  ·  {tr('Next')}  {self._summary['next']}"
    else:
      label = tr("No trips waiting")
    gui_label(rl.Rectangle(x, y + 153, width, 36), label, font_size=27, color=muted)


class DriveArchiveLayout(Widget):
  def __init__(self):
    super().__init__()
    self._status = ""
    self._events = SimpleQueue()
    self._cancel = Event()
    self._worker = None
    self._sign_in_qr = None
    self._sign_in_code = ""
    self._web_qr = None
    self._web_url = ""
    self._client_status = "missing"
    self._bench_power = False
    self._next_web_check = 0.0
    progress = UploadProgressCard()
    progress.set_visible(lambda: self._bench_power)
    self._scroller = Scroller([
      progress,
      toggle_item_sp(initial_state=archive_enabled(), callback=set_archive_enabled, title=lambda: tr("Automatic YouTube Archival"),
                     description=lambda: tr("Upload privately on 5 V power and unmetered Wi-Fi."),
                     enabled=lambda: AUTH.is_file() or archive_enabled()),
      button_item(lambda: tr("YouTube"), lambda: tr("Connect"), callback=self._connect,
                  enabled=lambda: self._bench_power and not AUTH.exists() and self._client_status == "ready"
                  and (self._worker is None or not self._worker.is_alive())),
      text_item(lambda: tr("Status"), self._status_text),
    ], line_separator=True, spacing=0)

  def _status_text(self):
    if not self._bench_power:
      return tr("Connect to 5 V power to use Archive")
    if self._client_status != "ready":
      if self._web_url:
        return tr("Finish setup on the web")
      return tr("Connect to Wi-Fi to finish setup")
    if AUTH.is_file():
      return tr("YouTube connected")
    return self._status or tr("Connect YouTube")

  def _connect(self):
    self._cancel.set()
    self._clear_sign_in_qr()
    self._events = SimpleQueue()
    self._cancel = Event()
    self._status = tr("Requesting sign-in code")
    self._worker = Thread(target=authorize, args=(self._events.put, self._cancel,
                          lambda: Params().get_bool("IsOffroad") and on_bench_power()), daemon=True)
    self._worker.start()

  def _clear_sign_in_qr(self):
    if self._sign_in_qr is not None:
      rl.unload_texture(self._sign_in_qr)
      self._sign_in_qr = None
    self._sign_in_code = ""

  def hide_event(self):
    self._cancel.set()
    self._clear_sign_in_qr()
    self._set_web_url("")

  def show_event(self):
    self._next_web_check = 0.0
    self._scroller.show_event()

  def _set_web_url(self, url):
    if url == self._web_url:
      return
    if self._web_qr is not None:
      rl.unload_texture(self._web_qr)
    self._web_qr = make_texture(url) if url else None
    self._web_url = url

  def _check_web_access(self):
    now = monotonic()
    if now < self._next_web_check:
      return
    self._next_web_check = now + 1
    self._bench_power = on_bench_power()
    if not self._bench_power:
      self._set_web_url("")
      self._clear_sign_in_qr()
      return
    self._client_status = device_client_status()
    url = ""
    try:
      with socket(AF_INET, SOCK_DGRAM) as sock:
        # SIOCGIFADDR returns the IPv4 address assigned to the Wi-Fi interface.
        address = inet_ntoa(ioctl(sock.fileno(), 0x8915, b"wlan0".ljust(40, b"\0"))[20:24])
      if IPv4Address(address).is_private:
        page = "/youtube" if self._client_status != "ready" else "/trips"
        url = f"http://{address}:8790{page}"
    except OSError:
      pass
    self._set_web_url(url)

  def _render(self, rect):
    self._check_web_access()
    try:
      result = self._events.get_nowait()
    except Empty:
      result = None
    if result is not None and not self._cancel.is_set():
      if result[0] == "scan":
        self._sign_in_qr = make_texture(result[1])
        self._sign_in_code = result[2]
        self._status = tr("Waiting for Google sign-in")
      else:
        self._clear_sign_in_qr()
        self._status = tr("Sign-in ended. Select Connect to try again.")

    signing_in = self._sign_in_qr is not None
    texture = self._sign_in_qr if signing_in else self._web_qr
    if texture is None:
      self._scroller.render(rect)
      return

    if signing_in:
      title = tr("Connect YouTube")
      detail = self._sign_in_code
    else:
      title = tr("Finish setup on the web") if self._client_status != "ready" else tr("Open Archive on your phone")
      detail = self._web_url

    height = min(236, rect.height * 0.32)
    gap = 24
    card = rl.Rectangle(rect.x + gap, rect.y + rect.height - height - gap, rect.width - 2 * gap, height)
    self._scroller.render(rl.Rectangle(rect.x, rect.y, rect.width, max(0, card.y - rect.y - gap)))
    self._draw_qr_card(card, texture, title, detail, signing_in)

  @staticmethod
  def _draw_qr_card(rect, texture, title, detail, signing_in):
    padding = 24
    qr_size = rect.height - 2 * padding
    rl.draw_rectangle_rounded(rect, 0.20, 12, rl.Color(28, 28, 28, 255))
    rl.draw_texture_ex(texture, rl.Vector2(rect.x + padding, rect.y + padding), 0, qr_size / texture.width, rl.WHITE)

    text_x = rect.x + qr_size + 2 * padding + 12
    text_width = rect.x + rect.width - padding - text_x
    title_rect = rl.Rectangle(text_x, rect.y + rect.height / 2 - 51, text_width, 48)
    detail_rect = rl.Rectangle(text_x, rect.y + rect.height / 2 + 3, text_width, 48)
    gui_label(title_rect, title, font_size=36, font_weight=FontWeight.MEDIUM)
    gui_label(detail_rect, detail, font_size=36 if signing_in else 30, color=rl.Color(190, 190, 190, 255))
