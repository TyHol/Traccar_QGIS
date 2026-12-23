# Copyright (C) 2026 TyHol
# SPDX-License-Identifier: GPL-2.0-or-later

"""
Integration tests for Traccar Live (QGIS plugin), run inside a real QGIS Python.

    QT_QPA_PLATFORM=offscreen  python-qgis-ltr.bat tests/test_plugin.py   (QGIS 3.x)
    QT_QPA_PLATFORM=offscreen  python-qgis.bat     tests/test_plugin.py   (QGIS 4.x)

A fake Traccar server (127.0.0.1, random port) serves three devices:
  1 "Phone A" — a fix every 30 s for the last 2 hours (moving)
  2 "Van 3"   — 20 fixes two days ago, nothing since
  3 "Spare"   — no fixes at all
Settings go to a temporary INI, never to the user's QGIS settings.
"""

import json
import os
import shutil
import sys
import tempfile
import threading
import time
import traceback
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
TMP = tempfile.mkdtemp(prefix="traccar_qgis_test_")

import faulthandler  # noqa: E402
faulthandler.dump_traceback_later(300, exit=True)   # never hang: show where it is stuck and stop

from qgis.PyQt.QtCore import QSettings, QCoreApplication, QDateTime  # noqa: E402
QSettings.setDefaultFormat(QSettings.Format.IniFormat if hasattr(QSettings, "Format") else QSettings.IniFormat)
QSettings.setPath(QSettings.Format.IniFormat if hasattr(QSettings, "Format") else QSettings.IniFormat,
                  QSettings.Scope.UserScope if hasattr(QSettings, "Scope") else QSettings.UserScope, TMP)

from qgis.testing import start_app            # noqa: E402
from qgis.testing.mocked import get_iface     # noqa: E402
from qgis.core import (                       # noqa: E402
    Qgis, QgsProject, QgsVectorLayer, QgsVectorFileWriter, QgsWkbTypes, QgsFeature,
    QgsCoordinateReferenceSystem, QgsCoordinateTransform,
)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
PKG = os.path.basename(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# ── Fake Traccar server ──────────────────────────────────────────────────────
NOW = datetime.now(timezone.utc).replace(microsecond=0)
USER, PWD = "test@example.com", "secret"  # pragma: allowlist secret  (fake server)
DEVICES = [{"id": 1, "name": "Phone A", "uniqueId": "352000000000001", "status": "online"},
           {"id": 2, "name": "Van 3", "uniqueId": "van3", "status": "offline"},
           {"id": 3, "name": "Spare", "uniqueId": "spare", "status": "unknown"}]
REQUESTS = []                              # GET paths the plugin asked for
DOWN = {"all": False, "route": False, "devices": set()}   # out of coverage: every / the route / these devices' requests fail


def _fix(dev, t, lon, lat, i):
    return {"id": dev * 100000 + i, "deviceId": dev, "fixTime": t.strftime("%Y-%m-%dT%H:%M:%S.000+00:00"),
            "latitude": lat, "longitude": lon, "altitude": 90.0 + i % 5, "speed": 2.5,
            "course": 45.0, "accuracy": 6.0, "address": None,
            "attributes": {"batteryLevel": 81, "motion": True}}


OSMAND = []                                # fixes received on the OsmAnd port
W3W_KEY, W3W_CALLS = "w3w-test-key", []   # pragma: allowlist secret  (fake what3words API)
POS = {1: [], 2: [], 3: []}
for i in range(240):                                   # last 2 h, every 30 s
    t = NOW - timedelta(seconds=30 * (239 - i))
    POS[1].append(_fix(1, t, -6.33 + i * 0.0001, 53.355 + i * 0.00005, i))
VAN_START = NOW - timedelta(days=2)
for i in range(20):                                    # two days ago, 10 minutes
    POS[2].append(_fix(2, VAN_START + timedelta(seconds=30 * i), -6.25 + i * 0.0002, 53.35, i))


def _p(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


GEOFENCES = [   # one made in Traccar (own colour), one sent from QGIS before
    {"id": 7, "name": "Lake sector", "description": "", "calendarId": 0,
     "area": "POLYGON ((53.36 -6.34, 53.37 -6.34, 53.37 -6.32, 53.36 -6.32, 53.36 -6.34))",
     "attributes": {"color": "#1565c0"}},
    {"id": 8, "name": "Trail", "description": "", "calendarId": 0,
     "area": "LINESTRING (53.35 -6.30, 53.355 -6.29)", "attributes": {"createdByTraccarLiveQgis": True}},
]
# Seconds until a sent point is stored, after the reply (Traccar holds new fixes about 3 s; -1: never), and
# that the next /api/positions reply is held back
SLOW = {"store": 0.0, "reply": 0.0}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _authed(self):
        import base64
        if self.headers.get("Authorization", "") == "Basic " + base64.b64encode(
                ("%s:%s" % (USER, PWD)).encode()).decode():
            return True
        self.send_response(401)
        self.end_headers()
        return False

    def _body(self):
        return json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"null")

    def do_POST(self):
        if not self._authed():
            return
        if self.path == "/api/geofences":
            g = dict(self._body(), id=max([g["id"] for g in GEOFENCES] + [0]) + 1)
            GEOFENCES.append(g)
            self._json(200, g)
        elif self.path == "/api/devices":
            dev = dict(self._body(), id=max(x["id"] for x in DEVICES) + 1, status="unknown")
            DEVICES.append(dev)
            POS[dev["id"]] = []
            self._json(200, dev)
        else:
            self._json(404, {})

    def do_PUT(self):
        if not self._authed():
            return
        gid = int(self.path.rsplit("/", 1)[-1]) if self.path.startswith("/api/geofences/") else None
        for i, g in enumerate(GEOFENCES):
            if g["id"] == gid:
                GEOFENCES[i] = self._body()
                self._json(200, GEOFENCES[i])
                return
        self._json(404, {})

    def do_DELETE(self):
        if not self._authed():
            return
        num = int(self.path.rsplit("/", 1)[-1])
        if self.path.startswith("/api/devices/"):
            DEVICES[:] = [x for x in DEVICES if x["id"] != num]
        else:
            GEOFENCES[:] = [g for g in GEOFENCES if g["id"] != num]
        self.send_response(204)
        self.end_headers()

    def do_GET(self):
        if self.path.startswith("/v3/convert-to-3wa"):          # fake what3words API
            W3W_CALLS.append(self.path)
            if self.headers.get("X-Api-Key") != W3W_KEY:
                self._json(401, {"error": {"code": "InvalidKey", "message": "Authentication failed; invalid API key"}})
            else:
                self._json(200, {"words": "filled.count.soap"})
            return
        if self.path.startswith("/osmand/"):                   # Traccar's OsmAnd port: no login
            q = parse_qs(urlparse(self.path).query)
            dev = next((x for x in DEVICES if x.get("uniqueId") == q.get("id", [""])[0]), None)
            if dev is None:
                self._json(400, {})
                return
            OSMAND.append(q)

            def store():
                at = datetime.fromtimestamp(int(q["timestamp"][0]), timezone.utc)
                fixes = POS.setdefault(dev["id"], [])
                fixes.append(_fix(dev["id"], at, float(q["lon"][0]), float(q["lat"][0]), len(fixes)))
            if SLOW["store"] == 0:
                store()
            elif SLOW["store"] > 0:
                threading.Timer(SLOW["store"], store).start()
            self._json(200, {})
            return
        if not self._authed():
            return
        u = urlparse(self.path)
        q = parse_qs(u.query)
        REQUESTS.append(u.path)
        if DOWN["all"] or (DOWN["route"] and u.path == "/api/reports/route") or (
                u.path == "/api/positions" and "deviceId" in q and int(q["deviceId"][0]) in DOWN["devices"]):
            self.send_response(503)
            self.end_headers()
            return
        if u.path == "/api/geofences":
            body = GEOFENCES
        elif u.path == "/api/reports/route":       # every requested device's fixes in one reply
            frm, to = _p(q["from"][0]), _p(q["to"][0])
            body = [pos for d in q.get("deviceId", []) for pos in POS.get(int(d), []) if frm <= _p(pos["fixTime"]) <= to]
        elif u.path == "/api/groups":
            body = [{"id": 4, "name": "Search teams"}]
        elif u.path == "/api/calendars":
            body = [{"id": 9, "name": "Operation hours"}]
        elif u.path == "/api/devices":
            body = DEVICES
        elif u.path == "/api/positions" and "deviceId" in q:
            d = int(q["deviceId"][0])
            frm, to = _p(q["from"][0]), _p(q["to"][0])
            body = [p for p in POS.get(d, []) if frm <= _p(p["fixTime"]) <= to]
        elif u.path == "/api/positions":
            body = [v[-1] for k, v in POS.items() if v and any(x["id"] == k for x in DEVICES)]
            pause, SLOW["reply"] = SLOW["reply"], 0.0
            time.sleep(pause)
        else:
            self.send_response(404)
            self.end_headers()
            return
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
URL = "http://127.0.0.1:%d" % server.server_address[1]

# ── Harness ──────────────────────────────────────────────────────────────────
start_app()
from qgis.core import QgsApplication  # noqa: E402
QgsApplication.authManager().setMasterPassword("test-master", True)   # temporary auth DB of the test app
IFACE = get_iface()
RESULTS = []


def flush_deletes():
    from qgis.PyQt.QtCore import QEvent
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete
                                      if hasattr(QEvent, "Type") else QEvent.DeferredDelete)


def wait(cond, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        QCoreApplication.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return cond()


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))


def test(fn):
    try:
        fn()
    except Exception:
        RESULTS.append((fn.__name__, False, traceback.format_exc().strip().splitlines()[-1]))
        traceback.print_exc()
    return fn


mod = __import__(PKG + ".traccar_live", fromlist=["*"])
plugin = __import__(PKG, fromlist=["classFactory"]).classFactory(IFACE)
plugin.initGui()
LIVE_DEFAULT = plugin.cfg["live_on"]
plugin.cfg["live_on"] = False               # tests start Live themselves
plugin.set_login(URL, USER, "wrong")


def load(minutes=None):
    if minutes is not None:
        plugin.cfg["window_minutes"] = minutes
    plugin.reload_window()
    return wait(lambda: not plugin.loading)


def feats(lyr):
    return list(lyr.getFeatures())


def add(lyr):
    QgsProject.instance().addMapLayer(lyr)
    return lyr


# ── Tests ────────────────────────────────────────────────────────────────────

@test
def t01_wrong_password():
    load(180)
    check("wrong password → one clear error, nothing loaded",
          "401" in plugin.last_error and plugin.win is None, plugin.last_error)


@test
def t02_load_last_3h():
    plugin.set_login(URL, USER, PWD)
    ok = load(180)
    check("load finishes", ok)
    check("3 devices", len(plugin.devices) == 3, len(plugin.devices))
    check("Phone A: 240 fixes in last 3 h", len(plugin.tracks.get(1, [])) == 240,
          len(plugin.tracks.get(1, [])))
    check("Van 3 / Spare: no fixes in window", 2 not in plugin.tracks and 3 not in plugin.tracks)
    check("moving window → markers at latest fix (Phone A + Van 3)",
          set(plugin.marker_pos) == {1, 2}, sorted(plugin.marker_pos))
    rows = {r["name"]: r for r in plugin.device_rows}
    check("device list: 3 rows, Spare says 'no fixes'",
          len(rows) == 3 and rows["Spare"]["span"] == "no fixes in window")
    check("Phone A fresh, Van 3 stale", rows["Phone A"]["fresh"] and not rows["Van 3"]["fresh"])


@test
def t02a_one_route_request_and_live_default():
    REQUESTS.clear()
    load(180)
    route = [r for r in REQUESTS if r == "/api/reports/route"]
    per_dev = [r for r in REQUESTS if r == "/api/positions"]
    check("a window loads with one route report for all devices (not one request per device)",
          len(route) == 1 and len(per_dev) == 1 and len(plugin.tracks.get(1, [])) == 240, REQUESTS)
    check("Live is on by default (remembered)", LIVE_DEFAULT is True)
    plugin.open_main()
    d = plugin.dock
    plugin.cfg["live_on"] = True
    plugin._panel_opened(True)
    check("…and starts when the panel opens (login saved)", plugin.live)
    d.refresh()
    check("Refresh hidden while Live runs; 'Clear map'",
          not d.refresh_btn.isVisibleTo(d) and d.clear_btn.text() == "Clear map")
    plugin.set_live(False)
    wait(lambda: not plugin.loading)            # the load Live started finishes before the next tests
    d.refresh()
    check("Live off: remembered, Refresh shown again", plugin.cfg["live_on"] is False and d.refresh_btn.isVisibleTo(d))
    sd = mod.SettingsDialog(plugin, IFACE.mainWindow(), 2)
    check("Settings: Connection, Layers, Incident (From feature + Tag), Advanced",
          [sd.tabs.tabText(i) for i in range(sd.tabs.count())] == ["Connection", "Layers", "Incident", "Advanced"]
          and sd.tabs.widget(2).isAncestorOf(sd.ev_combo) and sd.tabs.widget(2).isAncestorOf(sd.tag_chk),
          [sd.tabs.tabText(i) for i in range(sd.tabs.count())])
    lay = sd.tabs.widget(1).widget().layout()
    check("Layers: Automatic saving comes first", lay.itemAt(0).widget().isAncestorOf(sd.auto_save_chk))
    sd._closed = True
    sd.deleteLater()
    flush_deletes()


