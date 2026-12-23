# Traccar Live for QGIS

A QGIS plugin that shows your [Traccar](https://www.traccar.org) GPS devices on the map for a chosen time window — live — and saves their positions and tracks into your project's layers when you ask it to.

> **Not an official Traccar product.** Traccar Live is an independent, community-made plugin. It is not made, endorsed or supported by Traccar or its developers, and is not affiliated with them.
>
> [Traccar](https://www.traccar.org) is open-source GPS tracking software created by Anton Tananaev and its contributors. The Traccar name, the Traccar server, apps, API and documentation belong to their respective owners. This plugin only connects to a Traccar server that you have access to, using the interfaces Traccar publishes ([Traccar API](https://www.traccar.org/traccar-api/)). For Traccar itself (installation, apps and support), see [traccar.org](https://www.traccar.org).

- **One time window for everything** — *Last 15 minutes … Last 3 months*, custom dates, or the start/end of a feature such as an incident. The tracks on the map are the fixes inside the window, and the Save buttons save exactly that.
- **Unobtrusive** — a dockable panel (docked, tabbed or floating) you can close while Live keeps running in the background; QGIS never freezes while loading.
- **Per device** — tick devices to show or hide them; save any one device to a **GPX**, GeoPackage or CSV file; copy its location (lat/long, project or custom CRS, **Irish / UK grid**, **what3words**, WKT) or its track (WKT) to the clipboard.
- **Geofences** — Traccar's areas, lines and circles drawn in their own colours, in a list where you can show / hide, edit, recolour or delete them.
- **Add to Traccar** — click the map to send a point (a device), an area, a line or a circle, or send selected features; one form with Traccar's fields (description, speed limit, calendar, colour…).
- **Playback** — replay the tracks in the time window, markers moving along them, at 1× up to 1 hour per second.
- **Live view drawn on the map** (nothing added to the Layers panel) or as temporary layers when you want Identify, styling or printing.
- **Two layers, saved on demand** — positions and tracks, into any point / line layers, in any CRS.
- **Export tracks to a file** — *Save tracks → Export to a file…*: the ticked devices' tracks in one **GPX, KML, GeoJSON, CSV** or GeoPackage file, with the layers' field names, as the QField plugin's export.
- **Same layers and fields as the QField plugin [Traccar_QField](https://github.com/TyHol/Traccar_QField)**, so one GeoPackage works in the office and in the field.

Works in **QGIS 3.28 – 4.x** (Qt 5 and Qt 6). Latest release: **[v0.9.0](https://github.com/TyHol/Traccar_QGIS/releases/latest)** · Changes: [CHANGES.md](CHANGES.md)

---

## Install
1. Download **`Traccar_QGIS_v0.3.0.zip`** from the [release page](https://github.com/TyHol/Traccar_QGIS/releases/latest) (don't unzip it).
2. In QGIS: **Plugins → Manage and Install Plugins → Install from ZIP**, choose the file, click *Install Plugin*.

You need a Traccar account — your own server or e.g. `https://server.traccar.org`.

## Getting started
1. Click **Traccar Live** on the toolbar, then **Settings… → Connection**: enter the server address (the one you open in a browser), your Traccar email / username and password, and click *Test connection*. The login is saved in QGIS's password manager; the first time, QGIS asks you to create (or enter) its **master password**.
2. Choose a **Time window**. **Live** is on by default and follows devices; turn it off (**⏹ Live**) and use **↻ Refresh** to load the window once.
3. To keep what you see: **Settings… → Layers** → pick a positions layer and a tracks layer — or click **New GeoPackage…** to create both (`traccar.gpkg` in your project folder) — then use **📍 Save positions** / **〰 Save tracks**.

## Using it

### Toolbar and menu
| | |
|---|---|
| **Traccar Live** | shows / hides the Traccar Live panel (time window, devices, save buttons) |
| **▶ Live / ⏹ Live** | starts / stops live updates without opening anything; its tooltip shows the last update and any error |
| Plugins → Traccar Live | the same, plus **📤 Point**, **⬡ Area**, **〰 Line**, **⭕ Circle** and **📑 Send selected features…** (also under **＋ Add** in the panel — see *Geofences and points*), *Settings…* and *Help* |

The panel docks on the right of the map by default; drag its title bar to dock it elsewhere or tab it with other panels, or float it as a separate window — it reopens where you left it. You can close it at any time — Live keeps running.

### Geofences and points
- **＋ Add** (next to Clear): **📤 Point** — click the map, give a name: a new name adds a device in Traccar, an existing device's name moves it there; for a new one you can also set its identifier, category (icon), group, phone, model and contact. **⬡ Area** / **〰 Line** — click each corner — the shape is drawn as you go — then right-click or Enter (Backspace undoes a corner, Esc clears them). **⭕ Circle** — click the centre, choose a radius. **Right-click the map** → *Traccar Live* → *Send point here…* / *Send circle here…*; right-click a vector layer in the Layers panel → *Send selected features to Traccar…*. **📑 Send selected features…** — the active layer's selected features: areas and lines become geofences, points become circles or points. While adding, a bar over the map shows what to do and a **Cancel** button (or press Esc); once sent or cancelled, your previous map tool (e.g. Pan) comes back.
- Geofences get a name, description, speed limit, corridor width (lines), Traccar calendar and a colour. One sent with the same name as one sent from QGIS or QField before is replaced.
- The **Geofences** tab lists Traccar's geofences, each drawn on the map in its own colour (never grey). Tick to show / hide, double-click to zoom; ⋯ or right-click to **Edit…**, change the **Colour**, copy as WKT or **delete it from Traccar** (always asked first). Points you added have *Delete this point from Traccar…* under ⋯ in the device list.
- Right-click the column titles of either tab to hide columns. Positions go to Traccar's OsmAnd port (5055), or to *Send to* in Settings → Connection; adding and deleting needs a Traccar account that is allowed to.

### Time window
| Choice | What you get |
|---|---|
| Last 15 min … Last 3 months | Follows the current time. With Live on, new fixes are added and old ones drop off. |
| Custom dates… | From / To pickers in local time, then *Show this window*. |
| From feature… | The start/end of a feature, e.g. an incident: start → end, start + duration, or end − duration. Set the layer up once in Settings → Incident. |

The device table shows each device's fixes in the window, their time span, speed and battery. **Double-click** a device to centre the map on it; **Zoom to all** fits every device and track shown. A window that ends in the past cannot change, so Live pauses for it and the markers show each device's last fix in that window.

### Devices
| | |
|---|---|
| **Devices** tick box | select all / none — shows every device, or hides them all when all are shown (■ when some are hidden) |
| **Tick / untick** | shows or hides the device on the map. Hidden devices are left out of *Zoom to all* and the Save buttons, and stay hidden next time. |
| **⋯** or right-click | *Zoom to device*, *Show only this device*, *Show all devices*, **Copy location**, **Copy track**, **Save to file…**, and save just this device to the positions / tracks layers |
| **Location as** | the format of the *Location* column and marker tooltips |

**Copy location** — the device's position, each format shown with its value before you pick it:
| Format | Example |
|---|---|
| Lat / Long | `53.365000, -6.310000` — or degrees + minutes `53° 21.900' N, 6° 18.600' W`, or degrees + minutes + seconds; with N / S / E / W or + / − (Settings → Advanced → Location) |
| Project CRS / Custom CRS | `715872.4, 737431.9` (metres), or lat, lon for a geographic CRS |
| Irish Grid | `O 15904 34671` |
| UK Grid | `NS 45140 72887` |
| what3words | `///filled.count.soap` — needs an API key (Settings → Advanced → Location) on a plan that includes *convert-to-3wa*; looked up only when you copy |
| WKT point | `Point (-6.31 53.365)`, in WGS84 or the project CRS |

**Copy track** — the fixes in the time window as a WKT `LineString` (WGS84 or project CRS), or one line per fix: local time and location in the *Location as* format.

**Save to file** writes the device's fixes in the time window:
| Format | Contains |
|---|---|
| GPX | a track (`trk`) with every fix — time and altitude — plus a waypoint at the last fix; opens in Garmin BaseCamp, Google Earth, Strava etc. |
| GeoPackage | `traccar_points` (every fix) and `traccar_tracks` (one line), the same tables as *New GeoPackage* |
| CSV | one row per fix: `latitude`, `longitude` and the positions layer's fields (`fix_time`, `fix_local`, `speed_kmh`, `battery` …), as *Export to a file* |

A device with no fixes in the window but a last known position gets just that point.

### Playback
Replays the tracks in the time window, in the **Playback** box of the panel:

| | |
|---|---|
| **▶ / ⏸** | play / pause |
| slider | move through the window |
| **At:** | go to a time — type it or pick it (local time, to the second) |
| **⌖** | pan to the selected device where it is at that moment — or to all devices shown when none is selected |
| **⏮** | back to the first fix |
| **Speed** | 1×, 10×, 1 min / s, 5 min / s, 15 min / s, 1 h / s |
| **■** | leave playback — latest positions again (so does changing the window, or *Clear*) |

Markers move smoothly between fixes (interpolated) and tracks are drawn up to the playback time; in the drawn-on-map view the rest of each track is shown faintly. Only the devices ticked in the list are played, and the marker tooltip and the *Location*, *Speed* and *Battery* columns show each device as it was at the playback time (speed interpolated between fixes, battery from the last fix before it). Accuracy circles between fixes use the larger of the two fixes' accuracy — "the device was somewhere in here". Double-click / *Pan to device* and **Copy location** (⋯ menu) use that position too. Works in both live views; Live updates keep coming in while you play.

### Live view
Choose in **Settings… → Advanced → Live view**:

| Drawn on the map (default) | Temporary layers |
|---|---|
| Nothing added to the Layers panel | *Temp Markers* and *Temp Tracks* in a *Traccar (live)* group |
| Hover over a marker for name, fix age, speed and battery | Identify tool, attribute table |
| Plugin's own style | Restyle in Layer Properties |
| Screen only | Shows in print layouts and exports |

Either way: each device has its own colour, for its marker and its track, marked grey (but still in its colour) when its last fix is older than the limit (10 min by default); **Show** switches Markers, Labels and Accuracy circles; nothing is written to file and QGIS never asks to save anything.

**All tracks** on: every device's track shows. Off: only the track of the device you click on the map; click anywhere else to hide it. (Clicks made while editing, measuring or adding to Traccar don't count.) Saving is the same either way.

### Saving
| Button | Option (Settings… → Layers) | Adds |
|---|---|---|
| 📍 Save positions | *Latest fix per device* | one point per device shown |
| | *Every fix in the time window* | one point per fix |
| 〰 Save tracks | *Add a new track for each device on every save* | one line per device |
| | *Keep only the most recent track per device* | replaces that device's earlier track (matched by `device_id`, or by the device-name field) |
| ⬡ Save geofences | *Geofences*: a polygon layer and a line layer | areas and circles (as polygons) / lines, with `geofence_id`, name, description, type, radius, speed limit, colour, calendar; saving again replaces each one by `geofence_id` |

- **Save automatically** (Settings… → Layers) saves after every refresh and Live update — only what's new: each device's fixes not yet in the layer (latest or every fix; a wider time window saves the earlier ones too, and nothing is saved twice), its track kept to the most recent one, and geofences that changed. Hidden devices are left out.

- Points and lines are reprojected to the layer's CRS and adapted to its type (2D / Z / M, single or multi). Tracks carry altitude as Z and the fix time as M where the layer has them.
- If the layer is already being edited, the new features go into that edit session for you to save.
- **〰 Save tracks** asks first: **Save to *layer*** (the table above) or **Export to a file…** (below).

### Exporting tracks
**〰 Save tracks → Export to a file…** writes tracks to a file instead of a layer (nothing is written to your layers):

1. Tick the tracks to export — every device with fixes in the time window is listed, ticked as in the device list (*All* / *None* at the top).
2. Choose the **File type** (remembered):

   | Type | Contains |
   |---|---|
   | GPX | one track per device, each fix with its time and altitude — for GPS apps and devices |
   | KML | one line per device in its colour, with the track's fields — for Google Earth |
   | GeoJSON | one line per device (with altitude) and the track's fields — for QGIS and web maps |
   | CSV | one row per fix: `latitude`, `longitude` and the positions layer's fields — for Excel, Google Sheets, QGIS (UTF-8 with a byte-order mark, so Excel shows accented names correctly) |
   | GeoPackage | `traccar_points` (every fix) and `traccar_tracks` (one line per device), the same tables as *New GeoPackage* |

3. Click **Export…** and choose where to save it. The file name starts as `tracks_` + the window's end date and time, after the session tag if there is one.

Files use the same field names as the layers (below), plus `color`, and the session tag if one is set — the same as the QField plugin's exports. All are in WGS 84.

### Fields
Fields are filled **by name** — whichever of these your layer has; others are left alone.

| Positions layer | | Tracks layer | |
|---|---|---|---|
| `device_id` | Traccar device id | `device_id` | Traccar device id |
| `name` | device name | `name` | device name |
| `status` | online / offline | `start_time` | first fix (UTC) |
| `fix_time` | GPS fix time (UTC) | `last_update` | last fix (UTC) |
| `fix_local` | fix time as local text | `start_local`, `last_local` | the same as local text |
| `speed_kmh`, `course` | speed, heading | `from_time`, `to_time` | the time window |
| `altitude_m`, `accuracy_m` | altitude, GPS accuracy | `n_points` | number of fixes |
| `battery`, `motion`, `address` | from the device | `saved_at` | when you saved |
| `fetched_at` | when you saved | | |

Also in Settings:
- **Device name into** — also write the device name into another text field, e.g. `title`.
- **Tag** — stamp a text such as `FIRE-2026-001` into a field of your choice on everything you save; with *From feature*, the feature's display value can be used instead.

### Times
Everything in the plugin is shown in local time, with the right summer/winter offset for each date. Date/time fields are stored in **UTC**, which is how QGIS displays them; for local time use the `*_local` text fields, or in labels and virtual fields `datetime_from_epoch(epoch("fix_time"))`.

## Settings
| Tab | Contains |
|---|---|
| **Connection** | Server URL, email / username, password (leave blank to keep the saved one), *Test connection*; *Send point*: default names (comma-separated, offered in a drop-down), *Send to* (Traccar's OsmAnd address if not port 5055) |
| **Layers** | *Save automatically after every refresh* · Positions layer, device-name field, latest / every fix · Tracks layer, device-name field, add / keep most recent · Geofences: polygon and line layers · *New GeoPackage…* (all four layers) |
| **Incident** | The layer and fields used by *From feature* · Tag: on/off, tag text, field, use the feature's display value |
| **Advanced** | Refresh interval (30 s by default), grey-marker limit, live view (on the map / temporary layers), **Location**: lat / long as decimal degrees, degrees + minutes or degrees + minutes + seconds, with N/S/E/W or +/−; custom CRS (EPSG:2157 by default); what3words API key |

Your Traccar login is kept in **QGIS's password manager** (Settings → Options → Authentication, entry *Traccar Live*), encrypted behind QGIS's master password — never in the plugin's settings; so is the what3words API key. The other settings are stored in your QGIS user profile, so a new computer or QGIS profile needs them entering once. Settings from earlier versions are carried over automatically, and a password saved by an earlier version is moved into the password manager and removed from the settings.

## Troubleshooting
| Message | What to check |
|---|---|
| *Wrong username or password (HTTP 401)* | Settings… → Connection; use the same login as the Traccar web page. |
| *No saved Traccar login* | Enter the password again in Settings… → Connection (e.g. after the QGIS master password prompt was cancelled, or on a new profile). |
| *No response — check the server URL* | The address (including `https://`) and your connection / QGIS proxy settings. |
| A device shows *no fixes in window* | Pick a longer window, or check the device's clock. |
| *Could not save to … — see the log* | The layer must be editable and the right kind (points / lines). Details: View → Panels → Log Messages → *Traccar Live*. |

## Development
- The plugin is [`traccar_live.py`](traccar_live.py) (+ `__init__.py`, `metadata.txt`).
- [`tests/test_plugin.py`](tests/test_plugin.py) — 284 checks against a fake Traccar server, run inside QGIS's Python (settings go to a temporary folder, never your QGIS profile):
  ```
  set QT_QPA_PLATFORM=offscreen
  python-qgis-ltr.bat tests\test_plugin.py      (QGIS 3.x)
  python-qgis.bat tests\test_plugin.py          (QGIS 4.x)
  ```
- Security scan, as run by plugins.qgis.org: `pip install bandit` then `bandit -r traccar_live.py __init__.py` (should report *No issues identified*).
- [`tests/real_server_check.py`](tests/real_server_check.py) — a read-only check against a real Traccar server, using the login saved in a QGIS profile (never printed).
- The release zip contains a `traccar_live/` folder with the plugin files, `icon.png` and `LICENSE` (the layout plugins.qgis.org requires). It is attached to each [GitHub release](https://github.com/TyHol/Traccar_QGIS/releases), not kept in the repository (`*.zip` is git-ignored).

## Credits
Traccar — the GPS tracking server, apps, API and protocols this plugin works with — is created by Anton Tananaev and the Traccar contributors ([traccar.org](https://www.traccar.org), [GitHub](https://github.com/traccar/traccar)). All credit for Traccar goes to them; this plugin is not affiliated with or endorsed by Traccar.

## Licence
Copyright © 2026 TyHol. Released under the [GNU General Public License v2.0 or later](LICENSE) (GPL-2.0-or-later), the same licence as QGIS.
