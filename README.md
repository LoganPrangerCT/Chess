# Chess Workspace

A local, private chess trainer in your browser. Everything runs on your own computer: no account, no cloud.

- **Play Bot**: play human-like bots from about 1100 to 1900 (Maia) or full-strength Leela, with a live coach, hints, and undo/redo.
- **Game Review**: full review with move grades (Best, Great, Mistake, Blunder…), accuracy, an eval graph, estimated rating, and engine analysis. Import your Chess.com games by username.
- **Puzzles**: rated Lichess puzzles with spaced repetition, theme drills, an openings trainer, and puzzles made from your own mistakes.
- **Scanner**: share your screen with a board on it (e.g. a game on another site), and it reads the position.

Engines: [Leela Chess Zero](https://lczero.org) for analysis and [Maia](https://maiachess.com) for human-like play.

## Requirements

- Windows 10 or 11 (macOS/Linux work if you build or install `lc0` yourself; see below)
- Python 3.12 (the Windows installer can install it for you using Windows Package Manager).
- About 1 GB of free disk space (the puzzle database is about 300 MB)
- **Optional:** an NVIDIA GPU makes the engine much faster. Without one, it uses your CPU.

## Install

On Windows, download the repository using **Code → Download ZIP** on GitHub and extract the ZIP. Double-click **`Install Chess.cmd`** in the extracted folder. It installs Python 3.12 if needed, sets up the Python packages, and downloads the chess engines and networks. Then double-click **`Launch Chess.cmd`**. Internet access is required for setup. If Windows Package Manager is unavailable, install [Python 3.12](https://www.python.org/downloads/) yourself and run the installer again.

For manual installation:

```powershell
git clone https://github.com/LoganPrangerCT/Chess.git
cd Chess
pip install -r requirements.txt
python setup_engines.py
```

`setup_engines.py` downloads the engine and networks into `engine/`. It picks the NVIDIA build automatically if `nvidia-smi` is found (about 580 MB), otherwise the CPU build (about 25 MB). Force one with `--gpu` or `--cpu`.

## Run

Double-click **`Launch Chess.cmd`**, or run:

```powershell
python web_app.py --open
```

The app opens at <http://127.0.0.1:8768>. It only listens on your own machine, so nobody else on your network can reach it.

The first time you open **Puzzles**, it offers to download the Lichess puzzle database (about 300 MB). Your games, puzzle progress, and rating are saved in `data/workspace.db`.

## Troubleshooting

| Problem | Fix |
| --- | --- |
| Header says **Engine unavailable** | Run `python setup_engines.py`. Check that `engine/lc0.exe` exists. |
| GPU build won't start | Update your NVIDIA driver, or reinstall with the CPU build: delete `engine/`, then run `python setup_engines.py --cpu`. |
| Force a specific lc0 backend | Set the `LC0_BACKEND` environment variable, e.g. `set LC0_BACKEND=blas` |
| `pip` or `python` not found | Reinstall Python with **Add to PATH** ticked, or use `py -m pip install -r requirements.txt`. |
| Port 8768 already in use | `Launch Chess.cmd` opens the service using that port in your browser. |

**macOS / Linux:** install lc0 (e.g. `brew install lc0`, or [build it](https://github.com/LeelaChessZero/lc0)) and copy or link the binary to `engine/lc0`. Then run `python setup_engines.py` to fetch the networks.

## Tests

```powershell
python -m unittest discover -s tests -t .
```

## Credits & licenses

The code is under the [MIT License](LICENSE). Bundled and downloaded third-party pieces keep their own licenses:

- [Leela Chess Zero](https://github.com/LeelaChessZero/lc0) and its networks: GPL-3.0 (downloaded, not bundled)
- [Maia Chess](https://github.com/CSSLab/maia-chess) networks, CSSLab, University of Toronto: GPL-3.0 (downloaded, not bundled)
- Lichess [puzzle database](https://database.lichess.org/#puzzles): CC0 (downloaded on demand)
- [lichess-org/chess-openings](https://github.com/lichess-org/chess-openings): CC0
- cburnett pieces by Colin M.L. Burnett: GPLv2+ / CC-BY-SA 3.0
- [fenshot](https://github.com/scoriiu/fenshot) board-recognition model: MIT
- Endgame tablebase lookups use the public [Lichess tablebase API](https://tablebase.lichess.ovh).

See [ARCHITECTURE.md](ARCHITECTURE.md) for how the code is organized.
