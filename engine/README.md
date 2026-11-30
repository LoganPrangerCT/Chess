# engine/

Run `python setup_engines.py` from the project root to fill this folder. It downloads:

- `lc0.exe` and its libraries: [Leela Chess Zero](https://lczero.org) (GPL-3.0)
- a Leela network (`*.pb.gz`), which lc0 finds automatically in this folder
- `maia/maia-1100.pb.gz` … `maia-1900.pb.gz`: [Maia](https://github.com/CSSLab/maia-chess) human-move nets (GPL-3.0)

Nothing in here except this file is committed to git.
