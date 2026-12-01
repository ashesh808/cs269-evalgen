# tests

Unit tests mirror the `src` modules and use a scripted chat stand-in from `conftest.py`, so the default run needs no network.
Live tests under `integration/` are marked `slow` and call the provider in `config.toml` with `API_KEY` from `.env`.

```
conftest.py          FakeChat and a toy model where drafts are red or blue squares
test_logic.py        follows, necessity, unexplained negatives
test_steps.py        reply extraction, judge parsing, proposer limits
test_loop.py         both levels, probes, pins, bans, ending a run, stop and resume
test_app.py          the JSON API and export zip
test_llm.py          the provider client and thinking switches
integration/         uv run pytest -m slow
```
