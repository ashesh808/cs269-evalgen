"""
Launches the EvalLoop web app against the LLM server named in config.toml
"""

import argparse
from pathlib import Path

import uvicorn
from dotenv import load_dotenv

from evalloop.app import create_app
from evalloop.config import load_settings
from evalloop.llm import CallLog, LLMClient
from evalloop.loop import Controller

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
    controller = Controller(
        LLMClient(settings.llm, calls), settings.loop, ROOT / settings.paths.run_file, calls
    )
    app = create_app(controller, calls)
    print(f"EvalLoop on http://{settings.server.host}:{settings.server.port}")
    uvicorn.run(app, host=settings.server.host, port=settings.server.port)


if __name__ == "__main__":
    main()