@test
def t02b_drawn_on_map_by_default():
    from qgis.PyQt.QtGui import QImage, QPainter
    prj = QgsProject.instance()
    check("default live view = drawn on the map", plugin.cfg["live_view"] == "canvas")
    check("drawn on map: no Temp layers, no group",
          not plugin._mk_id and prj.layerTreeRoot().findGroup(mod.GROUP_NAME) is None)
    canvas = IFACE.mapCanvas()
    item = plugin._item
    check("drawn on map: one canvas item with 2 markers + 1 track",
          item is not None and item in canvas.scene().items()
          and len(item.markers) == 2 and len(item.tracks) == 1)

    win = IFACE.mainWindow()
    win.resize(500, 500)
    win.setCentralWidget(canvas)
    win.show()
    canvas.setDestinationCrs(QgsCoordinateReferenceSystem("EPSG:2157"))   # Irish Transverse Mercator
    wait(lambda: False, 0.3)
    plugin.zoom_to_all()
    wait(lambda: False, 0.3)

    fmt = QImage.Format.Format_ARGB32 if hasattr(QImage, "Format") else QImage.Format_ARGB32
    sz = canvas.viewport().size()
    img = QImage(sz.width(), sz.height(), fmt)
    img.fill(0)
    painter = QPainter(img)
    item.paint(painter)
    painter.end()
    drawn = sum(1 for x in range(0, img.width(), 2) for y in range(0, img.height(), 2)
                if (img.pixel(x, y) >> 24) & 0xFF)
    check("drawn on map: tracks and markers actually paint (map CRS EPSG:2157)", drawn > 200, drawn)

    m = [mm for mm in item.markers if mm["label"] == "Phone A"][0]
    q = canvas.getCoordinateTransform().transform(m["pt"])
    tip = plugin.marker_tip_at(q.x() + 4, q.y() - 3)
    check("hover over a marker → tooltip with name, age, speed, battery",
          tip.startswith("Phone A") and "ago" in tip and "km/h" in tip and "battery 81%" in tip, tip)
    check("hover away from markers → no tooltip", plugin.marker_tip_at(q.x() + 60, q.y() + 60) == "")

    plugin.set_show("show_labels", False)
    plugin.set_show("show_accuracy", True)
    check("toggles apply to the drawing", item.show_labels is False and item.show_accuracy is True)
    plugin.set_show("show_labels", True)
    plugin.set_show("show_accuracy", False)


def click(x, y, dx=0):
    """A left click on the map at canvas pixel (x, y); dx: dragged that far."""
    from qgis.PyQt.QtCore import QPoint, Qt
    from qgis.PyQt.QtTest import QTest
    vp, left = IFACE.mapCanvas().viewport(), mod._e(Qt, "MouseButton", "LeftButton")
    none = mod._e(Qt, "KeyboardModifier", "NoModifier")
    QTest.mousePress(vp, left, none, QPoint(int(round(x)), int(round(y))))
    QTest.mouseRelease(vp, left, none, QPoint(int(round(x + dx)), int(round(y))))
    wait(lambda: False, 0.1)


@test
def t02b2_click_for_track():
    canvas, item = IFACE.mapCanvas(), plugin._item
    ring = lambda: len(plugin._rings) == 2 and all(m.isVisible() for m in plugin._rings)  # noqa: E731

    def at(name):
        m = [mm for mm in item.markers if mm["label"] == name][0]
        return canvas.getCoordinateTransform().transform(m["pt"])
    old = canvas.mapTool()
    canvas.unsetMapTool(old) if old is not None else None
    q = at("Phone A")
    click(q.x(), q.y())
    check("All tracks on (default): a click changes nothing", plugin.selected is None and len(item.tracks) == 1)
    plugin.dock.chk_tracks.setChecked(False)
    check("'All tracks' off: no tracks until a device is clicked", plugin.dock.chk_tracks.text() == "All tracks"
          and plugin.cfg["show_tracks"] is False and not item.tracks and not ring())
    check("the tooltip says so", "Click for its track" in plugin.marker_tip_at(q.x(), q.y()))
    click(q.x() + 3, q.y() - 2)
    check("click a device: its track and a ring", plugin.selected == 1 and len(item.tracks) == 1 and ring()
          and item.tracks[0][0].name().upper() == "#1166FF", plugin.selected)
    plugin.poll_live()
    wait(lambda: False, 1)
    check("a Live update keeps it", plugin.selected == 1 and len(item.tracks) == 1 and ring())
    click(5, 5, dx=80)
    check("dragging the map keeps it", plugin.selected == 1)
    click(5, 5)
    check("click anywhere else: track and ring go", plugin.selected is None and not item.tracks and not ring())
    click(q.x(), q.y())
    click(q.x(), q.y())
    check("click the device again: they go too", plugin.selected is None and not item.tracks)
    # Van 3: an old fix, no track in this window
    v = at("Van 3")
    click(v.x(), v.y())
    check("a device without a track in the window: the ring only", plugin.selected == 2 and not item.tracks and ring())
    van = [m for m in item.markers if m["label"] == "Van 3"][0]
    check("an old fix keeps its device's colour", van["color"].name().upper() == "#AA00CC" and not van["fresh"])
    q = at("Phone A")
    click(q.x(), q.y())
    check("click another device: switches to it", plugin.selected == 1 and len(item.tracks) == 1)
    # clicks that are for the map tool
    class Edit(mod.QgsMapTool):
        def flags(self):
            return mod._TOOL_EDIT
    tool = Edit(canvas)
    canvas.setMapTool(tool)
    click(5, 5)
    check("clicks while editing don't hide it", plugin.selected == 1)
    canvas.unsetMapTool(tool)
    plugin.start_tool("area")
    click(5, 5)
    check("…nor while adding to Traccar", plugin.selected == 1)
    canvas.unsetMapTool(canvas.mapTool())
    plugin.set_device_shown(1, False) if hasattr(plugin, "set_device_shown") else plugin.hide_all()
    check("hiding the device deselects it", plugin.selected is None and not ring())
    plugin.show_all()
    plugin.select_device(1)
    plugin.set_live_view("layers")
    tkl = QgsProject.instance().mapLayer(plugin._tk_id)
    node = QgsProject.instance().layerTreeRoot().findLayer(plugin._tk_id)
    check("temporary layers: just its track", tkl.featureCount() == 1 and node.itemVisibilityChecked() and ring())
    plugin.select_device(None)
    check("…and none once it's deselected", tkl.featureCount() == 0)
    plugin.set_live_view("canvas")
    n = len(plugin.tracks[1])
    plugin.dock.chk_tracks.setChecked(True)
    check("'All tracks' on again: every track; nothing was unloaded", len(plugin._item.tracks) == 1
          and plugin.cfg["show_tracks"] is True and len(plugin.tracks[1]) == n and n > 200)


@test
def t02c_switch_to_layers():
    plugin.set_live_view("layers")
    prj = QgsProject.instance()
    check("switch to temporary layers: canvas item removed, Temp layers added",
          plugin._item is None and prj.mapLayer(plugin._mk_id) is not None)


@test
def t03_overlay_layers():
    prj = QgsProject.instance()
    mk, tk = prj.mapLayer(plugin._mk_id), prj.mapLayer(plugin._tk_id)
    check("overlay layers exist in 'Traccar (live)' group",
          mk is not None and tk is not None and prj.layerTreeRoot().findGroup(mod.GROUP_NAME) is not None)
    check("overlay layers named Temp Markers / Temp Tracks",
          mk.name() == "Temp Markers" and tk.name() == "Temp Tracks", (mk.name(), tk.name()))
    check("overlay not saved / no scratch prompt",
          str(mk.customProperty("skipMemoryLayersCheck")) == "1" and mk.providerType() == "memory")
    check("markers: 2 features", mk.featureCount() == 2, mk.featureCount())
    lines = feats(tk)
    check("tracks: 1 line, 240 vertices", len(lines) == 1 and len(list(lines[0].geometry().vertices())) == 240)
    v0 = next(lines[0].geometry().vertices())
    check("track vertex M = fix time (epoch s)", abs(v0.m() - _p(POS[1][0]["fixTime"]).timestamp()) < 1,
          (v0.m(), POS[1][0]["fixTime"]))


@test
def t04_toggles():
    prj = QgsProject.instance()
    mk = prj.mapLayer(plugin._mk_id)
    plugin.set_show("show_labels", False)
    check("labels toggle", mk.labelsEnabled() is False)
    plugin.set_show("show_labels", True)
    plugin.set_show("show_accuracy", True)
    check("accuracy circles add a symbol layer", mk.renderer().symbol().symbolLayerCount() == 2)
    plugin.set_show("show_accuracy", False)
    plugin.set_show("show_markers", False)
    node = prj.layerTreeRoot().findLayer(plugin._mk_id)
    check("markers toggle hides layer", node is not None and not node.itemVisibilityChecked())
    plugin.set_show("show_markers", True)


@test
def t05_window_1h():
    load(60)
    n = len(plugin.tracks.get(1, []))
    check("Last 1 hour: ~120 fixes", 118 <= n <= 121, n)


GPKG = os.path.join(TMP, "traccar.gpkg")
GPKG_ITM = os.path.join(TMP, "traccar_irish_grid.gpkg")


@test
def t06_template_gpkg():
    pts, trk, err = mod.create_template_gpkg(GPKG)
    check("template GeoPackage: 2 layers, no errors", pts is not None and trk is not None and not err, err)
    check("tracks table is LineStringZM",
          QgsWkbTypes.hasZ(trk.wkbType()) and QgsWkbTypes.hasM(trk.wkbType()))
    gfp, gfl, err2 = mod.create_geofence_tables(GPKG)
    check("template GeoPackage: geofence polygon and line tables added",
          gfp is not None and gfl is not None and not err2
          and gfp.geometryType() == mod._GEOM_POLY and gfl.geometryType() == mod._GEOM_LINE
          and "geofence_id" in gfp.fields().names(), err2)
    add(pts).setName("pts")
    add(trk).setName("trk")
    plugin.cfg.update(points_layer_id=pts.id(), tracks_layer_id=trk.id(), points_mode=0, tracks_mode=0)


@test
def t06b_default_gpkg_in_project_home():
    home = os.path.join(TMP, "project home")
    os.makedirs(home, exist_ok=True)
    QgsProject.instance().setPresetHomePath(home)
    first = mod.default_gpkg_path()
    check("New GeoPackage suggests traccar.gpkg in the project home",
          first == os.path.join(home, "traccar.gpkg"), first)
    open(first, "w").close()
    second = mod.default_gpkg_path()
    check("existing traccar.gpkg is never offered again",
          second == os.path.join(home, "traccar_2.gpkg"), second)
    QgsProject.instance().setPresetHomePath("")


@test
def t07_save_latest_positions():
    lyr = QgsProject.instance().mapLayer(plugin.cfg["points_layer_id"])
    plugin.save_positions()
    fs = {f["name"]: f for f in feats(lyr)}
    check("latest fix per device → 2 points", len(fs) == 2, sorted(fs))
    a = fs["Phone A"]
    exp = POS[1][-1]
    qdt = a["fix_time"]
    got = datetime.fromtimestamp(qdt.toMSecsSinceEpoch() / 1000, timezone.utc) if isinstance(qdt, QDateTime) else None
    check("fix_time stored as UTC date/time", got is not None and abs((got - _p(exp["fixTime"])).total_seconds()) < 1,
          (qdt, exp["fixTime"]))
    check("fix_local text has offset", str(a["fix_local"]).count("UTC") == 1, a["fix_local"])
    check("device_id / battery / speed", a["device_id"] == 1 and a["battery"] == 81
          and abs(a["speed_kmh"] - 4.6) < 0.05)
    pt = a.geometry().asPoint()
    check("geometry = fix position", abs(pt.x() - exp["longitude"]) < 1e-7 and abs(pt.y() - exp["latitude"]) < 1e-7)
    check("layer not left in edit mode", not lyr.isEditable())


@test
def t08_save_every_fix():
    lyr = QgsProject.instance().mapLayer(plugin.cfg["points_layer_id"])
    before = lyr.featureCount()
    plugin.cfg["points_mode"] = 1
    plugin.save_positions()
    n = lyr.featureCount() - before
    check("every fix in window → one point per fix", n == len(plugin.tracks[1]), (n, len(plugin.tracks[1])))
    plugin.cfg["points_mode"] = 0


@test
def t09_save_tracks_add_then_keep():
    lyr = QgsProject.instance().mapLayer(plugin.cfg["tracks_layer_id"])
    plugin.save_tracks()
    plugin.save_tracks()
    check("add mode: 2 saves → 2 tracks", lyr.featureCount() == 2, lyr.featureCount())
    f = feats(lyr)[0]
    g = f.geometry()
    check("saved track keeps Z and M", QgsWkbTypes.hasZ(g.wkbType()) and QgsWkbTypes.hasM(g.wkbType()))
    check("n_points = fixes in window", f["n_points"] == len(plugin.tracks[1]), f["n_points"])
    st = f["start_time"]
    st = datetime.fromtimestamp(st.toMSecsSinceEpoch() / 1000, timezone.utc)
    check("start_time = first fix", abs((st - plugin.tracks[1][0]["_t"]).total_seconds()) < 1)
    plugin.cfg["tracks_mode"] = 1
    plugin.save_tracks()
    check("keep most recent: back to 1 track", lyr.featureCount() == 1, lyr.featureCount())
    plugin.cfg["tracks_mode"] = 0


@test
def t10_reprojection_irish_grid():
    pts, trk, err = mod.create_template_gpkg(GPKG_ITM, "EPSG:29903")
    add(pts)
    add(trk)
    plugin.cfg.update(points_layer_id=pts.id(), tracks_layer_id=trk.id())
    plugin.save_positions()
    plugin.save_tracks()
    back = QgsCoordinateTransform(pts.crs(), QgsCoordinateReferenceSystem("EPSG:4326"), QgsProject.instance())
    f = [x for x in feats(pts) if x["device_id"] == 1][0]
    ll = back.transform(f.geometry().asPoint())
    exp = POS[1][-1]
    check("Irish Grid layer: point reprojected correctly",
          abs(ll.x() - exp["longitude"]) < 1e-5 and abs(ll.y() - exp["latitude"]) < 1e-5, (ll.x(), ll.y()))
    x0 = next(feats(trk)[0].geometry().vertices()).x()
    check("Irish Grid layer: track in metres, not degrees", x0 > 1000, x0)


