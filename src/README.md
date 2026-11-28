# src

The `evalloop` package, one module per stage, with the layer order enforced by `lint-imports`.

```
evalloop/
├── config.py    config.toml and the loop variables the settings popup edits
├── prompts/     jinja prompts for drafting, proposing and judging
├── llm.py       chat client with thinking toggle, schema replies, retries and the call log
├── state.py     the run: samples, criteria and the samples x criteria table
├── scoring.py   per-criterion score with decay and the stop rule
├── steps.py     draft, propose and judge calls
├── loop.py      the controller running rounds in the background
├── export.py    the run as one zip
├── app.py       FastAPI routes and the static page
└── web/         page, styles and fonts, after kkuroma.github.io/public/evalgen
```
