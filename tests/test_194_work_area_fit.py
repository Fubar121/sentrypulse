from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "src" / "sentrypulse" / "sentinel.py"


def test_window_minimum_allows_desktop_work_area():
    text = SOURCE.read_text()
    assert "self.set_size_request(720, 480)" in text
    assert "self.set_size_request(980, 620)" not in text


def test_responsive_sizing_runs_on_every_allocation():
    text = SOURCE.read_text()
    assert "body_budget = max(230, height" in text
    assert "self._layout_command_bar(mode)" in text
    assert "Gtk.Grid(column_spacing=8, row_spacing=6)" in text


def test_fixed_side_column_requests_removed():
    text = SOURCE.read_text()
    assert "column.set_size_request(310, -1)" not in text
    assert "column.set_size_request(320, -1)" not in text
