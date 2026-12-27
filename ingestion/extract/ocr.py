"""OCR fallback for scanned PDF pages (task P4.2)."""

from __future__ import annotations

import logging
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class OcrResult:
    path: Path
    used_ocr: bool
    message: str = ""


def ocr_pdf(path: Path, output: Path) -> OcrResult:
    """Run ocrmypdf --skip-text and return the OCR copy, if available."""
    executable = shutil.which("ocrmypdf")
    if executable is None:
        return OcrResult(path=path, used_ocr=False, message="ocrmypdf not installed")
    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        subprocess.run(
            [executable, "--skip-text", "--deskew", str(path), str(output)],
            check=True,
            capture_output=True,
            text=True,
        )
    except subprocess.CalledProcessError as exc:
        logger.warning("OCR failed for %s: %s", path, exc.stderr.strip())
        return OcrResult(path=path, used_ocr=False, message="OCR failed")
    return OcrResult(path=output, used_ocr=True)