@test
def t11_qfield_style_layer_title_and_tag():
    # Like QField's built-in Tracks layer: 2D LineString, a 'title' text field and 'tag', EPSG:2157
    path = os.path.join(TMP, "qfield_like.gpkg")
    tmp = QgsVectorLayer("LineString?crs=EPSG:2157&field=title:string(80)&field=tag:string(40)"
                         "&field=timestamp:datetime", "t", "memory")
    o = QgsVectorFileWriter.SaveVectorOptions()
    o.driverName, o.layerName = "GPKG", "tracks"
    QgsVectorFileWriter.writeAsVectorFormatV3(tmp, path, QgsProject.instance().transformContext(), o)
    lyr = add(QgsVectorLayer(path + "|layername=tracks", "Tracks", "ogr"))
    plugin.cfg.update(tracks_layer_id=lyr.id(), tracks_name_field="title", tracks_mode=1,
                      tag_enabled=True, tag_text="FIRE-1", tag_field="tag")
    plugin.save_tracks()
    plugin.save_tracks()
    fs = feats(lyr)
    check("2D layer: Z/M dropped, line saved", len(fs) == 1 and not QgsWkbTypes.hasM(fs[0].geometry().wkbType()))
    check("device name → title", fs and fs[0]["title"] == "Phone A", fs and fs[0]["title"])
    check("keep most recent matches by name (no device_id field)", len(fs) == 1, len(fs))
    check("tag written", fs and fs[0]["tag"] == "FIRE-1", fs and fs[0]["tag"])
    plugin.cfg.update(tag_enabled=False, tracks_mode=0, tracks_name_field="")


@test
def t12_edit_session_respected():
    lyr = QgsProject.instance().mapLayer(plugin.cfg["points_layer_id"])
    lyr.startEditing()
    before = lyr.featureCount()
    plugin.save_positions()
    check("layer already in edit mode: features go into the edit buffer, not committed",
          lyr.isEditable() and lyr.featureCount() == before + 2)
    lyr.rollBack()


@test
def t13_custom_past_window():
    def loc(d):
        return d.astimezone().strftime("%Y-%m-%d %H:%M")
    plugin.cfg.update(window_minutes=-1, custom_from=loc(VAN_START - timedelta(minutes=5)),
                      custom_to=loc(VAN_START + timedelta(minutes=30)))
    ok = load()
    w = plugin.win
    check("custom past window loads", ok and w is not None and not w["moving"])
    check("Van 3: 20 fixes, Phone A none", len(plugin.tracks.get(2, [])) == 20 and 1 not in plugin.tracks)
    check("past window → marker at last fix in window", set(plugin.marker_pos) == {2}
          and plugin.marker_pos[2]["id"] == POS[2][-1]["id"])


@test
def t14_from_feature_with_tag():
    ev = add(QgsVectorLayer("Point?crs=EPSG:4326&field=ref:string&field=start:datetime&field=end:datetime",
                            "incidents", "memory"))
    f = QgsFeature(ev.fields())
    f.setAttributes(["INC-7",
                     QDateTime.fromMSecsSinceEpoch(int((VAN_START - timedelta(minutes=1)).timestamp() * 1000)),
                     QDateTime.fromMSecsSinceEpoch(int((VAN_START + timedelta(minutes=20)).timestamp() * 1000))])
    ev.dataProvider().addFeatures([f])
    plugin.cfg.update(window_minutes=-2, event_layer_id=ev.id(), event_display_field="ref",
                      event_start_field="start", event_end_field="end", feature_span=0,
                      tag_from_feature=True, tag_enabled=True, tag_field="tag", tag_text="X")
    lst = plugin.event_features()
    plugin.cfg["event_feature_fid"] = lst[0]["fid"]
    check("feature list label", lst and lst[0]["label"].startswith("INC-7  ("), lst and lst[0]["label"])
    ok = load()
    check("from-feature window loads Van 3", ok and len(plugin.tracks.get(2, [])) == 20)
    check("feature display value becomes the tag", plugin.win and plugin.win["tag"] == "INC-7")
    trk = QgsProject.instance().mapLayer(plugin.cfg["tracks_layer_id"])
    plugin.save_tracks()
    last = sorted(feats(trk), key=lambda x: x.id())[-1]
    check("saved track tagged INC-7", last["tag"] == "INC-7", last["tag"])
    plugin.cfg.update(tag_enabled=False, tag_from_feature=False)


@test
def t14b_device_colours():
    three = mod._assign_colors({1: "Phone A", 2: "Van 3", 3: "Spare"})
    check("device colours match the QField plugin", list(three.values()) == ["#1166FF", "#AA00CC", "#00CC22"], three)
    teams = {7 * n: "Team %d" % n for n in range(1, 17)}
    cols = mod._assign_colors(teams)
    after = mod._assign_colors({**teams, 1000: "Late"})
    check("16 devices: 16 different colours; one added later changes none of them",
          len(set(cols.values())) == 16 and all(after[d] == c for d, c in cols.items()), cols)
    load(180)
    rows = {r["name"]: r["color"] for r in plugin.device_rows}
    check("the device list uses them", rows.get("Phone A") == "#1166FF" and len(set(rows.values())) == len(rows), rows)


@test
def t15_live_poll_appends_and_trims():
    load(60)
    n0 = len(plugin.tracks[1])
    new = _fix(1, datetime.now(timezone.utc) + timedelta(seconds=1), -6.31, 53.365, 999)
    POS[1].append(new)
    plugin.poll_live()
    wait(lambda: len(plugin.tracks.get(1, [])) != n0, 5)
    check("Live: new fix appended", plugin.tracks[1][-1]["id"] == new["id"], len(plugin.tracks[1]))
    plugin.win["trim"] = 30          # pretend the window shrank → older fixes must drop
    plugin.poll_live()
    wait(lambda: len(plugin.tracks[1]) < 100, 5)
    n = len(plugin.tracks[1])
    check("Live: moving window drops fixes that fell out", 58 <= n <= 63, n)


@test
def t16_dialogs():
    plugin.cfg["window_minutes"] = 60
    plugin.open_main()
    d = plugin.dock
    wait(lambda: False, 0.2)
    from qgis.gui import QgsDockWidget
    check("main panel opens as a dock widget", isinstance(d, QgsDockWidget) and d.isVisible()
          and plugin.act_open.isChecked())
    check("device table filled", d.table.rowCount() == 3, d.table.rowCount())
    check("saves-to line shows layers", "Positions →" in d.saves_to_lbl.text())
    plugin.set_live(True)
    check("Live button and toolbar action in sync", d.live_btn.isChecked() and plugin.act_live.isChecked()
          and plugin.timer.isActive())
    plugin.act_open.setChecked(False)
    check("toolbar button hides the panel", not d.isUserVisible())
    check("closing the window keeps Live running", plugin.live and plugin.timer.isActive())
    plugin.set_live(False)
    from qgis.PyQt.QtWidgets import QDialog
    orig_exec = QDialog.exec
    QDialog.exec = lambda self: 0          # "Cancel" straight away
    try:
        before = len(IFACE.mainWindow().findChildren(mod.SettingsDialog))
        for _ in range(3):
            plugin.open_settings(1)
        flush_deletes()
        after = len(IFACE.mainWindow().findChildren(mod.SettingsDialog))
        check("Settings windows are deleted after closing (no leak)", after == before, (before, after))
    finally:
        QDialog.exec = orig_exec
    s = mod.SettingsDialog(plugin, IFACE.mainWindow(), 1)
    v = s.values()
    check("settings dialog round-trips values", v["points_layer_id"] == plugin.cfg["points_layer_id"]
          and v["server_url"] == URL and v["live_view"] == plugin.cfg["live_view"])
    s.deleteLater()
    flush_deletes()
    orig = QDialog.exec
    QDialog.exec = lambda self: 0
    try:
        plugin.show_help()
        check("help opens", True)
    finally:
        QDialog.exec = orig


@test
def t16b_per_device_show_hide():
    plugin.cfg["window_minutes"] = 180
    plugin.set_live_view("canvas")
    wait(lambda: not plugin.loading)           # the load started by ▶ Live in t16
    load(180)
    plugin.open_main()
    d = plugin.dock
    item = plugin._item
    r = [i for i, row in enumerate(d._rows) if row["name"] == "Phone A"][0]
    d.table.item(r, 0).setCheckState(mod._UNCHECKED)        # untick Phone A in the list
    wait(lambda: 1 in plugin.hidden_ids(), 2)
    check("unticking a device hides it on the map",
          [m["label"] for m in item.markers] == ["Van 3"] and not item.tracks, [m["label"] for m in item.markers])
    check("hidden devices remembered in the settings",
          QSettings().value("TraccarLive/hidden_devices") == "1", QSettings().value("TraccarLive/hidden_devices"))
    check("device list says how many are shown", "2 of 3 shown" in d.devices_lbl.text()
          and d.table.item(r, 0).checkState() == mod._UNCHECKED, d.devices_lbl.text())
    plugin.cfg["points_mode"] = 0
    lyr = QgsProject.instance().mapLayer(plugin.cfg["points_layer_id"])
    before = lyr.featureCount()
    plugin.save_positions()
    check("Save positions skips hidden devices", lyr.featureCount() - before == 1, lyr.featureCount() - before)
    plugin.save_positions(only=1)
    added = sorted(feats(lyr), key=lambda x: x.id())[-1]
    check("save one device (even hidden) from its menu", added["device_id"] == 1, added["device_id"])
    from qgis.PyQt.QtWidgets import QMenu
    shown = []
    orig_exec = QMenu.exec
    QMenu.exec = lambda self, *a: shown.extend(x.text() for x in self.actions())
    try:
        d._device_menu(r)
    finally:
        QMenu.exec = orig_exec
    check("⋯ menu: zoom, show only, show all, save to file, save to layers",
          any("Save to file" in t for t in shown) and any("Show only" in t for t in shown), shown)
    plugin.show_only(2)
    check("show only this device", plugin.hidden_ids() == {1, 3}, plugin.hidden_ids())
    check("'Devices' checkbox partial when some are hidden", d.devices_lbl.checkState() == mod._PARTIAL)
    d.devices_lbl.click()
    check("'Devices' checkbox: click → all shown", not plugin.hidden_ids()
          and d.devices_lbl.checkState() == mod._CHECKED, plugin.hidden_ids())
    d.devices_lbl.click()
    check("'Devices' checkbox: click again → none shown", plugin.hidden_ids() == {1, 2, 3}
          and d.devices_lbl.checkState() == mod._UNCHECKED and not plugin._item.markers, plugin.hidden_ids())
    plugin.show_all()
    check("show all devices", not plugin.hidden_ids() and len(plugin._item.markers) == 2,
          (plugin.hidden_ids(), [m["label"] for m in plugin._item.markers], plugin.play_t, plugin.loading))


@test
def t16c_export_device_files():
    import csv as _csv
    import xml.etree.ElementTree as ET  # nosec B405 - parses the file this test just wrote
    n = len(plugin.tracks[1])
    gpx = os.path.join(TMP, "phone a.gpx")
    ok, msg = plugin.export_device(1, gpx)
    root = ET.parse(gpx).getroot()  # nosec B314
    ns = {"g": "http://www.topografix.com/GPX/1/1"}
    pts = root.findall(".//g:trkpt", ns)
    check("GPX: one track with every fix, times and elevation", ok and len(pts) == n
          and pts[0].find("g:time", ns).text.endswith("Z") and pts[0].find("g:ele", ns) is not None, msg)
    check("GPX: waypoint at the last fix, named after the device",
          root.find("g:wpt/g:name", ns).text == "Phone A")
    csvp = os.path.join(TMP, "phone_a.csv")
    ok, msg = plugin.export_device(1, csvp)
    with open(csvp, encoding="utf-8-sig", newline="") as fh:
        rows = list(_csv.DictReader(fh))
    check("CSV: one row per fix with lat/lon", ok and len(rows) == n and rows[0]["name"] == "Phone A"
          and float(rows[0]["latitude"]) == plugin.tracks[1][0]["latitude"], msg)
    check("CSV: the positions layer's field names (as Export to a file)",
          {f for f, _t in mod.POINT_SCHEMA if f != "tag"} <= set(rows[0]), list(rows[0]))
    gp = os.path.join(TMP, "phone_a.gpkg")
    ok, msg = plugin.export_device(1, gp)
    p_l = QgsVectorLayer(gp + "|layername=traccar_points", "p", "ogr")
    t_l = QgsVectorLayer(gp + "|layername=traccar_tracks", "t", "ogr")
    check("GeoPackage: every fix + one track, shared schema", ok and p_l.featureCount() == n
          and t_l.featureCount() == 1 and next(t_l.getFeatures())["n_points"] == n, msg)
    ok, msg = plugin.export_device(3, os.path.join(TMP, "spare.gpx"))
    check("device with no fixes → clear message, no file", not ok and "No fixes" in msg
          and not os.path.exists(os.path.join(TMP, "spare.gpx")), msg)


