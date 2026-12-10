# src

The `evalfinity` package, one module per stage, with the layer order enforced by `lint-imports`.

```
evalfinity/
├── config.py    config.toml and the loop variables the settings popup edits
├── prompts/     jinja prompts for drafting, proposing and judging
├── llm.py       one client per provider, thinking switches, schema replies and the call log
├── state.py     the run: samples, criteria and the samples x criteria table
├── logic.py     follows, necessity and unexplained negatives, with no LLM
├── render.py    SVG to PNG through ImageMagick
├── steps.py     draft, propose and judge calls
├── loop.py      the controller running rounds, both levels and the end of a run
├── export.py    the run as one zip
├── app.py       FastAPI routes and the static page
└── web/         page, styles, fonts and the logo
```
