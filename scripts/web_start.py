"""Container entry for the hosted Yuma Debugger.

  python scripts/web_start.py                    serve the app (unpacks native-zst/ first if an image still ships it)
  python scripts/web_start.py unpack SRC DST     SRC/<tag>.zst -> DST/<tag>/replay-runner (the Dockerfile's build stage)

The native runners (subtensor's own epoch, one per runtime tag) travel zstd-compressed, about 7 MB each instead of 22."""
import os, sys, time
from pathlib import Path

APP = Path(__file__).resolve().parents[1]


def unpack(src: Path, dst: Path) -> int:
    from compression import zstd   # Python 3.14 standard library
    t0, n = time.time(), 0
    for z in sorted(src.glob("*.zst")) if src.exists() else []:
        out = dst / z.stem / "replay-runner"
        if out.exists():
            continue
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_suffix(".part")
        with zstd.open(z, "rb") as f, open(tmp, "wb") as g:
            while chunk := f.read(1 << 22):
                g.write(chunk)
        tmp.chmod(0o755)
        tmp.rename(out)
        n += 1
    if n:
        print(f"native runners unpacked: {n} in {time.time() - t0:.1f}s -> {dst}", flush=True)
    return n


if __name__ == "__main__":
    if sys.argv[1:2] == ["unpack"]:
        unpack(Path(sys.argv[2]), Path(sys.argv[3]))
        sys.exit(0)
    os.chdir(APP)
    sys.path.insert(0, str(APP))
    unpack(APP / "native-zst", Path(os.environ.get("YUMA_NATIVE_BIN_DIR", APP / "native-bin")))
    import uvicorn
    uvicorn.run("yumareplay.web:app", host="0.0.0.0", port=int(os.environ.get("PORT", 8080)), workers=1)
