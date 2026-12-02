# Setup prompt

Not comfortable with the command line? Copy everything in the box below into an AI coding assistant (Claude Code, Cursor, ChatGPT…) running on your computer, and it will set the app up for you.
Prefer to do it yourself? Follow the **Downloads** list further down.

---

```text
Set up the "Chess Workspace" app from https://github.com/LoganPrangerCT/Chess on this computer.

1. Check that Python 3.10 or newer is installed (`python --version` or `py --version`).
   If it isn't, tell me to install it from https://www.python.org/downloads/ with
   "Add python.exe to PATH" ticked, then stop.
2. Clone the repo (or use the folder I'm already in if it contains web_app.py):
   git clone https://github.com/LoganPrangerCT/Chess.git
3. In the repo folder, install the Python packages:
   python -m pip install -r requirements.txt
4. Download the engine and neural networks:
   python setup_engines.py
   It picks the NVIDIA GPU build if `nvidia-smi` exists, otherwise the CPU build.
   If the GPU build fails to start later, delete the engine/ folder contents
   (except README.md) and run: python setup_engines.py --cpu
5. Verify the engine folder contains lc0.exe, at least one *.pb.gz network file,
   and engine/maia/maia-1100.pb.gz through maia-1900.pb.gz (9 files).
6. Run the tests: python -m unittest discover -s tests -t .
7. Start the app: python web_app.py --open
   It should open http://127.0.0.1:8768 and the header should show "Leela · GPU" or "Leela · CPU".
   After that I can just double-click "Launch Chess.cmd".

On macOS or Linux, the prebuilt lc0 is Windows-only: install lc0 (`brew install lc0`
on macOS, or build from https://github.com/LeelaChessZero/lc0), copy or symlink the
binary to engine/lc0, then run setup_engines.py to fetch the networks.

Do not commit or upload anything in engine/ or data/; they are personal or large files.
```

---

## Downloads

`setup_engines.py` fetches all of this automatically. These are the exact files if you'd rather do it by hand.

### 1. Leela Chess Zero engine (lc0 v0.32.1). Pick one and unzip into `engine/`

| Your computer | File | Size |
| --- | --- | --- |
| NVIDIA graphics card | [lc0-v0.32.1-windows-gpu-nvidia-cuda12.zip](https://github.com/LeelaChessZero/lc0/releases/download/v0.32.1/lc0-v0.32.1-windows-gpu-nvidia-cuda12.zip) | ~580 MB |
| Anything else | [lc0-v0.32.1-windows-cpu-dnnl.zip](https://github.com/LeelaChessZero/lc0/releases/download/v0.32.1/lc0-v0.32.1-windows-cpu-dnnl.zip) | ~24 MB |

Unzip so that `engine/lc0.exe` exists. Don't leave it in a subfolder.

### 2. Leela network: into `engine/`

The lc0 zip usually includes a network (`791556.pb.gz`). If `engine/` has no `*.pb.gz` file, download
[t1-256x10-distilled-swa-2432500.pb.gz](https://storage.lczero.org/files/networks-contrib/t1-256x10-distilled-swa-2432500.pb.gz) (~35 MB).
lc0 finds any network in its own folder automatically. Stronger, larger nets are listed at <https://lczero.org/play/networks/bestnets/>.

### 3. Maia human-move networks: into `engine/maia/`

All nine, from <https://github.com/CSSLab/maia-chess/releases/tag/v1.0> (~1.3 MB each):

```
https://github.com/CSSLab/maia-chess/releases/download/v1.0/maia-1100.pb.gz
https://github.com/CSSLab/maia-chess/releases/download/v1.0/maia-1200.pb.gz
https://github.com/CSSLab/maia-chess/releases/download/v1.0/maia-1300.pb.gz
https://github.com/CSSLab/maia-chess/releases/download/v1.0/maia-1400.pb.gz
https://github.com/CSSLab/maia-chess/releases/download/v1.0/maia-1500.pb.gz
https://github.com/CSSLab/maia-chess/releases/download/v1.0/maia-1600.pb.gz
https://github.com/CSSLab/maia-chess/releases/download/v1.0/maia-1700.pb.gz
https://github.com/CSSLab/maia-chess/releases/download/v1.0/maia-1800.pb.gz
https://github.com/CSSLab/maia-chess/releases/download/v1.0/maia-1900.pb.gz
```

Without these, bots play Leela moves instead of human-like ones, and Review skips the Maia rating estimate.

### 4. Lichess puzzle database (optional, inside the app)

Open **Puzzles** and click **Import** next to "Lichess database". The app downloads
<https://database.lichess.org/lichess_db_puzzle.csv.zst> (~300 MB) into `data/` and imports about 150k puzzles.
Until then, puzzles come only from your own reviewed games.

### Final layout

```
engine/
  lc0.exe  (+ its .dll files)
  791556.pb.gz            <- or another *.pb.gz network
  maia/
    maia-1100.pb.gz … maia-1900.pb.gz
data/                     <- created by the app: your games, puzzle progress, rating
```
