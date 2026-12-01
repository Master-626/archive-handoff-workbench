"""Build the pinned PEP 517 wheel twice and assert byte equality (requires 'build')."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
EPOCH = "1704067200"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, SOURCE_DATE_EPOCH=EPOCH, PYTHONHASHSEED="0")
    with tempfile.TemporaryDirectory() as temp:
        products = []
        for i in range(2):
            # Rebuild in different source paths; omit any stale build/egg metadata.
            root = Path(temp) / str(i)
            root.mkdir()
            for file in ("pyproject.toml", "README.md", "LICENSE"):
                shutil.copyfile(ROOT / file, root / file)
            shutil.copytree(ROOT / "src", root / "src",
                            ignore=shutil.ignore_patterns("__pycache__", "*.egg-info", "*.pyc"))
            out = root / "dist"
            subprocess.run([sys.executable, "-m", "build", "--wheel", "--no-isolation",
                            "--outdir", str(out), str(root)], check=True, env=env)
            wheel, = out.glob("*.whl")
            products.append(wheel)
        a, b = (f.read_bytes() for f in products)
        if a != b:
            raise SystemExit("FAIL: wheels differ")
        dest = args.out / products[0].name
        if dest.exists() and dest.read_bytes() != a:
            raise SystemExit("Refusing to replace a different wheel")
        if not dest.exists():
            with dest.open("xb") as fh:
                fh.write(a)
        print(hashlib.sha256(a).hexdigest(), dest.name)


if __name__ == "__main__":
    main()