@test
def t16c2_export_tracks():
    import csv as _csv
    import xml.etree.ElementTree as ET  # nosec B405 - parses the files this test just wrote
    from qgis.PyQt.QtGui import QColor
    load(3 * 24 * 60)                                  # 3 days: Phone A (240 fixes) and Van 3 (20)
    n1, n2 = len(plugin.tracks[1]), len(plugin.tracks[2])
    plugin.set_device_shown(2, False)
    rows = plugin.track_export_rows()
    check("Export lists the devices with fixes, by name, ticked as in the device list",
          [(r["name"], r["checked"]) for r in rows] == [("Phone A", True), ("Van 3", False)]
          and rows[0]["line"].startswith("%d fixes" % n1), rows)
    plugin.show_all()
    old_tag = {k: plugin.cfg[k] for k in ("tag_enabled", "tag_field", "tag_text")}
    plugin.cfg.update({"tag_enabled": True, "tag_field": "tag", "tag_text": "INC/7"})
    try:
        name = plugin.track_export_name()
        check("Export file name: the tag (file-safe) + tracks_ + the window's end",
              name == "INC_7_tracks_" + plugin.win["to"].astimezone().strftime("%Y-%m-%d_%H%M"), name)

        gpx = os.path.join(TMP, "both.gpx")
        ok, msg = plugin.export_tracks([1, 2], gpx)
        root = ET.parse(gpx).getroot()  # nosec B314
        ns = {"g": "http://www.topografix.com/GPX/1/1"}
        trks = root.findall("g:trk", ns)
        check("Export GPX: one track per device with every fix, its time and altitude",
              ok and "2 tracks" in msg and [x.find("g:name", ns).text for x in trks] == ["Phone A", "Van 3"]
              and [len(x.findall(".//g:trkpt", ns)) for x in trks] == [n1, n2]
              and trks[0].find(".//g:trkpt/g:time", ns).text.endswith("Z")
              and trks[0].find(".//g:trkpt/g:ele", ns) is not None, msg)
        check("Export GPX: the session tag as keywords", root.find("g:metadata/g:keywords", ns).text == "INC/7")

        kml = os.path.join(TMP, "both.kml")
        ok, msg = plugin.export_tracks([1, 2], kml)
        kn = {"k": "http://www.opengis.net/kml/2.2"}
        pms = ET.parse(kml).getroot().findall(".//k:Placemark", kn)  # nosec B314
        c = QColor(plugin._color(1))
        data = {x.get("name"): x.find("k:value", kn).text for x in pms[0].findall(".//k:Data", kn)}
        check("Export KML: a line per device in its colour (aabbggrr) with the track's fields and the tag",
              ok and len(pms) == 2
              and pms[0].find(".//k:LineStyle/k:color", kn).text == "ff%02x%02x%02x" % (c.blue(), c.green(), c.red())
              and data.get("n_points") == str(n1) and data.get("tag") == "INC/7"
              and data.get("color") == plugin._color(1)
              and len(pms[0].find(".//k:coordinates", kn).text.split()) == n1, (msg, data))

        gj = os.path.join(TMP, "both.geojson")
        ok, msg = plugin.export_tracks([1, 2], gj)
        with open(gj, encoding="utf-8") as fh:
            doc = json.load(fh)
        f0 = doc["features"][0]
        check("Export GeoJSON: a 3D line per device with the tracks layer's fields, colour and tag",
              ok and len(doc["features"]) == 2 and f0["geometry"]["type"] == "LineString"
              and len(f0["geometry"]["coordinates"]) == n1 and len(f0["geometry"]["coordinates"][0]) == 3
              and f0["properties"]["device_id"] == 1 and f0["properties"]["n_points"] == n1
              and f0["properties"]["start_time"].endswith("Z") and f0["properties"]["tag"] == "INC/7"
              and f0["properties"]["color"] == plugin._color(1), (msg, f0["properties"]))
        gl = QgsVectorLayer(gj, "gj", "ogr")
        check("Export GeoJSON opens in QGIS", gl.isValid() and gl.featureCount() == 2)

        csvp = os.path.join(TMP, "both.csv")
        ok, msg = plugin.export_tracks([1, 2], csvp)
        with open(csvp, "rb") as fh:
            bom = fh.read(3) == b"\xef\xbb\xbf"
        with open(csvp, encoding="utf-8-sig", newline="") as fh:
            crows = list(_csv.DictReader(fh))
        check("Export CSV: a row per fix, latitude / longitude, the positions layer's fields, tag, BOM",
              ok and bom and len(crows) == n1 + n2 and {f for f, _t in mod.POINT_SCHEMA} <= set(crows[0])
              and crows[0]["tag"] == "INC/7" and crows[-1]["name"] == "Van 3"
              and float(crows[0]["latitude"]) == round(plugin.tracks[1][0]["latitude"], 7),
              (msg, list(crows[0]) if crows else None))

        gp = os.path.join(TMP, "both.gpkg")
        ok, msg = plugin.export_tracks([1, 2], gp)
        p_l = QgsVectorLayer(gp + "|layername=traccar_points", "p", "ogr")
        t_l = QgsVectorLayer(gp + "|layername=traccar_tracks", "t", "ogr")
        check("Export GeoPackage: every fix and a track per device, tagged",
              ok and p_l.featureCount() == n1 + n2 and t_l.featureCount() == 2
              and {f["tag"] for f in t_l.getFeatures()} == {"INC/7"}, msg)

        nofile = os.path.join(TMP, "spare_only.gpx")
        ok, msg = plugin.export_tracks([3], nofile)
        check("Export with no fixes for the ticked devices → a message, no file",
              not ok and "No fixes" in msg and not os.path.exists(nofile), msg)
    finally:
        plugin.cfg.update(old_tag)

    plugin.open_main()
    d = plugin.dock
    d._fill_save_tracks_menu()
    texts = [a.text() for a in d.save_trk_menu.actions()]
    check("Save tracks button: Save to <layer> or Export to a file…",
          d.save_trk_btn.menu() is d.save_trk_menu and len(texts) == 2 and texts[0].startswith("Save to ")
          and texts[1] == "Export to a file…", texts)

    dlg = mod.ExportTracksDialog(plugin.track_export_rows(), "CSV")
    dlg._tick_all(mod._UNCHECKED)
    dlg._accept()
    check("Export dialog: nothing ticked → asks for a track, stays open",
          "Tick at least one" in dlg.status.text() and dlg.result() != mod._DLG_OK
          and dlg.fmt() == "CSV" and "One row per fix" in dlg.fmt_hint.text(), dlg.status.text())
    dlg.deleteLater()

    # Export to a file… end to end: untick Van 3, switch to GeoJSON, a file name without an extension
    seen = []

    def fake_exec(self):
        seen.append(self.fmt())
        for it in self._items():
            if it.text().startswith("Van 3"):
                it.setCheckState(mod._UNCHECKED)
        self.fmt_box.setCurrentIndex(self.fmt_box.findData("GeoJSON"))
        return mod._DLG_OK

    class FakeFileDialog:
        @staticmethod
        def getSaveFileName(_parent, _caption, suggested, _filt):
            seen.append(suggested)
            return os.path.join(TMP, "picked"), ""

    orig_exec, orig_fd = mod.ExportTracksDialog.exec, mod.QFileDialog
    QSettings().setValue("TraccarLive/last_tracks_export_fmt", "KML")
    mod.ExportTracksDialog.exec = fake_exec
    mod.QFileDialog = FakeFileDialog
    try:
        plugin.open_track_export()
    finally:
        mod.ExportTracksDialog.exec = orig_exec
        mod.QFileDialog = orig_fd
    out = os.path.join(TMP, "picked.geojson")
    names = []
    if os.path.exists(out):
        with open(out, encoding="utf-8") as fh:
            names = [f["properties"]["name"] for f in json.load(fh)["features"]]
    check("Export to a file…: last type preselected; the ticks, type and extension are used; type remembered",
          len(seen) == 2 and seen[0] == "KML" and seen[1].endswith(".geojson")
          and os.path.basename(seen[1]).startswith("tracks_") and names == ["Phone A"]
          and QSettings().value("TraccarLive/last_tracks_export_fmt") == "GeoJSON", (seen, names))
    load(180)


@test
def t16d_location_formats_and_copy():
    check("Irish Grid reference", mod.irish_grid_ref(315904, 234671) == "O 15904 34671",
          mod.irish_grid_ref(315904, 234671))
    check("UK Grid references", mod.uk_grid_ref(245140, 672887) == "NS 45140 72887"
          and mod.uk_grid_ref(651409, 313177) == "TG 51409 13177" and mod.uk_grid_ref(-5, 10) == "",
          (mod.uk_grid_ref(245140, 672887), mod.uk_grid_ref(651409, 313177)))
    pos = plugin.marker_pos[1]
    QgsProject.instance().setCrs(QgsCoordinateReferenceSystem("EPSG:2157"))
    plugin.cfg["custom_crs"] = "EPSG:29903"
    f = {k: plugin.format_location(pos, k) for k, _l in mod.COORD_FORMATS}
    import re
    check("Lat / Long: 'lat, lon' to 6 decimals", f["latlon"] == "%.6f, %.6f" % (pos["latitude"], pos["longitude"]),
          f["latlon"])
    check("Irish Grid: 'O 12345 67890' (Dublin)", re.fullmatch(r"O \d{5} \d{5}", f["ig"]) is not None, f["ig"])
    check("UK Grid: 'XX 12345 67890'", re.fullmatch(r"[A-Z]{2} \d{5} \d{5}", f["uk"]) is not None, f["uk"])
    x, y = (float(v) for v in f["project"].split(","))
    check("Project CRS (ITM): metres", 700000 < x < 730000 and 730000 < y < 750000, f["project"])
    check("Custom CRS (Irish Grid 29903) and its label",
          f["custom"] and plugin.coord_label("custom") == "Custom CRS (EPSG:29903)", (f["custom"], plugin.coord_label("custom")))
    plugin.set_coord_format("ig")
    d = plugin.dock
    r = [i for i, row in enumerate(d._rows) if row["name"] == "Phone A"][0]
    check("Location column shows the chosen format", d.table.item(r, 1).text() == f["ig"], d.table.item(r, 1).text())
    check("marker tooltip includes the location", f["ig"] in plugin._marker_tip(1, pos))
    cb = QgsApplication.clipboard()
    plugin.copy_text(plugin.location_wkt(pos), "WKT")
    pt = mod.QgsGeometry.fromWkt(cb.text()).asPoint()
    check("Copy WKT point (WGS84)", cb.text().startswith("Point (") and abs(pt.x() - pos["longitude"]) < 1e-7
          and abs(pt.y() - pos["latitude"]) < 1e-7, cb.text())
    n = len(plugin.tracks[1])
    plugin.copy_text(plugin.track_wkt(1, QgsProject.instance().crs()), "WKT track")
    g = mod.QgsGeometry.fromWkt(cb.text())
    check("Copy track as WKT LineString (project CRS) with every fix",
          cb.text().startswith("LineString") and len(list(g.vertices())) == n
          and next(g.vertices()).x() > 700000, cb.text()[:60])
    lines = plugin.track_lines(1).splitlines()
    check("Copy track as one location per line", len(lines) == n
          and lines[-1].endswith("\t" + plugin.format_location(plugin.tracks[1][-1], "ig")), lines[-1:])
    from qgis.PyQt.QtWidgets import QMenu
    seen = []
    orig_exec = QMenu.exec
    QMenu.exec = lambda self, *a: seen.extend(
        a.text() for m in [self] + [x.menu() for x in self.actions() if x.menu()] for a in m.actions())
    try:
        d._device_menu(r)
    finally:
        QMenu.exec = orig_exec
    check("⋯ menu: Copy location (with previews) and Copy track",
          any(t.startswith("Irish Grid:  O ") for t in seen) and any("WKT LineString" in t for t in seen)
          and any("what3words" in t for t in seen), seen)
    plugin.set_coord_format("latlon")


@test
def t16d2_latlon_styles():
    f = mod.format_latlon
    check("decimal degrees", f(53.365, -6.31, "dd") == "53.365000, -6.310000", f(53.365, -6.31, "dd"))
    L = "letters"
    check("degrees, minutes (N/S/E/W)", f(53.365, -6.31, "dm", L) == "53° 21.900' N, 6° 18.600' W",
          f(53.365, -6.31, "dm", L))
    check("degrees, minutes, seconds (N/S/E/W)",
          f(53.365, -6.31, "dms", L) == '53° 21\' 54.00" N, 6° 18\' 36.00" W', f(53.365, -6.31, "dms", L))
    check("south / east hemispheres", f(-33.5, 151.25, "dms", L) == '33° 30\' 00.00" S, 151° 15\' 00.00" E',
          f(-33.5, 151.25, "dms", L))
    check("decimal degrees with N/S/E/W", f(53.365, -6.31, "dd", L) == "53.365000 N, 6.310000 W",
          f(53.365, -6.31, "dd", L))
    check("+ / − signs with minutes and seconds",
          f(53.365, -6.31, "dm") == "53° 21.900', -6° 18.600'"
          and f(-33.5, 151.25, "dms") == '-33° 30\' 00.00", 151° 15\' 00.00"', (f(53.365, -6.31, "dm"), f(-33.5, 151.25, "dms")))
    check("no '-0' when a tiny negative rounds to zero", f(-0.0000001, 0) == "0.000000, 0.000000", f(-0.0000001, 0))
    check("rounding carries over (never 60.000')", f(53.9999999, 0, "dm", L).startswith("54° 00.000' N")
          and f(53.9999999, 0, "dms", L).startswith('54° 00\' 00.00" N'),
          (f(53.9999999, 0, "dm", L), f(53.9999999, 0, "dms", L)))
    pos = plugin.marker_pos[1]
    plugin.cfg.update(latlon_style="dms", latlon_hemi="letters")
    check("Lat / Long location uses the chosen style and hemisphere", plugin.format_location(pos, "latlon")
          == f(pos["latitude"], pos["longitude"], "dms", L) and plugin.format_location(pos, "latlon").endswith(" W"),
          plugin.format_location(pos, "latlon"))
    plugin.cfg["custom_crs"] = "EPSG:4258"                     # a geographic custom CRS (ETRS89)
    check("geographic custom CRS uses it too", plugin.format_location(pos, "custom").count('"') == 2,
          plugin.format_location(pos, "custom"))
    sd = mod.SettingsDialog(plugin, IFACE.mainWindow(), 3)
    check("Settings: Lat / Long style and hemisphere round-trip",
          sd.values()["latlon_style"] == "dms" and sd.values()["latlon_hemi"] == "letters")
    sd.deleteLater()
    flush_deletes()
    plugin.cfg.update(latlon_style="dd", latlon_hemi="signs", custom_crs="EPSG:29903")


@test
def t16e_what3words():
    mod.W3W_URL = URL + "/v3"
    pos = plugin.marker_pos[1]
    cb = QgsApplication.clipboard()
    cb.setText("")
    plugin.set_w3w_key("wrong-key")
    plugin.copy_w3w(pos)
    wait(lambda: plugin._w3w_reply is None, 5)
    check("what3words: wrong key → nothing copied", cb.text() == "" and len(W3W_CALLS) == 1)
    plugin.set_w3w_key(W3W_KEY)
    plugin._w3w = None                      # read it back from the password manager
    check("what3words key kept in QGIS's password manager", plugin.w3w_key() == W3W_KEY)
    plugin.copy_w3w(pos)
    wait(lambda: cb.text() != "", 5)
    check("what3words address copied", cb.text() == "///filled.count.soap", cb.text())
    check("key sent in a header, not the URL", W3W_KEY not in W3W_CALLS[-1], W3W_CALLS[-1])
    QSettings().sync()
    import glob
    leaked = [f for f in glob.glob(os.path.join(TMP, "**", "*.ini"), recursive=True)
              if W3W_KEY in open(f, encoding="utf-8", errors="ignore").read()]
    check("what3words key not in any settings file", not leaked, leaked)
    s = mod.SettingsDialog(plugin, IFACE.mainWindow(), 3)
    v = s.values()
    check("Settings: custom CRS round-trips, key box blank ('saved')",
          v["custom_crs"] == plugin.cfg["custom_crs"] and v["w3w_key"] == "" and "saved" in s.w3w_edit.placeholderText(),
          (v["custom_crs"], s.w3w_edit.placeholderText()))
    s.deleteLater()
    flush_deletes()


