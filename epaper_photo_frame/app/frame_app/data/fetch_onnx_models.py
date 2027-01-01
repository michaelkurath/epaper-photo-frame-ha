"""Fetch the exact pilot models during local add-on build, never during rendering."""
from hashlib import sha256
from pathlib import Path
from urllib.request import urlopen

MODELS = (
    ("ultraface-slim-320.onnx", "https://raw.githubusercontent.com/Linzaer/Ultra-Light-Fast-Generic-Face-Detector-1MB/dffdddda9794a50607cba8f318507a28c1c27cab/models/onnx/version-slim-320.onnx",
     "e9adbd0f920ddcce9368434c4d34d72520dc0c19b526fd44b4ef49bde2c3b1a8"),
    ("u2netp.onnx", "https://github.com/danielgatis/rembg/releases/download/v0.0.0/u2netp.onnx",
     "309c8469258dda742793dce0ebea8e6dd393174f89934733ecc8b14c76f4ddd8"),
)

def main():
    directory = Path(__file__).parent / "onnx"
    directory.mkdir(exist_ok=True)
    for filename, url, digest in MODELS:
        target = directory / filename
        if target.is_file() and sha256(target.read_bytes()).hexdigest() == digest:
            continue
        with urlopen(url, timeout=60) as response:
            contents = response.read(8 * 1024 * 1024 + 1)
        if len(contents) > 8 * 1024 * 1024 or sha256(contents).hexdigest() != digest:
            raise ValueError(f"Model integrity check failed: {filename}")
        temporary = target.with_suffix(".tmp")
        temporary.write_bytes(contents)
        temporary.replace(target)

if __name__ == "__main__":
    main()
