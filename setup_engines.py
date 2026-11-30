"""Download the engines and neural networks the app needs into ./engine.

    python setup_engines.py          # auto: NVIDIA GPU build if nvidia-smi is found, else CPU
    python setup_engines.py --cpu    # force the CPU build
    python setup_engines.py --gpu    # force the NVIDIA CUDA build

Files that already exist are skipped, so it is safe to re-run.
"""
from pathlib import Path
import argparse
import os
import shutil
import sys
import tempfile
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parent
ENGINE_DIR = ROOT / "engine"
MAIA_DIR = ENGINE_DIR / "maia"

LC0_VERSION = "v0.32.1"
LC0_BASE = f"https://github.com/LeelaChessZero/lc0/releases/download/{LC0_VERSION}/"
LC0_BUILDS = {
    "gpu": f"lc0-{LC0_VERSION}-windows-gpu-nvidia-cuda12.zip",  # ~580 MB, CUDA DLLs included
    "cpu": f"lc0-{LC0_VERSION}-windows-cpu-dnnl.zip",           # ~24 MB
}
NETWORK_URL = "https://storage.lczero.org/files/networks-contrib/t1-256x10-distilled-swa-2432500.pb.gz"
MAIA_URL = "https://github.com/CSSLab/maia-chess/releases/download/v1.0/maia-{rating}.pb.gz"
MAIA_RATINGS = range(1100, 2000, 100)
USER_AGENT = "ChessWorkspace-setup/1.0"


def download(url, dest):
    dest = Path(dest)
    if dest.exists():
        print(f"  have {dest.relative_to(ROOT)}")
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_suffix(dest.suffix + ".part")
    print(f"  downloading {url.rsplit('/', 1)[-1]}")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=60) as response, open(partial, "wb") as out:
        total = int(response.headers.get("Content-Length") or 0)
        done = 0
        while chunk := response.read(1 << 20):
            out.write(chunk)
            done += len(chunk)
            if total:
                print(f"\r    {done / total:6.1%} of {total / 1e6:.0f} MB", end="", flush=True)
    print()
    partial.replace(dest)
    return dest


def install_lc0(build):
    if (ENGINE_DIR / "lc0.exe").exists():
        print("  have engine/lc0.exe")
        return
    with tempfile.TemporaryDirectory() as tmp:
        archive = download(LC0_BASE + LC0_BUILDS[build], Path(tmp) / LC0_BUILDS[build])
        print("  extracting")
        with zipfile.ZipFile(archive) as zf:
            for info in zf.infolist():
                name = Path(info.filename).name  # flatten any top-level folder
                if info.is_dir() or not name:
                    continue
                target = ENGINE_DIR / name
                if target.resolve().parent != ENGINE_DIR.resolve():
                    continue
                with zf.open(info) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--gpu", action="store_true", help="NVIDIA CUDA build of lc0")
    group.add_argument("--cpu", action="store_true", help="CPU build of lc0")
    args = parser.parse_args()
    ENGINE_DIR.mkdir(exist_ok=True)

    print("[1/3] Leela Chess Zero (lc0)")
    if os.name != "nt":
        if not (ENGINE_DIR / "lc0").exists():
            print("  Prebuilt lc0 is Windows-only. Build or install lc0 (https://lczero.org/play/download/)")
            print(f"  and place the binary at {ENGINE_DIR / 'lc0'}")
        else:
            print("  have engine/lc0")
    else:
        build = "gpu" if args.gpu else "cpu" if args.cpu else ("gpu" if shutil.which("nvidia-smi") else "cpu")
        print(f"  using the {build.upper()} build")
        install_lc0(build)

    print("[2/3] Leela network")
    if any(ENGINE_DIR.glob("*.pb.gz")):
        print("  have a network in engine/")
    else:
        download(NETWORK_URL, ENGINE_DIR / NETWORK_URL.rsplit("/", 1)[-1])

    print("[3/3] Maia human-move networks")
    for rating in MAIA_RATINGS:
        download(MAIA_URL.format(rating=rating), MAIA_DIR / f"maia-{rating}.pb.gz")

    print("\nDone. Start the app with:  python web_app.py --open")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("\nCancelled.")