@test
def t16f_playback():
    plugin.set_live_view("canvas")
    load(180)
    plugin.open_main()
    d = plugin.dock
    tr = plugin.tracks[1]
    rng = plugin.play_range()
    check("playback range = first … last fix of the shown tracks", rng == (tr[0]["_t"], tr[-1]["_t"]), rng)
    mid = tr[10]["_t"] + timedelta(seconds=15)               # half-way between fixes 10 and 11 (30 s apart)
    plugin.set_play_time(mid)
    trk, mk = plugin._overlay_data()
    exp_lon = (tr[10]["longitude"] + tr[11]["longitude"]) / 2
    exp_lat = (tr[10]["latitude"] + tr[11]["latitude"]) / 2
    check("marker interpolated half-way between two fixes",
          abs(mk[1]["longitude"] - exp_lon) < 1e-9 and abs(mk[1]["latitude"] - exp_lat) < 1e-9,
          (mk[1]["longitude"], exp_lon))
    item = plugin._item
    check("track drawn up to the playback time, whole track faint underneath",
          len(trk[1]) == 12 and len(item.tracks) == 2 and item.tracks[0][0].alpha() == 70
          and len(item.tracks[1][1]) == 12, (len(trk[1]), len(item.tracks)))
    check("only devices with fixes so far get a marker", list(mk) == [1] and len(item.markers) == 1)
    check("marker tooltip shows the playback time", "Playback" in item.markers[0]["tip"], item.markers[0]["tip"])
    check("slider + label follow the playback time",
          d.pb_slider.value() == int((mid - rng[0]).total_seconds()) and "paused" in d.pb_lbl.text(),
          (d.pb_slider.value(), d.pb_lbl.text()))
    d.pb_slider.setValue(0)
    check("dragging the slider moves playback", plugin.play_t == rng[0], plugin.play_t)
    plugin.cfg["play_speed"] = 600
    plugin.play(True)
    wait(lambda: False, 0.6)
    adv = (plugin.play_t - rng[0]).total_seconds()
    check("▶ plays at the chosen speed (600 s of track per second)", 150 < adv < 600 and d.pb_play.text() == "⏸", adv)
    plugin.cfg["play_speed"] = 86400
    wait(lambda: not plugin.playing, 3)
    check("pauses at the end of the tracks", not plugin.playing and plugin.play_t == rng[1]
          and d.pb_play.text() == "▶" and not plugin.play_timer.isActive())
    plugin.set_live_view("layers")
    plugin.set_play_time(mid)
    mkl = QgsProject.instance().mapLayer(plugin._mk_id)
    tkl = QgsProject.instance().mapLayer(plugin._tk_id)
    g = next(mkl.getFeatures()).geometry().asPoint()
    check("temporary layers follow playback too", mkl.featureCount() == 1 and abs(g.x() - exp_lon) < 1e-9
          and len(list(next(tkl.getFeatures()).geometry().vertices())) == 12)
    plugin.stop_playback()
    check("■ leaves playback: latest positions again", plugin.play_t is None and mkl.featureCount() == 2
          and not d.pb_stop.isEnabled())
    plugin.set_live_view("canvas")
    plugin.cfg["play_speed"] = 60


@test
def t16g_playback_goto_pan_copy():
    load(180)
    plugin.open_main()
    d = plugin.dock
    tr = plugin.tracks[1]
    target = tr[20]
    d.pb_time.setDateTime(mod._qdt_local(target["_t"]))        # as if typed / picked in the "At:" box
    check("typing a time in 'At:' moves playback there", plugin.play_t == target["_t"], (plugin.play_t, target["_t"]))
    pos = plugin.shown_pos(1)
    check("shown position = the fix at that time", abs(pos["longitude"] - target["longitude"]) < 1e-9
          and abs(pos["latitude"] - target["latitude"]) < 1e-9)
    r = [i for i, row in enumerate(d._rows) if row["name"] == "Phone A"][0]
    check("Location column follows playback", d.table.item(r, 1).text() == plugin.format_location(target),
          d.table.item(r, 1).text())
    tr[20]["speed"], tr[21]["speed"] = 20.0, 30.0                  # knots
    tr[20]["attributes"] = dict(tr[20]["attributes"], batteryLevel=55)
    plugin.set_play_time(tr[20]["_t"])
    check("Speed / Battery columns follow playback (at a fix)",
          d.table.item(r, 4).text() == "37 km/h" and d.table.item(r, 5).text() == "55%",
          (d.table.item(r, 4).text(), d.table.item(r, 5).text()))
    plugin.set_play_time(tr[20]["_t"] + timedelta(seconds=15))      # half-way: 25 kn
    check("Speed interpolated between fixes", d.table.item(r, 4).text() == "46 km/h", d.table.item(r, 4).text())
    tr[21]["accuracy"] = 25.0                                      # tr[20] is 6 m
    pos = plugin.shown_pos(1)
    check("accuracy between fixes = the larger of the two ('somewhere in here')", pos["accuracy"] == 25.0,
          pos["accuracy"])
    plugin.set_live_view("layers")
    mkl = QgsProject.instance().mapLayer(plugin._mk_id)
    check("temporary layers: accuracy_m during playback", next(mkl.getFeatures())["accuracy_m"] == 25.0)
    plugin.set_live_view("canvas")
    plugin.set_play_time(tr[20]["_t"])
    check("on an exact fix: that fix's own accuracy", plugin.shown_pos(1)["accuracy"] == 6.0,
          plugin.shown_pos(1)["accuracy"])
    plugin.set_play_time(target["_t"])

    canvas = IFACE.mapCanvas()
    xf = QgsCoordinateTransform(QgsCoordinateReferenceSystem("EPSG:4326"), canvas.mapSettings().destinationCrs(),
                                QgsProject.instance())
    exp = xf.transform(mod.QgsPointXY(target["longitude"], target["latitude"]))
    canvas.setCenter(mod.QgsPointXY(exp.x() + 5000, exp.y() + 5000))
    d.pb_pan.click()                                          # no device selected: the shown devices (only Phone A)
    c = canvas.center()
    check("⌖ pans to the position shown at the playback time",
          abs(c.x() - exp.x()) < 1 and abs(c.y() - exp.y()) < 1, (c.x(), exp.x()))
    plugin.pan_to_shown(3)                                    # Spare: never on the map
    check("pan to a device not on the map at that time: message, no move", abs(canvas.center().x() - c.x()) < 1e-6)

    from qgis.PyQt.QtWidgets import QMenu
    cb = QgsApplication.clipboard()
    cb.setText("")
    seen = []

    def fake_exec(menu, *a):
        for act in menu.actions():
            sub = act.menu()
            for sa in (sub.actions() if sub else []):
                seen.append(sa.text())
                if sa.text().startswith("Lat / Long:"):
                    sa.trigger()
            seen.append(act.text())
    orig_exec = QMenu.exec
    QMenu.exec = fake_exec
    try:
        d._device_menu(r)
    finally:
        QMenu.exec = orig_exec
    check("⋯ menu: 'Copy location (playback time)' and 'Pan to device'",
          any("playback time" in t for t in seen) and "Pan to device" in seen, seen)
    check("copied location = position at the playback time",
          cb.text() == "%.6f, %.6f" % (target["latitude"], target["longitude"]), cb.text())
    plugin.stop_playback()
    check("after playback, Location / Speed / Battery back to the latest fix",
          d.table.item(r, 1).text() == plugin.format_location(plugin.marker_pos[1])
          and d.table.item(r, 4).text() == "5 km/h" and d.table.item(r, 5).text() == "81%",
          (d.table.item(r, 1).text(), d.table.item(r, 4).text()))


@test
def t16h_playback_long_track_keeps_its_shape():
    plugin.set_live_view("canvas")
    load(180)
    base = dict(plugin.tracks[1][0])
    t0 = base["_t"]
    zigzag = [dict(base, longitude=-6.33 + 0.0001 * i, latitude=53.35 + 0.001 * (i % 2),
                   _t=t0 + timedelta(seconds=i)) for i in range(5000)]   # > the old 2000-point limit
    plugin.tracks = {1: zigzag}
    item = plugin._item

    def poly_pts(poly):
        return [(round(poly[k].x(), 6), round(poly[k].y(), 6)) for k in range(len(poly))]
    plugin.set_play_time(t0 + timedelta(seconds=3000.5))
    whole, played = poly_pts(item.tracks[0][1]), poly_pts(item.tracks[1][1])
    check("long track drawn with every vertex (no thinning)", len(whole) == 5000, len(whole))
    check("played part = the full track's own vertices + the moving end",
          len(played) == 3002 and played[:3001] == whole[:3001], len(played))
    plugin.set_play_time(t0 + timedelta(seconds=4200.5))
    later = poly_pts(item.tracks[1][1])
    check("playing on never changes the route already drawn", later[:3001] == played[:3001] and len(later) == 4202,
          (len(later), [k for k in range(3001) if later[k] != played[k]][:3], later[3000:3002], played[3000:3002]))
    plugin.stop_playback()
    load(180)


@test
def t16i_geofences():
    from qgis.PyQt.QtWidgets import QMessageBox, QColorDialog
    from qgis.PyQt.QtGui import QColor
    plugin.open_main()
    d = plugin.dock
    plugin.cfg["show_geofences"] = True
    plugin.load_geofences()
    check("geofences listed in their own tab, by name, with their type and origin",
          wait(lambda: d.gf_table.rowCount() == 2) and d.tabs.tabText(1) == "Geofences (2)"
          and d.tabs.tabText(0) == "Devices (3)"
          and [d.gf_table.item(r, c).text() for r in range(2) for c in (0, 1, 2)]
          == ["Lake sector", "Area", "Traccar", "Trail", "Line", "QGIS / QField"],
          [d.tabs.tabText(i) for i in range(2)]
          + [d.gf_table.item(r, c).text() for r in range(d.gf_table.rowCount()) for c in (0, 1, 2)])
    shapes = plugin._gf_item.shapes if plugin._gf_item else []
    check("each drawn in its own colour (Traccar's 'color', else the default)",
          sorted(s["color"] for s in shapes) == sorted(["#1565C0", mod.GEOFENCE_COLOR]),
          [s["color"] for s in shapes])
    d._set_column(d.gf_table, "geofence_columns_hidden", mod.GEOFENCE_COLUMNS, "From", False)
    d._set_column(d.table, "device_columns_hidden", mod.DEVICE_COLUMNS, "Battery", False)
    check("columns can be hidden (remembered); name and ⋯ always stay",
          d.gf_table.isColumnHidden(2) and d.table.isColumnHidden(5) and not d.table.isColumnHidden(0)
          and plugin.cfg["geofence_columns_hidden"] == "From" and plugin.cfg["device_columns_hidden"] == "Battery")
    d._set_column(d.gf_table, "geofence_columns_hidden", mod.GEOFENCE_COLUMNS, None, True)
    d._set_column(d.table, "device_columns_hidden", mod.DEVICE_COLUMNS, None, True)
    check("Show all columns", not any(d.gf_table.isColumnHidden(i) for i in range(len(mod.GEOFENCE_COLUMNS)))
          and plugin.cfg["device_columns_hidden"] == "")
    d.gf_table.item(0, 0).setCheckState(mod._UNCHECKED)
    wait(lambda: plugin.hidden_geofence_ids() == {7}, 2)
    check("unticking hides one geofence from the map",
          [s["label"] for s in plugin._gf_item.shapes] == ["Trail"] and "1 of 2" in d.gf_lbl.text(),
          d.gf_lbl.text())
    plugin.set_all_geofences_shown(True)
    check("WKT copy is longitude first",
          plugin.geofence_wkt(8) == "LINESTRING (-6.300000 53.350000, -6.290000 53.355000)",
          plugin.geofence_wkt(8))
    orig_color, orig_q = QColorDialog.getColor, QMessageBox.question
    try:
        plugin.set_geofence_color(7, "#AD1457")
        check("swatch colour saved in Traccar, keeping the rest of the geofence",
              wait(lambda: GEOFENCES[0]["attributes"].get("color") == "#AD1457")
              and GEOFENCES[0]["area"].startswith("POLYGON") and GEOFENCES[0]["name"] == "Lake sector",
              GEOFENCES[0])
        QColorDialog.getColor = staticmethod(lambda *a, **k: QColor("#2e7d32"))
        plugin.set_geofence_color(7)
        check("'Other colour…' picks any colour",
              wait(lambda: GEOFENCES[0]["attributes"].get("color") == "#2E7D32"), GEOFENCES[0])
        wait(lambda: any(g["color"] == "#2E7D32" for g in plugin.geofences), 3)
        asked = []
        no = mod._e(QMessageBox, "StandardButton", "No")
        yes = mod._e(QMessageBox, "StandardButton", "Yes")
        QMessageBox.question = staticmethod(lambda *a, **k: asked.append(a[2]) or no)
        plugin.delete_geofence(7, "Lake sector")
        check("deleting a geofence made in Traccar asks first, with a firmer warning; No keeps it",
              asked and "made in Traccar" in asked[0] and len(GEOFENCES) == 2, asked)
        QMessageBox.question = staticmethod(lambda *a, **k: yes)
        plugin.delete_geofence(7, "Lake sector")
        check("Yes deletes it from Traccar and from the list",
              wait(lambda: d.gf_table.rowCount() == 1) and [g["id"] for g in GEOFENCES] == [8])
        # ── lists of geofences that arrive late ──
        held, real_get = [], plugin.api.get

        def hold_first(path, on_ok, on_err):
            if path == "/api/geofences" and not held:
                held.append(None)
                real_get(path, lambda reply: held.append(lambda: on_ok(reply)), on_err)
            else:
                real_get(path, on_ok, on_err)
        GEOFENCES.append({"id": 9, "name": "Old area", "area": "CIRCLE (53.35 -6.30, 100)", "attributes": {}})
        plugin.load_geofences()
        wait(lambda: d.gf_table.rowCount() == 2)
        plugin.api.get = hold_first
        plugin.load_geofences()                      # this reply, with 'Old area', is held up…
        wait(lambda: len(held) == 2)
        plugin.delete_geofence(9, "Old area")        # …until after the deletion
        gone = wait(lambda: d.gf_table.rowCount() == 1)
        held[1]()
        check("a list asked for before a deletion, arriving after it, doesn't bring the geofence back",
              gone and [g["id"] for g in plugin.geofences] == [8] and d.gf_table.rowCount() == 1,
              [g["name"] for g in plugin.geofences])
        wait(lambda: False, 0.5)                     # (the reload after the deletion)
        held.clear()
        plugin.load_geofences()
        wait(lambda: len(held) == 2)
        GEOFENCES.append({"id": 10, "name": "New area", "area": "CIRCLE (53.35 -6.30, 100)", "attributes": {}})
        plugin.load_geofences()
        came = wait(lambda: d.gf_table.rowCount() == 2)
        held[1]()
        check("an older list arriving after a newer one is ignored",
              came and [g["id"] for g in plugin.geofences] == [10, 8], [g["name"] for g in plugin.geofences])
        plugin.api.get = real_get
        GEOFENCES[:] = [g for g in GEOFENCES if g["id"] == 8]
        plugin.load_geofences()
        wait(lambda: d.gf_table.rowCount() == 1)
    finally:
        QColorDialog.getColor, QMessageBox.question = orig_color, orig_q
    plugin.cfg["geofence_color"] = "#6A1B9A"
    plugin._upsert_geofences([("Trail", "LINESTRING (53.35 -6.30, 53.36 -6.28)", False)],
                             plugin.cfg["geofence_color"])
    check("re-sending replaces it and sets the chosen colour",
          wait(lambda: GEOFENCES[0]["area"].endswith("-6.28)")) and len(GEOFENCES) == 1
          and GEOFENCES[0]["attributes"] == {"createdByTraccarLiveQgis": True, "color": "#6A1B9A"},
          GEOFENCES)
    # ── a sent geofence stays on the map while Traccar saves it ──
    plugin._upsert_geofences([("Pending A", "CIRCLE (53.35 -6.30, 100)", False)], "#C62828")
    now = [g for g in plugin.geofences if g["name"] == "Pending A"]
    row = [r for r in range(d.gf_table.rowCount()) if d.gf_table.item(r, 0).text() == "Pending A"]
    check("sent geofence shown at once (before Traccar replies), marked 'sending…'",
          now and now[0].get("pending") and any(sh["label"] == "Pending A" for sh in plugin._gf_item.shapes)
          and row and d.gf_table.item(row[0], 2).text() == "sending…", now)
    check("…then replaced by Traccar's copy",
          wait(lambda: any(g["name"] == "Pending A" and not g.get("pending") and g["id"] > 0 for g in plugin.geofences))
          and sum(1 for g in plugin.geofences if g["name"] == "Pending A") == 1)


