"""Small synthetic detector output shared by the exporter, report and batch tests."""
import json


def feature(i, tier, shape="parcel", kv="none", area=1500, aoi="demo", hits=()):
    lon, lat = 23.5 + i * 0.001, 46.75
    ring = [[lon, lat], [lon + 0.0004, lat], [lon + 0.0004, lat + 0.0002], [lon, lat]]
    return {"type": "Feature", "id": f"DEMO-{i:02d}", "geometry": {"type": "Polygon", "coordinates": [ring]},
            "properties": {"id": f"DEMO-{i:02d}", "aoi": aoi, "tier": tier, "review_priority": f"P{tier}",
                           "shape_class": shape, "kv_status": kv, "area_m2": area, "strength": 5.0, "score": 10.0,
                           "elongation": 2.0, "centroid_lat": lat + 0.0001, "centroid_lon": lon + 0.0002,
                           "change_window": {"after": "2024-08-15", "by": "2026-09-09"},
                           "kartaview_hits": list(hits), "review_action": "look"}}


def write(path, features):
    centroid = {"type": "Feature", "geometry": {"type": "Point", "coordinates": [0, 0]},
                "properties": {"role": "centroid"}}
    path.write_text(json.dumps({"type": "FeatureCollection", "features": list(features) + [centroid]}))
    return str(path)
