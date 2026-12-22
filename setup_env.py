"""Create the project environment and optionally install the official IBKR client."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import venv


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ibapi", type=Path, help="Official TWS API source/pythonclient directory")
    args = parser.parse_args()
    if sys.version_info < (3, 11):
        parser.error("Python 3.11 or newer is required.")
    client = args.ibapi
    if client:
        client = client.expanduser().resolve()
        if not any((client / file).is_file() for file in ("setup.py", "pyproject.toml")):
            parser.error(f"Expected setup.py or pyproject.toml in {client}")

    env = Path(__file__).resolve().parent / ".venv"
    python = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not env.exists():
        venv.create(env, with_pip=True)
    if not (env / "pyvenv.cfg").is_file() or not python.is_file():
        parser.error(f"Invalid environment at {env}. Move it aside and retry.")

    def run(*args):
        subprocess.run([str(python), "-I", *args], check=True)

    run("-c", "import sys; sys.exit(0 if sys.version_info >= (3,11) and "
        "sys.prefix != sys.base_prefix else 'Recreate .venv with Python 3.11 or newer')")
    if client:
        run("-m", "pip", "install", str(client))
        run("-c", "from ibapi.client import EClient; from ibapi.wrapper import EWrapper; "
            "from ibapi.contract import Contract; print('IBKR imports OK')")
    if os.name == "nt":
        run("-m", "pip", "install", "tzdata")
    run("-m", "pip", "check")
    print(f"Project interpreter: {python}")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as exc:
        sys.exit(exc.returncode)
