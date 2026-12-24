"""Native settings for the offroad drive archive."""
from queue import Empty, SimpleQueue
from threading import Event, Thread

import raylib_nb as rl

from openpilot.common.params import Params
from openpilot.common.qrcode import make_texture
from openpilot.sunnypilot.system.drive_archive_auth import AUTH, CLIENT, archive_enabled, authorize, set_archive_enabled
from openpilot.system.ui.lib.multilang import tr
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
    self._scroller = Scroller([
      toggle_item_sp(initial_state=archive_enabled(), callback=set_archive_enabled, title=lambda: tr("Automatic YouTube Archival"),
                     description=lambda: tr("Upload privately while parked on unmetered Wi-Fi."),
                     enabled=lambda: AUTH.is_file() or archive_enabled()),
      button_item(lambda: tr("YouTube"), lambda: tr("Connect"), callback=self._connect,
                  enabled=lambda: not AUTH.exists() and CLIENT.is_file()
                  and (self._worker is None or not self._worker.is_alive())),
      text_item(lambda: tr("Status"), self._status_text),
    ], line_separator=True, spacing=0)

  def _status_text(self):
    if AUTH.is_file():
      return tr("YouTube connected")
    if not CLIENT.is_file():
      return tr("Device OAuth client required")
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

  def show_event(self):
    self._scroller.show_event()

  def _render(self, rect):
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
    height = min(270, rect.height / 2) if self._qr is not None else 0
    self._scroller.render(rl.Rectangle(rect.x, rect.y, rect.width, rect.height - height))
    if self._qr is not None:
      rl.draw_texture_ex(self._qr, rl.Vector2(rect.x + (rect.width - height) / 2, rect.y + rect.height - height),
                         0, height / self._qr.width, rl.WHITE)
