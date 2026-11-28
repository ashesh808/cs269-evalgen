# tests

Unit tests mirror the `src` modules and use a scripted chat stand-in from `conftest.py`, so the default run needs no network.
Live tests under `integration/` are marked `slow` and call the server in `config.toml` with `API_KEY`.

```
conftest.py          FakeChat and a toy model where drafts are red or blue squares
test_scoring.py      score, error weights, decay, stop rule
test_steps.py        reply extraction, judge parsing, proposer limits
test_loop.py         full rounds, stop and resume, failures
test_app.py          the JSON API and export zip
integration/         uv run pytest -m slow
```