@test
def t16j_send_form_and_tools():
    from qgis.PyQt.QtCore import QEvent, QPointF
    from qgis.gui import QgsMapMouseEvent
    plugin.open_main()
    d = plugin.dock
    plugin.load_geofences()
    check("groups and calendars loaded for the send form",
          wait(lambda: plugin.groups and plugin.calendars) and plugin.groups[0]["name"] == "Search teams")
    # ── the form, as the QField plugin's: fields per shape ──
    f = mod.SendDialog(plugin, "line", [(53.35, -6.30), (53.36, -6.29)])
    check("line form: description, corridor width, speed limit, calendar, colour swatches",
          f.corridor.isVisibleTo(f) and f.calendar.count() == 2 and f.calendar.itemText(1) == "Operation hours"
          and len(f.swatches.buttons) == 10 and not f.radius.isVisibleTo(f))
    f.name.setText("Trail 2")
    f.description.setText("Main track")
    f.corridor.setValue(40)
    f.speed.setValue(20)
    f.calendar.setCurrentIndex(1)
    f.swatches.buttons["#2E7D32"].click()
    v = f.values()
    extra = mod.geofence_extra(v)
    check("form values → Traccar fields (speed limit in knots)",
          extra == {"description": "Main track", "calendarId": 9,
                    "attributes": {"color": "#2E7D32", "speedLimit": 10.8, "polylineDistance": 40}}, extra)
    f.deleteLater()
    keep_names, keep_last = plugin.cfg["send_device_id"], plugin._send_name
    plugin.cfg["send_device_id"], plugin._send_name = "Team 1, Team 2,, Clue ", ""
    pf = mod.SendDialog(plugin, "point", [(53.36, -6.31)])
    check("point form: identifier, category, group, phone, model, contact; no colour",
          pf.category.count() == len(mod.DEVICE_CATEGORIES) and pf.group.itemText(1) == "Search teams"
          and not hasattr(pf, "swatches"))
    check("default names (comma-separated) are the name drop-down; the first is filled in",
          [pf.name_box.itemText(i) for i in range(pf.name_box.count())] == ["Team 1", "Team 2", "Clue"]
          and pf.name.text() == "Team 1", [pf.name_box.itemText(i) for i in range(pf.name_box.count())])
    pf.name_box.setCurrentIndex(2)
    v2 = pf.values()["name"]
    pf.name.setText("Clue 9")
    check("…picking one fills the name; any other name can still be typed",
          v2 == "Clue" and pf.values()["name"] == "Clue 9" and pf.name_box.count() == 3)
    pf.deleteLater()
    plugin._send_name = "Clue 9"
    pf = mod.SendDialog(plugin, "point", [(53.36, -6.31)])
    check("…the last name sent is offered first next time", pf.name.text() == "Clue 9")
    pf.deleteLater()
    plugin.cfg["send_device_id"], plugin._send_name = keep_names, keep_last
    # ── Area tool: corners on the map, right-click → form → geofence ──
    forms = []
    orig = plugin._send_dialog
    plugin._send_dialog = lambda mode, coords, edit=None: forms.append((mode, coords)) or {
        "name": "Sector B", "description": "North", "radius": 500, "corridor_m": 0, "speed_kmh": 0,
        "calendar_id": 0, "color": "#00838F"}
    try:
        from qgis.gui import QgsMapToolPan
        canvas = IFACE.mapCanvas()
        pan = QgsMapToolPan(canvas)
        canvas.setMapTool(pan)
        check("Add tools are plain menu items, not tick boxes",
              not any(a.isCheckable() for a in (plugin.act_send, plugin.act_area, plugin.act_line, plugin.act_circle)))
        plugin.act_area.trigger()
        tool = plugin._tools["area"]
        check("⬡ Area starts its map tool", canvas.mapTool() is tool and isinstance(tool, mod._ShapeTool))


        def click(lon, lat, button):
            pt = canvas.getCoordinateTransform().transform(mod.QgsPointXY(lon, lat))
            e = QgsMapMouseEvent(canvas, mod._e(QEvent, "Type", "MouseButtonRelease"), QPointF(pt.x(), pt.y()).toPoint(),
                                 button, button, mod._e(mod.Qt, "KeyboardModifier", "NoModifier"))
            tool.canvasReleaseEvent(e)

        left = mod._e(mod.Qt, "MouseButton", "LeftButton")
        right = mod._e(mod.Qt, "MouseButton", "RightButton")
        canvas.setDestinationCrs(mod.WGS84)
        canvas.setExtent(mod.QgsRectangle(-6.4, 53.3, -6.2, 53.4))
        canvas.refresh()
        click(-6.30, 53.37, left)
        click(-6.29, 53.37, right)                     # too early: needs three corners
        check("right-click with two corners: not finished", not forms and len(tool.pts) == 1, len(tool.pts))
        check("first corner drawn as a dot", tool.dots.numberOfVertices() == 1, tool.dots.numberOfVertices())
        click(-6.29, 53.37, left)
        click(-6.29, 53.36, left)
        shape = tool.band.asGeometry()
        check("the area is drawn while adding corners (filled polygon, 3 dots)",
              shape.type() == mod._GEOM_POLY and shape.area() > 0 and tool.dots.numberOfVertices() == 3,
              (shape.asWkt()[:60], tool.dots.numberOfVertices()))
        mp = canvas.getCoordinateTransform().transform(mod.QgsPointXY(-6.31, 53.355))
        tool.canvasMoveEvent(QgsMapMouseEvent(canvas, mod._e(QEvent, "Type", "MouseMove"), QPointF(mp.x(), mp.y()).toPoint(),
                                              mod._e(mod.Qt, "MouseButton", "NoButton"),
                                              mod._e(mod.Qt, "MouseButton", "NoButton"),
                                              mod._e(mod.Qt, "KeyboardModifier", "NoModifier")))
        check("dashed line follows the mouse to the next corner", not tool.rubber.asGeometry().isEmpty())
        click(0, 0, right)
        check("right-click → the send form with the corners (lat, lon)",
              forms and forms[0][0] == "area" and len(forms[0][1]) == 3
              and abs(forms[0][1][0][0] - 53.37) < 0.001 and abs(forms[0][1][0][1] + 6.30) < 0.001, forms)
        check("area sent with its fields; corners cleared",
              wait(lambda: any(g.get("name") == "Sector B" for g in GEOFENCES)) and not tool.pts
              and [g for g in GEOFENCES if g["name"] == "Sector B"][0]["description"] == "North"
              and [g for g in GEOFENCES if g["name"] == "Sector B"][0]["area"].startswith("POLYGON ((53.37"))
        check("after sending, the map tool from before (Pan) is back", canvas.mapTool() is pan)
        plugin.act_line.trigger()
        check("〰 Line starts its map tool", canvas.mapTool() is plugin._tools["line"])
        from qgis.PyQt.QtGui import QKeyEvent
        esc = QKeyEvent(mod._e(QEvent, "Type", "KeyPress"), mod._e(mod.Qt, "Key", "Key_Escape"),
                        mod._e(mod.Qt, "KeyboardModifier", "NoModifier"))
        plugin._tools["line"].keyPressEvent(esc)
        check("Esc with no corners stops adding: Pan is back", canvas.mapTool() is pan)
        plugin.act_send.trigger()
        plugin.end_tool()                               # the hint bar's Cancel
        check("Cancel stops adding a point: Pan is back", canvas.mapTool() is pan)
        # ── Circle and Point use the same form ──
        plugin.circle_at(53.36, -6.33)
        check("circle from the form", wait(lambda: any(g.get("area", "").startswith("CIRCLE (53.360000 -6.330000, 500")
                                                      for g in GEOFENCES)) and forms[-1][0] == "circle")
        plugin.cfg["send_url"] = URL + "/osmand/"
        plugin.send_point_to({"name": "Clue 9", "unique_id": "", "category": "person", "group_id": 4,
                              "phone": "087 000", "model": "", "contact": "Team 2"}, 53.361, -6.31)
        check("new point → device with its details, then a fix on the OsmAnd port",
              wait(lambda: OSMAND) and [x for x in DEVICES if x["name"] == "Clue 9"][0].get("category") == "person"
              and [x for x in DEVICES if x["name"] == "Clue 9"][0].get("groupId") == 4
              and [x for x in DEVICES if x["name"] == "Clue 9"][0].get("contact") == "Team 2"
              and [x for x in DEVICES if x["name"] == "Clue 9"][0]["uniqueId"].startswith("qgis-clue-9-"),
              DEVICES[-1])
        wait(lambda: not plugin.pending_points, 12)
        DEVICES[:] = [x for x in DEVICES if x["name"] != "Clue 9"]
        phone_fixes = list(POS[1])                      # ("Phone A" is moved below: put back at the end)
        # ── a sent point stays on the map until a refresh shows the real device ──
        pend = lambda n: [m for m in plugin.pending_points if m["name"] == n]     # noqa: E731
        plugin.set_live(False)
        load(180)                                       # a 'Last 3 hours' window, Live off
        plugin.send_point_to({"name": "Clue 10"}, 53.362, -6.305)
        item = plugin._pending_item
        check("sent point shown at once, 'Clue 10 (sending…)'",
              pend("Clue 10") and item is not None and "Clue 10 (sending…)" in [m["label"] for m in item.points],
              [m["label"] for m in item.points] if item else None)
        check("Live off: re-checked by itself until the real device shows, then the stand-in goes",
              wait(lambda: not pend("Clue 10"), 12) and any(dv["name"] == "Clue 10" for dv in plugin.devices.values()),
              plugin.pending_points)
        plugin.win = dict(plugin.win, moving=False)     # as a custom-dates window that ends in the past
        plugin.send_point_to({"name": "Clue 12"}, 53.364, -6.304)
        check("fixed past window: the stand-in goes once Traccar accepts the point",
              pend("Clue 12") and wait(lambda: not pend("Clue 12"), 6), plugin.pending_points)
        load(180)
        from qgis.PyQt.QtWidgets import QMessageBox
        asked, orig_q = [], QMessageBox.question
        no = mod._e(QMessageBox, "StandardButton", "No")
        yes = mod._e(QMessageBox, "StandardButton", "Yes")
        try:
            QMessageBox.question = staticmethod(lambda *a, **k: asked.append(a[2]) or no)
            n_fix = len(OSMAND)
            plugin.send_point_to({"name": "Phone A"}, 53.36, -6.31)
            check("moving a device the plugin didn't add asks first; No sends nothing",
                  wait(lambda: asked) and "Phone A" in asked[0] and "real tracker" in asked[0]
                  and wait(lambda: not pend("Phone A"), 3) and len(OSMAND) == n_fix, asked)
            QMessageBox.question = staticmethod(lambda *a, **k: yes)
            plugin.send_point_to({"name": "Phone A"}, 53.36, -6.31)
            check("…Yes moves it", wait(lambda: len(OSMAND) == n_fix + 1))
            asked.clear()
            QMessageBox.question = staticmethod(lambda *a, **k: asked.append(a[2]) or no)
            plugin.send_point_to({"name": "Clue 10"}, 53.3621, -6.3051)
            check("a point added from QGIS / QField moves without asking",
                  wait(lambda: len(OSMAND) == n_fix + 2) and not asked)
        finally:
            QMessageBox.question = orig_q
        # ── a second point for the same name; Traccar answers at once, but stores it 3 s later ──
        wait(lambda: not plugin.pending_points, 12)
        POS[1][:] = phone_fixes
        cid = next(dv for dv, d in plugin.devices.items() if d["name"] == "Clue 10")
        lost, both, labels = [], [], []

        def drawn():                                    # the device's own marker is drawn
            return cid in plugin._overlay_data()[1] and any(m["label"] == "Clue 10" for m in plugin._item.markers)

        def marker_at(lat):
            p = plugin.marker_pos.get(cid)
            return p is not None and abs(p["latitude"] - lat) < 1e-6

        def moved():
            if not marker_at(53.3635) and not pend("Clue 10"):
                lost.append(dict(plugin.marker_pos.get(cid) or {}))
            if pend("Clue 10"):
                text = ", ".join(m["label"] for m in plugin._pending_item.points)
                if text not in labels:
                    labels.append(text)
                if pend("Clue 10")[0]["uid"] and drawn():
                    both.append(time.time())
            return marker_at(53.3635)
        check("first point's marker drawn", drawn())
        SLOW["store"] = 3.0
        plugin.send_point_to({"name": "Clue 10"}, 53.3635, -6.3035)
        check("second point of a name: shown all along (not back at the first one) until its marker is there",
              wait(moved, 12) and not lost, lost[:1])
        check("…then its stand-in goes", wait(lambda: not pend("Clue 10"), 1), plugin.pending_points)
        check("…meanwhile the old marker is hidden", drawn() and not both, len(both))
        check("…and '(sending…)' shows only briefly", labels == ["Clue 10 (sending…)", "Clue 10"], labels)
        SLOW["store"] = -1.0                            # …and one that Traccar never keeps
        bars, orig_bar = [], plugin._bar
        plugin._bar = lambda msg, *a, **k: bars.append(msg) or orig_bar(msg, *a, **k)
        try:
            plugin.send_point_to({"name": "Clue 10"}, 53.364, -6.303)
            wait(lambda: pend("Clue 10")[0]["confirmed"] is not None)
            hid = not drawn()
            for _ in range(20):
                plugin._pending_tick()
            check("…if it doesn't arrive, the old marker is back", hid and drawn(), (hid, drawn()))
            check("a point Traccar doesn't keep: its stand-in goes in the end, and says so",
                  not pend("Clue 10") and any("isn't showing" in b for b in bars), bars)
            # ── two Live updates on the way at once (weak signal): an older reply arriving last is ignored ──
            SLOW["reply"] = 1.5
            plugin.poll_live()
            wait(lambda: SLOW["reply"] == 0)
            POS[cid].append(_fix(cid, datetime.now(timezone.utc).replace(microsecond=0) + timedelta(seconds=1),
                                 -6.301, 53.366, 900))
            plugin.poll_live()
            newer = wait(lambda: marker_at(53.366))
            wait(lambda: False, 2)
            check("a Live reply that arrives after a newer one is ignored", newer and marker_at(53.366),
                  plugin.marker_pos.get(cid))
            # ── deleted before Traccar has stored the last point sent to it ──
            SLOW["store"] = 3.0
            plugin.send_point_to({"name": "Clue 10"}, 53.367, -6.300)
            wait(lambda: pend("Clue 10")[0]["confirmed"] is not None)
            try:
                QMessageBox.question = staticmethod(lambda *a, **k: yes)
                plugin.delete_sent_point(cid)
            finally:
                QMessageBox.question = orig_q
            wait(lambda: cid not in plugin.devices)
            check("deleting a point takes the stand-in of one still being sent to it along",
                  not pend("Clue 10"), plugin.pending_points)
        finally:
            plugin._bar = orig_bar
            SLOW.update(store=0.0, reply=0.0)
        plugin.cfg["send_url"] = URL + "/nope/"         # not an OsmAnd port: the fix is refused
        plugin.send_point_to({"name": "Clue 11"}, 53.363, -6.306)
        check("a point Traccar refuses: its marker goes at once",
              pend("Clue 11") and wait(lambda: not pend("Clue 11")), plugin.pending_points)
        check("…and the empty device just added for it is removed from Traccar",
              wait(lambda: not any(x["name"] == "Clue 11" for x in DEVICES)), [x["name"] for x in DEVICES])
        DEVICES[:] = [x for x in DEVICES if x["name"] not in ("Clue 10", "Clue 11", "Clue 12")]
    finally:
        plugin._send_dialog = orig
        plugin.cfg["send_url"] = ""
    acts = [a.text() for a in d.add_menu.actions() if not a.isSeparator()]
    check("＋ Add next to Clear: Point, Area, Line, Circle, Send selected",
          acts == [plugin.act_send.text(), plugin.act_area.text(), plugin.act_line.text(),
                   plugin.act_circle.text(), plugin.act_send_sel.text()], acts)
    # ── edit a geofence with the same form ──
    plugin._upsert_geofences([("Sector C", "POLYGON ((53.37 -6.30, 53.37 -6.29, 53.36 -6.29, 53.37 -6.30))", False)],
                             "#00838F", {"description": "North", "attributes": {"speedLimit": 5.4}})
    wait(lambda: any(g["name"] == "Sector C" and not g.get("pending") for g in plugin.geofences), 3)
    gid = [g for g in plugin.geofences if g["name"] == "Sector C" and not g.get("pending")][0]["id"]
    f = mod.SendDialog(plugin, "area", [(53.37, -6.30)], None, [g for g in plugin.geofences if g["id"] == gid][0]["raw"])
    check("edit form filled in with the geofence's values",
          f.name.text() == "Sector C" and f.description.text() == "North" and f.speed.value() == 10
          and f.swatches.color() == "#00838F" and f.windowTitle().endswith("Edit geofence"),
          (f.name.text(), f.description.text(), f.speed.value(), f.swatches.color()))
    f.deleteLater()
    edits = []
    plugin._send_dialog = lambda mode, coords, edit=None: edits.append((mode, edit)) or {
        "name": "Sector C2", "description": "North shore", "radius": 750, "corridor_m": 0, "speed_kmh": 0,
        "calendar_id": 9, "color": "#C62828"}
    try:
        plugin.edit_geofence(gid)
        g = lambda: [x for x in GEOFENCES if x["id"] == gid][0]   # noqa: E731
        check("Edit saves name, description, calendar and colour; speed limit cleared; shape kept",
              wait(lambda: g()["name"] == "Sector C2") and edits[0][0] == "area" and g()["description"] == "North shore"
              and g()["calendarId"] == 9 and g()["attributes"]["color"] == "#C62828"
              and "speedLimit" not in g()["attributes"] and g()["area"].startswith("POLYGON ((53.37")
              and g()["attributes"].get("createdByTraccarLiveQgis") is True, g())
        cid = [x for x in GEOFENCES if x["area"].startswith("CIRCLE (53.360000 -6.330000")][0]["id"]
        wait(lambda: [x for x in plugin.geofences if x["id"] == gid][0]["name"] == "Sector C2", 3)
        plugin.load_geofences()
        wait(lambda: any(x["id"] == cid for x in plugin.geofences), 3)
        plugin.edit_geofence(cid)
        check("editing a circle can change its radius",
              wait(lambda: [x for x in GEOFENCES if x["id"] == cid][0]["area"] == "CIRCLE (53.360000 -6.330000, 750.0)")
              and edits[-1][0] == "circle")
    finally:
        plugin._send_dialog = orig
    # ── right-click on the map: Traccar Live submenu for the clicked spot ──
    from qgis.PyQt.QtWidgets import QMenu
    canvas = IFACE.mapCanvas()
    canvas.setDestinationCrs(mod.WGS84)
    canvas.setExtent(mod.QgsRectangle(-6.4, 53.3, -6.2, 53.4))
    px = canvas.getCoordinateTransform().transform(mod.QgsPointXY(-6.31, 53.355))
    ev = QgsMapMouseEvent(canvas, mod._e(QEvent, "Type", "MouseButtonRelease"), QPointF(px.x(), px.y()).toPoint(),
                          mod._e(mod.Qt, "MouseButton", "RightButton"), mod._e(mod.Qt, "MouseButton", "RightButton"),
                          mod._e(mod.Qt, "KeyboardModifier", "NoModifier"))
    menu = QMenu()
    canvas.contextMenuAboutToShow.emit(menu, ev)
    sub = [a.menu() for a in menu.actions() if a.menu() is not None and a.text() == "Traccar Live"]
    texts = [a.text() for a in sub[0].actions()] if sub else []
    check("right-click on the map: Traccar Live → Send point here / Send circle here",
          len(texts) >= 2 and "Send point here" in texts[0] and "Send circle here" in texts[1], texts)
    circles = []
    plugin._send_dialog = lambda mode, coords, edit=None: circles.append((mode, coords)) or {
        "name": "RV right-click", "description": "", "radius": 300, "corridor_m": 0, "speed_kmh": 0,
        "calendar_id": 0, "color": "#2E7D32"}
    try:
        sub[0].actions()[1].trigger()
        check("Send circle here: a circle at the clicked spot",
              wait(lambda: any(g.get("name") == "RV right-click" for g in GEOFENCES)) and circles[0][0] == "circle"
              and abs(circles[0][1][0][0] - 53.355) < 0.001 and abs(circles[0][1][0][1] + 6.31) < 0.001
              and [g for g in GEOFENCES if g["name"] == "RV right-click"][0]["area"].endswith(", 300.0)"), circles)
    finally:
        plugin._send_dialog = orig
    check("Layers panel right-click: Send selected features to Traccar…",
          plugin.act_layer_send is not None and "Send selected features" in plugin.act_layer_send.text())


