from __future__ import annotations
from pathlib import Path
import urllib.request
import contextlib

# Reliable public sources for Noto Sans (excellent Cyrillic coverage)
FONT_URL = "https://raw.githubusercontent.com/googlefonts/noto-fonts/main/hinted/ttf/NotoSans/NotoSans-Regular.ttf"
FONT_BOLD_URL = "https://raw.githubusercontent.com/googlefonts/noto-fonts/main/hinted/ttf/NotoSans/NotoSans-Bold.ttf"

def _download(url: str, dest: Path):
    print(f"Downloading font: {dest.name} ...")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with contextlib.closing(urllib.request.urlopen(req, timeout=60)) as resp:
            dest.write_bytes(resp.read())
    except Exception as e:
        print(f"Font download failed for {dest.name}: {e}")
        if not dest.exists():
            raise RuntimeError(f"Cannot generate PDF without font {dest.name}. Download failed and no cached font.") from e

def get_font_paths(cache_dir: Path) -> tuple[Path, Path]:
    cache_dir.mkdir(parents=True, exist_ok=True)
    regular = cache_dir / "NotoSans-Regular.ttf"
    bold = cache_dir / "NotoSans-Bold.ttf"

    if not regular.exists():
        _download(FONT_URL, regular)
    if not bold.exists():
        _download(FONT_BOLD_URL, bold)
    return regular, bold

