"""Self-contained Leaflet triage map for candidate GeoJSON.

Data is embedded in one HTML file. Leaflet (pinned, with integrity hashes) and the basemap tiles
are loaded from their public servers, so viewing needs a network connection.
"""
from __future__ import annotations

import html
import json

from .exporters import _row, load_many

LEAFLET = "https://unpkg.com/leaflet@1.9.4/dist/leaflet"
CSS_SRI = "sha256-p4NxAoJBhIIN+hmNHrzRCf9tD/miZyoHS5obTRR9BMY="
JS_SRI = "sha256-20nQCchB9co0qIjJZRGuk2/Z9VM+kNiyxNV1lvTlZBo="

TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<link rel="stylesheet" href="__LEAFLET__.css" integrity="__CSS_SRI__" crossorigin="">
<script src="__LEAFLET__.js" integrity="__JS_SRI__" crossorigin=""></script>
<style>
html,body{height:100%;margin:0;font:14px/1.4 system-ui,sans-serif}
#app{display:flex;height:100%}
aside{width:320px;overflow:auto;border-right:1px solid #ddd;padding:12px;box-sizing:border-box}
#map{flex:1}
h1{font-size:16px;margin:0 0 4px}
fieldset{border:0;padding:0;margin:8px 0}
legend{font-weight:600}
label{display:inline-block;margin-right:8px}
.item{display:block;width:100%;text-align:left;border:1px solid #ddd;border-left-width:6px;background:#fff;
      border-radius:4px;padding:6px 8px;margin:4px 0;cursor:pointer;font:inherit}
.note{color:#666;font-size:12px}
.pop a{display:inline-block;margin-right:10px}
@media (max-width:700px){#app{flex-direction:column-reverse}aside{width:100%;height:45%;border-right:0}}
</style>
</head>
<body>
<div id="app">
<aside>
  <h1>__TITLE__</h1>
  <div class="note">Unverified satellite signals. Check before editing any map.</div>
  <div id="filters"></div>
  <div id="count" class="note"></div>
  <div id="list"></div>
</aside>
<div id="map"></div>
</div>
<script id="data" type="application/json">__DATA__</script>
<script>
(function () {
  "use strict";
  var items = JSON.parse(document.getElementById("data").textContent);
  var COLORS = {P1: "#d7191c", P2: "#fd8d00", P3: "#2c7bb6"};
  var satellite = L.tileLayer("https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
    {maxZoom: 19, attribution: "Imagery &copy; Esri, Maxar, Earthstar Geographics"});
  var osm = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png",
    {maxZoom: 19, attribution: "&copy; OpenStreetMap contributors"});
  var map = L.map("map", {layers: [satellite]}).setView([0, 0], 2);
  L.control.layers({"Satellite": satellite, "OpenStreetMap": osm}).addTo(map);

  function el(tag, text, cls) {
    var n = document.createElement(tag);
    if (text !== undefined) n.textContent = text;
    if (cls) n.className = cls;
    return n;
  }
  function link(label, href) {
    var a = el("a", label);
    a.href = href; a.target = "_blank"; a.rel = "noopener";
    return a;
  }
  function popup(c) {
    var box = el("div", undefined, "pop");
    box.appendChild(el("strong", c.priority + " · " + c.id));
    [c.shape_class + ", " + Math.round(c.area_m2) + " m²",
     "Change window: " + (c.change_after || "?") + " to " + (c.change_by || "?"),
     "Street level: " + c.kv_status + (c.kv_coverage === "partial" ? " (coverage incomplete)" : ""),
     c.review_action || ""].forEach(function (t) { box.appendChild(el("div", t)); });
    var links = el("div");
    links.appendChild(link("iD editor", c.osm_id_editor));
    links.appendChild(link("JOSM", c.josm_remote));
    links.appendChild(link("KartaView", c.kartaview));
    box.appendChild(links);
    return box;
  }

  items.forEach(function (c) {
    var style = {color: COLORS[c.priority] || "#666", weight: 3, fillOpacity: 0.25};
    c.layer = L.featureGroup([
      L.geoJSON(c.geometry, {style: style}),
      L.circleMarker([c.lat, c.lon], Object.assign({radius: 6}, style))
    ]).bindPopup(popup(c));
  });

  var FIELDS = [["priority", "Priority"], ["shape_class", "Type"], ["kv_status", "Street-level freshness"], ["aoi", "Area"]];
  if (items.some(function (c) { return c.review_lane; })) FIELDS.push(["review_lane", "Review lane"]);
  var active = {};
  FIELDS.forEach(function (f) {
    var values = items.map(function (c) { return String(c[f[0]]); })
      .filter(function (v, i, all) { return all.indexOf(v) === i; }).sort();
    active[f[0]] = new Set(values);
    var set = el("fieldset");
    set.appendChild(el("legend", f[1]));
    values.forEach(function (v) {
      var lab = el("label"), box = el("input");
      box.type = "checkbox"; box.checked = true; box.dataset.field = f[0]; box.value = v;
      box.addEventListener("change", function () {
        if (box.checked) active[f[0]].add(v); else active[f[0]].delete(v);
        render(false);
      });
      lab.appendChild(box); lab.appendChild(document.createTextNode(" " + v));
      set.appendChild(lab);
    });
    document.getElementById("filters").appendChild(set);
  });

  function render(fit) {
    var list = document.getElementById("list"), bounds = L.latLngBounds([]), shown = 0;
    list.textContent = "";
    items.forEach(function (c) {
      var on = FIELDS.every(function (f) { return active[f[0]].has(String(c[f[0]])); });
      if (!on) { map.removeLayer(c.layer); return; }
      shown += 1;
      c.layer.addTo(map);
      bounds.extend(c.layer.getBounds());
      var b = el("button", c.rank + ". " + c.priority + " " + c.id + " · " + c.shape_class + " · " +
                 Math.round(c.area_m2) + " m²", "item");
      b.style.borderLeftColor = COLORS[c.priority] || "#666";
      b.addEventListener("click", function () {
        map.setView([c.lat, c.lon], 17);
        c.layer.openPopup([c.lat, c.lon]);
      });
      list.appendChild(b);
    });
    document.getElementById("count").textContent = shown + " of " + items.length + " candidates";
    if (fit && bounds.isValid()) map.fitBounds(bounds.pad(0.1));
  }
  render(true);
})();
</script>
</body>
</html>
"""


def _embed(obj) -> str:
    """JSON that cannot close its <script> element or start an HTML comment."""
    return (json.dumps(obj, separators=(",", ":"), allow_nan=False)
            .replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e"))


def render_html(features, title: str = "Map change triage") -> str:
    items = [_row(i, f) | {"geometry": f["geometry"]} for i, f in enumerate(features, 1)]
    out = (TEMPLATE.replace("__LEAFLET__", LEAFLET).replace("__CSS_SRI__", CSS_SRI)
           .replace("__JS_SRI__", JS_SRI).replace("__TITLE__", html.escape(title)))
    return out.replace("__DATA__", _embed(items))  # data last, so it is never treated as a placeholder


def report(paths, output: str, title: str = "Map change triage") -> int:
    feats = load_many(paths)
    with open(output, "w", encoding="utf-8") as fh:
        fh.write(render_html(feats, title))
    return len(feats)
