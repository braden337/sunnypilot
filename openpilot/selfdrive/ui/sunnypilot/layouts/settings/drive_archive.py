"""Native settings for the offroad drive archive."""
from ipaddress import IPv4Address
from fcntl import ioctl
from socket import AF_INET, SOCK_DGRAM, inet_ntoa, socket
from time import monotonic
from queue import Empty, SimpleQueue
from threading import Event, Thread

import raylib_nb as rl

from openpilot.common.params import Params
from openpilot.common.qrcode import make_texture
from openpilot.sunnypilot.system.drive_archive_auth import AUTH, archive_enabled, authorize, device_client_status, set_archive_enabled
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.widgets.label import gui_label
from openpilot.system.ui.sunnypilot.widgets.list_view import toggle_item_sp
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.list_view import button_item, text_item
from openpilot.system.ui.widgets.scroller_tici import Scroller


class DriveArchiveLayout(Widget):
  def __init__(self):
    super().__init__()
    self._status = ""
    self._events = SimpleQueue()
    self._cancel = Event()
    self._worker = None
    self._qr = None
    self._setup_qr = None
    self._setup_url = ""
    self._client_status = "missing"
    self._next_setup_check = 0.0
    self._scroller = Scroller([
      toggle_item_sp(initial_state=archive_enabled(), callback=set_archive_enabled, title=lambda: tr("Automatic YouTube Archival"),
                     description=lambda: tr("Upload privately while parked on unmetered Wi-Fi."),
                     enabled=lambda: AUTH.is_file() or archive_enabled()),
      button_item(lambda: tr("YouTube"), lambda: tr("Connect"), callback=self._connect,
                  enabled=lambda: not AUTH.exists() and self._client_status == "ready"
                  and (self._worker is None or not self._worker.is_alive())),
      text_item(lambda: tr("Status"), self._status_text),
    ], line_separator=True, spacing=0)

  def _status_text(self):
    if self._client_status != "ready":
      if self._setup_url:
        return tr("Finish setup on the web")
      return tr("Connect to Wi-Fi to finish setup")
    if AUTH.is_file():
      return tr("YouTube connected")
    return self._status or tr("Connect YouTube")

  def _connect(self):
    self.hide_event()
    self._events = SimpleQueue()
    self._cancel = Event()
    self._status = tr("Requesting sign-in code")
    self._worker = Thread(target=authorize, args=(self._events.put, self._cancel,
                          lambda: Params().get_bool("IsOffroad")), daemon=True)
    self._worker.start()

  def hide_event(self):
    self._cancel.set()
    if self._qr is not None:
      rl.unload_texture(self._qr)
      self._qr = None

    self._set_setup_url("")

  def show_event(self):
    self._next_setup_check = 0.0
    self._scroller.show_event()

  def _set_setup_url(self, url):
    if url == self._setup_url:
      return
    if self._setup_qr is not None:
      rl.unload_texture(self._setup_qr)
    self._setup_qr = make_texture(url) if url else None
    self._setup_url = url

  def _check_setup(self):
    now = monotonic()
    if now < self._next_setup_check:
      return
    self._next_setup_check = now + 1
    self._client_status = device_client_status()
    url = ""
    if self._client_status != "ready":
      try:
        with socket(AF_INET, SOCK_DGRAM) as sock:
          # SIOCGIFADDR returns the IPv4 address assigned to the Wi-Fi interface.
          address = inet_ntoa(ioctl(sock.fileno(), 0x8915, b"wlan0".ljust(40, b"\0"))[20:24])
        if IPv4Address(address).is_private:
          url = f"http://{address}:8790/youtube"
      except OSError:
        pass
    self._set_setup_url(url)

  def _render(self, rect):
    self._check_setup()
    try:
      result = self._events.get_nowait()
    except Empty:
      result = None
    if result is not None and not self._cancel.is_set():
      if result[0] == "scan":
        self._qr = make_texture(result[1])
        self._status = tr("Scan and enter code") + " " + result[2]
      else:
        if self._qr is not None:
          rl.unload_texture(self._qr)
          self._qr = None
        self._status = tr("Sign-in ended. Select Connect to try again.")
    texture = self._qr if self._qr is not None else self._setup_qr
    height = min(270, rect.height / 2) if texture is not None else 0
    caption_height = 45 if self._setup_qr is not None else 0
    qr_y = rect.y + rect.height - height - caption_height
    self._scroller.render(rl.Rectangle(rect.x, rect.y, rect.width, rect.height - height - caption_height))
    if texture is not None:
      rl.draw_texture_ex(texture, rl.Vector2(rect.x + (rect.width - height) / 2, qr_y),
                         0, height / texture.width, rl.WHITE)
    if self._setup_qr is not None:
      caption = rl.Rectangle(rect.x, qr_y + height, rect.width, caption_height)
      gui_label(caption, self._setup_url, font_size=28)
