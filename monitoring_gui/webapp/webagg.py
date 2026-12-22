"""Interactive matplotlib figures in the page (WebAgg embedded in the tornado server).

The figure lives on the server; the browser shows its frames and sends mouse/keyboard events
through a websocket (matplotlib's mpl.js), so the matplotlib toolbar works as on the desktop
(home, back, forward, pan, zoom, download) and mpl_connect callbacks run on the server.

    view = Interactive(vid)                       # a figure manager registered under `vid`
    view.figure ...; view.manager.resize(...); view.canvas.draw_idle()
    handlers()                                    # tornado routes: /mpl.js, /_images/, /ws/<vid>, /fig/<vid>/download.<fmt>

Frames and messages are always sent from the tornado loop (add_callback is thread-safe), so a figure
can be redrawn in a worker thread. Each view has a re-entrant lock held while it is redrawn and while
browser events are handled. Views without browser for IDLE_S are closed.

Follows matplotlib's example "embedding_webagg_sgskip.py".
"""
from __future__ import annotations

import base64
import collections
import io
import itertools
import json
import threading
import time
from pathlib import Path

import matplotlib
import tornado.web
import tornado.websocket
from matplotlib.backends.backend_webagg_core import FigureCanvasWebAggCore, FigureManagerWebAgg
from matplotlib.figure import Figure
from tornado.ioloop import IOLoop

IDLE_S = 30 * 60
MAX_VIEWS = 30
_VIEWS: collections.OrderedDict = collections.OrderedDict()      # vid -> Interactive
_LOCK = threading.Lock()
_NUM = itertools.count(1)                                         # matplotlib wants an integer figure number


class Interactive:
    def __init__(self, vid: str, dpi: int = 100):
        self.vid = vid
        self.figure = Figure(dpi=dpi)
        self.canvas = FigureCanvasWebAggCore(self.figure)
        self.manager = FigureManagerWebAgg(self.canvas, next(_NUM))
        self.lock = threading.RLock()
        self.last_seen = time.time()
        with _LOCK:
            _VIEWS[vid] = self
            _prune()

    def send(self, event_type: str, **kw):
        """A custom message to the browsers of this view (handled there by fig.handle_<event_type>)."""
        self.manager._send_event(event_type, **kw)

    def resize_to_figure(self):
        """Tell the browsers the canvas size after figure.set_size_inches."""
        self.manager.resize(*self.figure.bbox.size)


def get(vid: str) -> Interactive | None:
    with _LOCK:
        v = _VIEWS.get(vid)
        if v is not None:
            _VIEWS.move_to_end(vid)
            v.last_seen = time.time()
        return v


def _prune():
    now = time.time()
    for vid, v in list(_VIEWS.items()):
        if not v.manager.web_sockets and now - v.last_seen > IDLE_S:
            del _VIEWS[vid]
    while len(_VIEWS) > MAX_VIEWS:
        _VIEWS.popitem(last=False)


class MplJs(tornado.web.RequestHandler):
    def get(self):
        self.set_header("Content-Type", "application/javascript")
        self.finish(FigureManagerWebAgg.get_javascript())


class WebSocket(tornado.websocket.WebSocketHandler):
    supports_binary = True

    def open(self, vid):
        self.loop = IOLoop.current()
        self.view = get(vid)
        if self.view is None:
            self.close(4004, "no such figure (reload the page)")
            return
        with self.view.lock:
            self.view.manager.add_web_socket(self)
        self.set_nodelay(True)

    def on_close(self):
        v = getattr(self, "view", None)
        if v is not None:
            with v.lock:
                v.manager.web_sockets.discard(self)
            v.last_seen = time.time()

    def on_message(self, message):
        msg = json.loads(message)
        if msg["type"] == "supports_binary":
            self.supports_binary = msg["value"]
            return
        with self.view.lock:
            self.view.manager.handle_json(msg)

    # called by the manager, possibly from a worker thread
    def send_json(self, content):
        self.loop.add_callback(self._write, json.dumps(content), False)

    def send_binary(self, blob):
        if self.supports_binary:
            self.loop.add_callback(self._write, blob, True)
        else:
            uri = "data:image/png;base64," + base64.b64encode(blob).decode("ascii").replace("\n", "")
            self.loop.add_callback(self._write, uri, False)

    def _write(self, data, binary):
        try:
            self.write_message(data, binary=binary)
        except tornado.websocket.WebSocketClosedError:
            pass


class Download(tornado.web.RequestHandler):
    """The toolbar's download button: the figure as shown, in the chosen format."""
    TYPES = {"png": "image/png", "pdf": "application/pdf", "svg": "image/svg+xml", "eps": "application/postscript"}

    def get(self, vid, fmt):
        v = get(vid)
        if v is None or fmt not in self.TYPES:
            raise tornado.web.HTTPError(404)
        buf = io.BytesIO()
        with v.lock:
            v.figure.savefig(buf, format=fmt)
        self.set_header("Content-Type", self.TYPES[fmt])
        self.set_header("Content-Disposition", f'attachment; filename="{getattr(v, "name", "figure")}.{fmt}"')
        self.finish(buf.getvalue())


def handlers() -> list:
    images = Path(matplotlib.get_data_path(), "images")
    return [
        (r"/mpl\.js", MplJs),
        (r"/_images/(.*)", tornado.web.StaticFileHandler, {"path": str(images)}),
        (r"/mpl_css/(.*)", tornado.web.StaticFileHandler,
         {"path": str(Path(FigureManagerWebAgg.get_static_file_path(), "css"))}),
        (r"/ws/([A-Za-z0-9_-]+)", WebSocket),
        (r"/fig/([A-Za-z0-9_-]+)/download\.([a-z]+)", Download),
    ]
