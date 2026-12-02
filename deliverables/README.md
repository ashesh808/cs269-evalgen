# CS 269 final deliverables

| Deliverable | Source | Format |
| --- | --- | --- |
| Final paper | [main.tex](final-paper/main.tex) and [references.bib](final-paper/references.bib) | LaTeX article |
| Final presentation | [main.tex](final-presentation/main.tex) | 16:9 Beamer |

Replace the bracketed prompts with your paper or slide content. Use the paper's bibliography file
for citations and keep figures alongside the source that includes them. The starters use standard
LaTeX classes so you can adapt them to the course's submission format.

## Build locally

Run these commands from the repository root with Tectonic installed.

```sh
(cd deliverables/final-paper && mkdir -p build && tectonic --outdir build main.tex)
(cd deliverables/final-presentation && mkdir -p build && tectonic --outdir build main.tex)
```

Each build writes `build/main.pdf` inside its own folder. With a TeX distribution and `latexmk`, run
`latexmk -pdf -outdir=build main.tex` from the corresponding folder. On Overleaf, create a project
for each deliverable and upload the files from its folder.
