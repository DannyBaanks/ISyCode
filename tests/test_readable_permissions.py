"""Settings and permission rows keep their names readable."""
from __future__ import annotations

from rich.console import Console

from isycode.tui_presentation import SettingRow


def _render(row: SettingRow, width: int) -> str:
    console = Console(width=width, record=True, color_system=None)
    console.print(row)
    return console.export_text()


def test_short_values_leave_room_for_long_names():
    label = "Leer y buscar archivos del workspace"
    row = SettingRow(label, "desactivado", "Deja que ISyCode liste, lea y encuentre archivos.",
                     value_cells=len("desactivado"))
    text = _render(row, 100)
    assert label in text
    assert "desactivado" in text
    assert "Deja que ISyCode" in text


def test_narrow_lists_put_the_value_next_to_the_name():
    row = SettingRow("GUS en este workspace", "Inactivo aquí", value_cells=len("Inactivo aquí"))
    line = _render(row, 66).splitlines()[0]
    assert line.index("Inactivo aquí") <= 38


def test_rows_without_a_shared_width_keep_the_older_layout():
    text = _render(SettingRow("Proveedor", "OpenAI", "Elige el proveedor."), 100)
    assert "Proveedor" in text and "OpenAI" in text
