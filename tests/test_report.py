import json
import re
import shutil
import subprocess

import pytest
from fixtures_candidates import feature, write

from open_map_change import report as rp
from open_map_change.cli import main


def data_of(page):
    return json.loads(re.search(r'<script id="data" type="application/json">(.*?)</script>', page, re.S).group(1))


def test_data_is_embedded_and_ranked():
    page = rp.render_html([feature(1, 1), feature(2, 3)], "Demo")
    items = data_of(page)
    assert [c["rank"] for c in items] == [1, 2] and items[0]["geometry"]["type"] == "Polygon"
    assert items[0]["osm_id_editor"].startswith("https://www.openstreetmap.org/")
    assert "World_Imagery" in page and "tile.openstreetmap.org" in page and "__" not in page.split("<script id")[0]


def test_hostile_strings_cannot_break_out():
    evil = '</script><img src=x onerror=alert(1)>__DATA__'
    page = rp.render_html([feature(1, 1, aoi=evil)], evil)
    assert "<img src=x" not in page and data_of(page)[0]["aoi"] == evil
    assert "innerHTML" not in page


def test_leaflet_is_pinned_with_integrity():
    page = rp.render_html([feature(1, 1)])
    assert page.count('integrity="sha256-') == 2 and "leaflet@1.9.4" in page


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_inline_script_is_valid_javascript(tmp_path):
    js = re.findall(r"<script>(.*?)</script>", rp.render_html([feature(1, 1)]), re.S)[0]
    f = tmp_path / "a.js"
    f.write_text(js)
    assert subprocess.run(["node", "--check", str(f)]).returncode == 0


def test_cli_report(tmp_path):
    src = write(tmp_path / "c.geojson", [feature(1, 2)])
    out = tmp_path / "map.html"
    assert main(["report", src, "-o", str(out), "--title", "T"]) == 0
    assert data_of(out.read_text())[0]["id"] == "DEMO-01"
