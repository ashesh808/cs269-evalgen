"""
Launches the Evalfinity web app against the LLM provider in config.toml
"""

import argparse
from pathlib import Path

import uvicorn
from dotenv import load_dotenv

from evalfinity.app import create_app
from evalfinity.config import load_settings
from evalfinity.llm import CallLog, LLMClient
from evalfinity.loop import Controller

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    """
    Parses the config path, loads .env secrets, and serves the app until interrupted
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "config.toml")
    args = parser.parse_args()

    load_dotenv(ROOT / ".env")
    settings = load_settings(args.config)
    calls = CallLog(ROOT / settings.paths.calls_file)
    client = LLMClient(settings.llm, calls)
    controller = Controller(client, settings.loop, ROOT / settings.paths.run_file, calls)
    app = create_app(controller, calls, client)
    print(f"Evalfinity on http://{settings.server.host}:{settings.server.port}")
    uvicorn.run(app, host=settings.server.host, port=settings.server.port)


if __name__ == "__main__":
    main()
