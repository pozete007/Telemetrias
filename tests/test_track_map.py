from types import SimpleNamespace

import pytest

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


def test_map_transform_divides_by_metres_per_pixel_without_extra_margin_or_flip(tmp_path):
    ini = tmp_path / "map.ini"
    ini.write_text(
        "[PARAMETERS]\nWIDTH=100\nHEIGHT=200\nMARGIN=5\n"
        "SCALE_FACTOR=2\nX_OFFSET=10\nZ_OFFSET=20\n",
        encoding="utf-8",
    )
    transform = MapTransform.from_ini(ini)

    pixel = transform.world_to_pixel(12, 23)

    assert pixel == (11, 21.5)
    assert transform.pixel_to_world(*pixel) == (12, 23)


def test_live_monza_marker_tracks_xz_on_resized_map():
    # Two live samples and corresponding pixels on the original 927 x 1575 PNG.
    transform = MapTransform(927.422, 1575.82, 20, 1.4, 232.866, 1297.7)
    view = object.__new__(TrackMapView)
    view._track_key = ("monza", "")
    view._files = SimpleNamespace(transform=transform)
    view._original_image = SimpleNamespace(size=(927, 1575))
    view._display_image = object()
    view._scaled_size = (327, 556)
    markers = []
    view.canvas = SimpleNamespace(
        winfo_width=lambda: 1004, winfo_height=lambda: 580, delete=lambda tag: None,
        create_image=lambda x, y, **kw: None,
        create_oval=lambda *coords, **kw: markers.append((coords, kw["fill"])),
    )
    for xyz, pixel in [
        ((-162.65, -5.91, -32.93), (50.15, 903.41)),
        ((1027.4, -2.27, -944.03), (900.19, 252.62)),
    ]:
        view.update_telemetry(SimpleNamespace(track="monza", car_coordinates=xyz))
        (x0, y0, x1, y1), fill = markers[-1]
        assert fill == "#ff3b30"
        assert (x0 + x1) / 2 == pytest.approx(338 + pixel[0] * 327 / 927, abs=0.01)
        assert (y0 + y1) / 2 == pytest.approx(12 + pixel[1] * 556 / 1575, abs=0.01)
    assert len(markers) == 2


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
    for progress, pixel in [(0.0, (19, 1223)), (0.5, (900, 253)), (1.0, (19, 1223))]:
        x, z = TrackMapView._simulated_monza_position(progress, transform)
        assert transform.world_to_pixel(x, z) == pytest.approx(pixel, abs=5)