@test
def t16j_outage_keeps_tracks_and_catches_up():
    path = os.path.join(TMP, "outage_test.gpkg")
    pts, trk, err = mod.create_template_gpkg(path)
    for lyr in (pts, trk):
        add(lyr)
    keep = {k: plugin.cfg[k] for k in ("points_layer_id", "tracks_layer_id", "points_mode", "auto_save")}
    n_pos = len(POS[1])
    try:
        plugin.set_live(False)
        plugin.show_all()
        load(180)
        n1 = len(plugin.tracks.get(1, []))
        # ── a device the load can't get keeps its track ──
        DOWN["route"], DOWN["devices"] = True, {1}
        try:
            load(180)
        finally:
            DOWN["route"], DOWN["devices"] = False, set()
        check("a device a load couldn't get keeps its track (within the window)",
              n1 > 0 and len(plugin.tracks.get(1, [])) == n1 and plugin.catch_up is not None
              and plugin.catch_up["ids"] == {1}, (n1, len(plugin.tracks.get(1, [])), plugin.catch_up))
        plugin.poll_live()
        check("…and the next Live update gets it again",
              wait(lambda: plugin.catch_up is None) and len(plugin.tracks.get(1, [])) >= n1)
        # ── an offline Refresh keeps the map; Live tries the load again ──
        DOWN["all"] = True
        try:
            plugin.reload_window()
            wait(lambda: not plugin.loading)
            check("offline Refresh: the map keeps what it showed; the load is tried again",
                  len(plugin.tracks.get(1, [])) >= n1 and plugin.win is not None and plugin.reload_pending)
        finally:
            DOWN["all"] = False
        plugin.poll_live()
        check("…back online: the next Live update loads the window", wait(lambda: not plugin.reload_pending
                                                                         and not plugin.loading))
        # ── missed Live updates: the gap is fetched with the next good one, and auto-saved ──
        plugin.cfg.update(points_layer_id=pts.id(), tracks_layer_id=trk.id(), points_mode=1, auto_save=True)
        plugin._auto_saved, plugin._auto_track_next = None, 0
        load(180)
        n_saved, n_before, good_to = pts.featureCount(), len(plugin.tracks[1]), plugin.win["to"]
        DOWN["all"] = True
        try:
            plugin.poll_live()
            wait(lambda: plugin.catch_up is not None, 5)
            check("a failed Live update: the map keeps its tracks, the gap is noted",
                  len(plugin.tracks[1]) == n_before and plugin.catch_up is not None
                  and plugin.catch_up["from"] <= good_to and plugin.catch_up["ids"] is None, plugin.catch_up)
            wait(lambda: False, 3)
            last = POS[1][-1]
            gap = [good_to + timedelta(seconds=0.5 + k) for k in range(3)]   # reach Traccar while we're offline
            for k, t in enumerate(gap):
                POS[1].append(_fix(1, t, last["longitude"] + 0.001 * (k + 1), last["latitude"], 7000 + k))
        finally:
            DOWN["all"] = False
        plugin.poll_live()
        secs = {int(t.replace(microsecond=0).timestamp()) for t in gap}
        have = lambda: {int(p["_t"].timestamp()) for p in plugin.tracks.get(1, [])}  # noqa: E731
        check("back in coverage: the next Live update fetches the whole gap, not just the latest fix",
              wait(lambda: plugin.catch_up is None and secs <= have()) and len(plugin.tracks[1]) == n_before + 3
              and plugin.tracks[1] == sorted(plugin.tracks[1], key=lambda p: p["_t"]),
              (len(plugin.tracks[1]), n_before, plugin.catch_up))
        saved = lambda: {f["fix_time"].toSecsSinceEpoch() for f in pts.getFeatures()  # noqa: E731
                         if f["device_id"] == 1}
        n_pts1 = lambda: [f["n_points"] for f in trk.getFeatures() if f["device_id"] == 1]  # noqa: E731
        check("…and auto-save saves the gap: every fix once", wait(lambda: secs <= saved())
              and pts.featureCount() == n_saved + 3, (pts.featureCount(), n_saved))
        plugin._auto_track_next = 0                     # (the rewrite for the latest fix just ran: backing off)
        plugin.poll_live()
        check("…and the track is rewritten with it once the back-off allows",
              wait(lambda: n_pts1() == [len(plugin.tracks[1])]), (n_pts1(), len(plugin.tracks[1])))
        # ── no update failed (the computer slept, or fixes faster than Live): the next one gets them all ──
        routes = lambda: len([r for r in REQUESTS if "/api/reports/route" in r])  # noqa: E731
        load(180)
        n_saved, n_before = pts.featureCount(), len(plugin.tracks[1])
        t0, last = plugin.tracks[1][-1]["_t"], POS[1][-1]
        wait(lambda: datetime.now(timezone.utc) > t0 + timedelta(seconds=6), 10)
        more = [t0 + timedelta(seconds=1 + k) for k in range(5)]
        for k, t in enumerate(more):
            POS[1].append(_fix(1, t, last["longitude"] + 0.001 * (k + 1), last["latitude"], 8000 + k))
        plugin.poll_live()
        check("asleep, then one Live update: every fix since, not just the latest",
              wait(lambda: len(plugin.tracks[1]) == n_before + 5) and plugin.catch_up is None
              and plugin.tracks[1] == sorted(plugin.tracks[1], key=lambda p: p["_t"]),
              (len(plugin.tracks[1]), n_before))
        check("…and auto-saved, once each", wait(lambda: pts.featureCount() == n_saved + 5),
              (pts.featureCount(), n_saved))
        n_routes, updated = routes(), plugin.tracks
        plugin.poll_live()
        wait(lambda: plugin.tracks is not updated, 5)
        wait(lambda: False, 1)
        check("a Live update with no new fix asks for nothing more", routes() == n_routes, (routes(), n_routes))
        # a catch-up that's never answered (the computer slept) doesn't block the next one
        plugin._catch_job = {"cu": {"from": t0, "ids": {1}}, "started": time.time() - 61, "gen": plugin._load_gen}
        wait(lambda: datetime.now(timezone.utc) > t0 + timedelta(seconds=9), 10)
        for k in range(2):
            POS[1].append(_fix(1, t0 + timedelta(seconds=7 + k), last["longitude"], last["latitude"], 8100 + k))
        plugin.poll_live()
        check("a catch-up never answered is made again after a minute",
              wait(lambda: len(plugin.tracks[1]) == n_before + 7 and plugin._catch_job is None),
              (len(plugin.tracks[1]), n_before))
    finally:
        DOWN.update(all=False, route=False, devices=set())
        del POS[1][n_pos:]
        plugin.cfg.update(keep)
        plugin._auto_track_next, plugin._auto_saved = 0, None


