#!/usr/bin/env python3
"""Install hash-pinned English language data for PyMuPDF's bundled OCR engine."""

import hashlib
import json
import os
import tempfile
from pathlib import Path

import httpx

URL = "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/4.1.0/eng.traineddata"
SHA256 = "7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2"
DIRECTORY = Path(__file__).resolve().parent / ".ocr" / "tessdata"


def main():
    DIRECTORY.mkdir(parents=True, exist_ok=True)
    path = DIRECTORY / "eng.traineddata"
    if path.exists() and hashlib.sha256(path.read_bytes()).hexdigest() == SHA256:
        data = path.read_bytes()
    else:
        response = httpx.get(URL, timeout=60, follow_redirects=False)
        response.raise_for_status()
        data = response.content
        if hashlib.sha256(data).hexdigest() != SHA256:
            raise ValueError("OCR language data hash mismatch")
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=DIRECTORY, delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(data)
            os.replace(temporary, path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    manifest = {
        "source_url": URL,
        "release": "tessdata_fast/4.1.0",
        "language": "eng",
        "sha256": SHA256,
        "bytes": len(data),
        "license": "Apache-2.0",
        "license_url": "https://github.com/tesseract-ocr/tessdata_fast/blob/4.1.0/LICENSE",
    }
    (DIRECTORY / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"OCR language data ready: {path}")


if __name__ == "__main__":
    main()
