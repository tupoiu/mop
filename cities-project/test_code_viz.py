"""Tests for the code-viz validator.

Every case is a fixture script written to disk and judged exactly as a committed
work would be, so these exercise the real sandbox and the real numpy checks.
"""

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "validators"))

import code_viz  # noqa: E402

PREAMBLE = "import numpy as np\nfrom pathlib import Path\nPath('out').mkdir(exist_ok=True)\n"

VALID = PREAMBLE + (
    "y, x = np.mgrid[0:256, 0:256] / 255.0\n"
    "np.savez('out/art.npz', art=np.sin(9 * x) * np.cos(5 * y))\n"
)


def judge(tmp_path: Path, source: str, *args: str, name: str = "w0001.py") -> int:
    """Write a fixture work and run the validator on it, as city.py would."""
    work = tmp_path / name
    work.write_text(source)
    return code_viz.main([*args, str(work)])


def reason(capsys) -> str:
    return capsys.readouterr().err.strip()


def test_a_valid_art_machine_is_accepted(tmp_path):
    assert judge(tmp_path, VALID) == 0


def test_render_writes_a_greyscale_png_beside_the_work(tmp_path):
    assert judge(tmp_path, VALID, "--render") == 0
    png = tmp_path / "w0001.png"
    assert png.is_file()
    from PIL import Image
    with Image.open(png) as img:
        assert img.size == (256, 256)
        assert img.mode == "L"


def test_no_png_is_written_without_render(tmp_path):
    assert judge(tmp_path, VALID) == 0
    assert not (tmp_path / "w0001.png").exists()


def test_line_cap_is_checked_before_anything_runs(tmp_path, capsys):
    # The script would crash if executed; the cap must reject it without doing so.
    source = "\n".join(["# filler"] * 20 + ["raise SystemExit(1)"])
    assert judge(tmp_path, source, "--max-lines", "10") == 1
    assert "21 lines, over the 10-line cap" in reason(capsys)


def test_a_script_that_writes_nothing_is_rejected(tmp_path, capsys):
    assert judge(tmp_path, "print('hello')\n") == 1
    assert "wrote no out/art.npz" in reason(capsys)


def test_a_script_that_raises_is_rejected(tmp_path, capsys):
    assert judge(tmp_path, "import nosuchmodule\n") == 1
    assert "the script failed" in reason(capsys)


def test_a_script_that_never_terminates_is_rejected(tmp_path, capsys):
    assert judge(tmp_path, "while True:\n    pass\n", "--timeout", "2") == 1
    assert "did not finish within 2s" in reason(capsys)


def test_a_script_reaching_the_network_is_rejected(tmp_path, capsys):
    source = PREAMBLE + (
        "import socket\n"
        "socket.create_connection(('1.1.1.1', 80), timeout=3)\n"
        "np.savez('out/art.npz', art=np.zeros((256, 256)))\n"
    )
    if code_viz.sandbox_cmd(tmp_path, "work.py")[0].endswith("bwrap"):
        assert judge(tmp_path, source) == 1
        assert "the script failed" in reason(capsys)
    else:
        pytest.skip("no bubblewrap: nothing is containing the work")


@pytest.mark.parametrize("saved, expected", [
    ("np.zeros((128, 128))", "is (128, 128), not (256, 256)"),
    ("np.zeros((256, 256), dtype=int)", "not a float dtype"),
    ("np.full((256, 256), np.nan)", "contains NaN or infinity"),
    ("np.full((256, 256), np.inf)", "contains NaN or infinity"),
])
def test_the_array_itself_is_checked(tmp_path, capsys, saved, expected):
    assert judge(tmp_path, PREAMBLE + f"np.savez('out/art.npz', art={saved})\n") == 1
    assert expected in reason(capsys)


def test_exactly_one_array_is_required(tmp_path, capsys):
    two = PREAMBLE + (
        "a = np.zeros((256, 256))\n"
        "np.savez('out/art.npz', art=a, sketch=a)\n"
    )
    assert judge(tmp_path, two) == 1
    assert "holds 2 arrays" in reason(capsys)


def test_an_npz_under_any_single_name_is_accepted(tmp_path):
    named = PREAMBLE + "np.savez('out/art.npz', whatever=np.zeros((256, 256)))\n"
    assert judge(tmp_path, named) == 0


def test_a_file_that_is_not_an_npz_is_rejected(tmp_path, capsys):
    source = "from pathlib import Path\nPath('out').mkdir()\nPath('out/art.npz').write_text('nope')\n"
    assert judge(tmp_path, source) == 1
    assert "could not be read as an npz" in reason(capsys)


def test_an_unreadable_work_is_reported_not_crashed(tmp_path, capsys):
    assert code_viz.main([str(tmp_path / "missing.py")]) == 2
    assert "cannot read" in reason(capsys)


def test_render_scales_a_constant_array_flat(tmp_path):
    dest = tmp_path / "flat.png"
    code_viz.render(np.full((256, 256), 0.5), dest)
    from PIL import Image
    with Image.open(dest) as img:
        assert np.asarray(img).max() == 0


def test_render_spans_the_full_range(tmp_path):
    dest = tmp_path / "ramp.png"
    ramp = np.tile(np.linspace(-3.0, 7.0, 256), (256, 1))
    code_viz.render(ramp, dest)
    from PIL import Image
    with Image.open(dest) as img:
        pixels = np.asarray(img)
    assert pixels.min() == 0 and pixels.max() == 255