@test
def t16k_save_geofences_and_auto_save():
    path = os.path.join(TMP, "save_test.gpkg")
    pts, trk, err = mod.create_template_gpkg(path)
    gfp, gfl, err2 = mod.create_geofence_tables(path)
    for lyr in (pts, trk, gfp, gfl):
        add(lyr)
    keep = {k: plugin.cfg[k] for k in ("points_layer_id", "tracks_layer_id", "points_mode", "tracks_mode",
                                       "geofences_layer_id", "geofence_lines_layer_id", "auto_save")}
    plugin.cfg.update(geofences_layer_id=gfp.id(), geofence_lines_layer_id=gfl.id())
    try:
        plugin.load_geofences()
        wait(lambda: plugin.geofences and not any(g.get("pending") for g in plugin.geofences), 5)
        areas = [g for g in plugin.geofences if g["kind"] in ("polygon", "circle")]
        lines = [g for g in plugin.geofences if g["kind"] == "line"]
        plugin.save_geofences()
        fs = {f["geofence_id"]: f for f in gfp.getFeatures()}
        circle = next((g for g in areas if g["kind"] == "circle"), None)
        check("Save geofences: areas and circles → polygon layer, lines → line layer",
              len(fs) == len(areas) and gfl.featureCount() == len(lines) and areas and lines,
              (len(fs), len(areas), gfl.featureCount(), len(lines)))
        check("geofence fields: id, name, type, colour, radius of a circle",
              circle is not None and fs[circle["id"]]["type"] == "circle" and fs[circle["id"]]["radius_m"] > 0
              and fs[circle["id"]]["color"] == circle["color"] and fs[circle["id"]]["name"] == circle["name"]
              and not fs[circle["id"]].geometry().isEmpty())
        plugin.save_geofences()
        check("saving again replaces them (no duplicates)",
              gfp.featureCount() == len(areas) and gfl.featureCount() == len(lines))

        # ── automatic saving after every refresh ──
        plugin.show_all()
        plugin.set_live(False)
        plugin.cfg.update(points_layer_id=pts.id(), tracks_layer_id=trk.id(), points_mode=0, tracks_mode=0,
                          auto_save=True)
        load(180)
        n_markers = len(plugin._shown(plugin.marker_pos))
        check("auto-save: the refresh saved each device's latest fix and its track",
              pts.featureCount() == n_markers and trk.featureCount() == len([v for v in plugin.tracks.values() if v])
              and n_markers > 0, (pts.featureCount(), n_markers, trk.featureCount()))
        load(180)
        check("a refresh with nothing new saves nothing", pts.featureCount() == n_markers
              and trk.featureCount() == len([v for v in plugin.tracks.values() if v]), pts.featureCount())
        last = POS[1][-1]
        t_new = datetime.now(timezone.utc).replace(microsecond=0)
        POS[1].append(_fix(1, t_new, last["longitude"] + 0.001, last["latitude"], 9999))
        plugin.poll_live()
        check("a new fix: one more point, and that device's track replaced (still one per device)",
              wait(lambda: pts.featureCount() == n_markers + 1) and trk.featureCount() == len(
                  [v for v in plugin.tracks.values() if v]), (pts.featureCount(), trk.featureCount()))
        import time as _time
        now = _time.monotonic()
        check("after a track rewrite the next waits 20x its time (here: short, at most 10 min)",
              now - 1 <= plugin._auto_track_next <= now + mod.AUTO_TRACK_MAX_WAIT, plugin._auto_track_next - now)
        last_upd = lambda: max(f["last_update"].toMSecsSinceEpoch() for f in trk.getFeatures()  # noqa: E731
                               if f["device_id"] == 1)
        before_upd, n_pts = last_upd(), pts.featureCount()
        plugin._auto_track_next = _time.monotonic() + 60       # as after a slow rewrite of a long track
        POS[1].append(_fix(1, t_new + timedelta(seconds=10), last["longitude"] + 0.002, last["latitude"], 9998))
        plugin.poll_live()
        check("backing off: the new fix is saved as a point, the track waits",
              wait(lambda: pts.featureCount() == n_pts + 1) and last_upd() == before_upd)
        plugin._auto_track_next = 0
        plugin.poll_live()
        check("…and the next refresh after the wait rewrites the track with everything since",
              wait(lambda: last_upd() > before_upd) and trk.featureCount() == len(
                  [v for v in plugin.tracks.values() if v]))
        # ── a wider time window: the earlier fixes are saved too (none twice); the track at once ──
        plugin.cfg.update(points_mode=1)
        for lyr in (pts, trk):
            lyr.dataProvider().deleteFeatures([f.id() for f in lyr.getFeatures()])
        plugin._auto_saved = None
        plugin._auto_track_upto = {}
        in_win = lambda: sum(len(v) for v in plugin._shown(plugin.tracks).values())  # noqa: E731
        trk_start = lambda: min(f["start_time"].toMSecsSinceEpoch() for f in trk.getFeatures()  # noqa: E731
                                if f["device_id"] == 1)
        plugin._auto_track_next = 0
        load(60)
        n60, start60 = in_win(), trk_start()
        check("every fix: the refresh saves each fix in the window", pts.featureCount() == n60 > 0,
              (pts.featureCount(), n60))
        plugin._auto_track_next = 0
        load(180)
        n180 = in_win()
        check("a wider window: the earlier fixes are saved too, none twice", pts.featureCount() == n180 > n60,
              (pts.featureCount(), n180, n60))
        n_pts1 = [f["n_points"] for f in trk.getFeatures() if f["device_id"] == 1]
        check("…and each track is rewritten at once to start earlier (still one per device)",
              trk_start() < start60 and n_pts1 == [len(plugin.tracks[1])]
              and trk.featureCount() == len([v for v in plugin.tracks.values() if v]), (n_pts1, len(plugin.tracks[1])))
        plugin._auto_track_next = 0
        load(60)
        n_pts1 = [f["n_points"] for f in trk.getFeatures() if f["device_id"] == 1]
        check("a narrower window again: nothing saved twice", pts.featureCount() == n180, pts.featureCount())
        check("…and the tracks are rewritten at once to the shorter window (no new fix needed)",
              n_pts1 == [len(plugin.tracks[1])] and trk_start() > start60 - 1000, (n_pts1, len(plugin.tracks[1])))
        plugin._auto_saved = None
        load(180)
        check("…not even after a restart (what's in the layer is read first)", pts.featureCount() == n180,
              pts.featureCount())
        # ── only the saved fixes that could come up again are read, not the layer's whole history ──
        from qgis.core import QgsFeature, QgsGeometry, QgsPointXY
        old_t = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(days=30)
        old = QgsFeature(pts.fields())
        old.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(-6.3, 53.3)))
        old["device_id"], old["fix_time"] = 1, mod._qdt(old_t)
        pts.dataProvider().addFeatures([old])
        plugin._auto_saved = None
        load(60)
        memo = plugin._auto_saved
        check("only saved fixes from the window's start on are read (a month-old one isn't)",
              int(old_t.timestamp()) not in memo["devs"].get(1, set()) and len(memo["devs"].get(1, ())) > 0
              and memo["since"] > old_t + timedelta(days=29), memo["since"])
        since60 = memo["since"]
        load(180)
        check("…a wider window reads the earlier part too, nothing saved twice",
              plugin._auto_saved["since"] < since60 and pts.featureCount() == n180 + 1, pts.featureCount())
        POS[1].pop()
        g_before = gfp.featureCount()
        plugin.load_geofences()
        wait(lambda: False, 1)
        check("auto-save: unchanged geofences aren't written again", gfp.featureCount() == g_before)
        check("panel says it's saving automatically", "automatically" in plugin.saves_to_html())
    finally:
        plugin.cfg.update(keep)
        POS[1].pop()


@test
def t17_clear_and_stale():
    plugin.clear()
    prj = QgsProject.instance()
    check("Clear removes overlay layers and group",
          not plugin._mk_id and prj.layerTreeRoot().findGroup(mod.GROUP_NAME) is None)
    plugin.set_live_view("canvas")
    load(60)
    item = plugin._item
    plugin.clear()
    check("Clear removes the drawn-on-map view",
          plugin._item is None and item not in IFACE.mapCanvas().scene().items())
    stale = add(QgsVectorLayer("Point?crs=EPSG:4326", "Traccar markers", "memory"))
    stale.setCustomProperty(mod.OVERLAY_PROP, 1)
    sid = stale.id()
    plugin._remove_stale_overlays()
    check("stale overlay from a saved project is dropped", prj.mapLayer(sid) is None)


@test
def t18_migration_from_v01():
    s = QSettings()
    for k in list(mod.DEFAULTS):
        s.remove("TraccarLive/" + k)
    pts = QgsProject.instance().mapLayer(plugin.cfg["points_layer_id"])
    s.setValue("TraccarLive/append_pts", True)
    s.setValue("TraccarLive/pt_layer_id", pts.id())
    s.setValue("TraccarLive/append_lines", False)
    s.setValue("TraccarLive/ln_layer_id", "something")
    s.setValue("TraccarLive/interval_min", 3)
    p2 = mod.TraccarLive(IFACE)
    check("v0.1 settings migrated (B → positions, C off, 3 min → 180 s)",
          p2.cfg["points_layer_id"] == pts.id() and p2.cfg["tracks_layer_id"] == ""
          and p2.cfg["live_interval_s"] == 180, (p2.cfg["points_layer_id"], p2.cfg["tracks_layer_id"],
                                                 p2.cfg["live_interval_s"]))


@test
def t18b_password_store():
    import glob
    from qgis.core import QgsAuthMethodConfig
    login = mod.load_login(plugin.cfg["authcfg"])
    check("login kept in QGIS's password manager", login == (USER, PWD), login)
    c = QgsAuthMethodConfig()
    res = QgsApplication.authManager().loadAuthenticationConfig(plugin.cfg["authcfg"], c, True)
    c = res[1] if isinstance(res, tuple) else c
    check("stored as a QGIS 'Basic' login named Traccar Live", c.method() == "Basic" and c.name() == "Traccar Live",
          (c.method(), c.name()))
    plugin.set_login(URL, USER, "")
    check("blank password keeps the saved one", mod.load_login(plugin.cfg["authcfg"]) == (USER, PWD))
    s = QSettings()
    s.setValue("TraccarLive/authcfg", "")
    s.setValue("TraccarLive/password", PWD)                 # as left by v0.2.0
    p3 = mod.TraccarLive(IFACE)
    got = p3._credentials()
    check("old plain-text password moved into the password manager",
          got == (USER, PWD) and p3.cfg["authcfg"] and mod.load_login(p3.cfg["authcfg"]) == (USER, PWD)
          and QSettings().value("TraccarLive/password", None) is None, (got, p3.cfg["authcfg"]))
    d = mod.SettingsDialog(p3, IFACE.mainWindow(), 0)
    check("Settings shows an empty password box ('saved — leave blank')",
          d.pass_edit.text() == "" and "saved" in d.pass_edit.placeholderText())
    d.deleteLater()
    flush_deletes()
    p3._save_settings()
    QSettings().sync()
    leaked = [f for f in glob.glob(os.path.join(TMP, "**", "*.ini"), recursive=True)
              if PWD in open(f, encoding="utf-8", errors="ignore").read()]
    check("no password in any settings file on disk", not leaked, leaked)


@test
def t19_unload():
    plugin.unload()
    check("unload cleanly", plugin.dock is None and not plugin._actions)


# ── Report ───────────────────────────────────────────────────────────────────
server.shutdown()
print("\nQGIS %s | Qt %s | Python %s" % (Qgis.version(),
      __import__("qgis.PyQt.QtCore", fromlist=["QT_VERSION_STR"]).QT_VERSION_STR, sys.version.split()[0]))
passed = sum(1 for _n, ok, _d in RESULTS if ok)
for name, ok, detail in RESULTS:
    print(("PASS  " if ok else "FAIL  ") + name + ("" if ok or detail == "" else "   → %s" % (detail,)))
print("%d / %d passed" % (passed, len(RESULTS)))
QgsProject.instance().clear()
shutil.rmtree(TMP, ignore_errors=True)
sys.stdout.flush()
sys.stderr.flush()
from qgis.core import QgsApplication  # noqa: E402
QgsApplication.exitQgis()              # shut QGIS down cleanly before leaving
os._exit(0 if passed == len(RESULTS) else 1)
