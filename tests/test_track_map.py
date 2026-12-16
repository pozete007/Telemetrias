from ac_telemetry.track_map import MapTransform, TrackMapLocator, TrackMapView


def _write_track_map(folder, width=100, height=200, margin=5, scale=2, x_offset=10, z_offset=20):
    (folder / "data").mkdir(parents=True)
    (folder / "map.png").write_bytes(b"image")
    (folder / "data" / "map.ini").write_text(
        "[PARAMETERS]\n"
        f"WIDTH={width}\nHEIGHT={height}\nMARGIN={margin}\n"
        f"SCALE_FACTOR={scale}\nX_OFFSET={x_offset}\nZ_OFFSET={z_offset}\n",
        encoding="utf-8",
    )


def test_map_transform_applies_offsets_scale_margin_and_vertical_flip(tmp_path):
    ini = tmp_path / "map.ini"
    ini.write_text(
        "[PARAMETERS]\nWIDTH=100\nHEIGHT=200\nMARGIN=5\n"
        "SCALE_FACTOR=2\nX_OFFSET=10\nZ_OFFSET=20\n",
        encoding="utf-8",
    )
    transform = MapTransform.from_ini(ini)

    pixel = transform.world_to_pixel(12, 23)

    assert pixel == (9, 189)
    assert transform.pixel_to_world(*pixel) == (12, 23)


def test_track_map_locator_prefers_matching_layout(tmp_path):
    track_dir = tmp_path / "tracks" / "monza"
    _write_track_map(track_dir)
    layout_dir = track_dir / "historic"
    _write_track_map(layout_dir, width=300)
    locator = TrackMapLocator([tmp_path / "tracks"])

    result = locator.locate("monza", "historic")

    assert result is not None
    assert result.image_path == layout_dir / "map.png"
    assert result.transform.width == 300


def test_track_map_locator_falls_back_to_base_track_and_rejects_traversal(tmp_path):
    track_dir = tmp_path / "tracks" / "monza"
    _write_track_map(track_dir)
    locator = TrackMapLocator([tmp_path / "tracks"])

    assert locator.locate("monza", "unknown-layout").image_path == track_dir / "map.png"
    assert locator.locate("..") is None


def test_simulated_monza_position_uses_map_transform():
    transform = MapTransform(927, 1575, 20, 1.4, 232.866, 1297.7)
    x, z = TrackMapView._simulated_monza_position(0.35, transform)
    px, py = transform.world_to_pixel(x, z)

    assert 0 <= px <= transform.width
    assert 0 <= py <= transform.height
