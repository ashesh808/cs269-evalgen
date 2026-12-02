# CS 269 final deliverables

| Deliverable | Source | Format |
| --- | --- | --- |
| Final paper | [main.tex](final-paper/main.tex) and [references.bib](final-paper/references.bib) | LaTeX article |
| Final presentation | [PDF](final-presentation/convergence.pdf) and [Beamer source](final-presentation/main.tex) | Four 16:9 slides |

Replace the bracketed prompts in the paper with your findings. Use the paper's bibliography file
for citations and keep figures alongside the source that includes them.

## Build locally

Run these commands from the repository root with Tectonic installed.

```sh
(cd deliverables/final-paper && mkdir -p build && tectonic --outdir build main.tex)
(cd deliverables/final-presentation && mkdir -p build && tectonic --outdir build main.tex)
```

Each build writes `build/main.pdf` inside its own folder. With a TeX distribution and `latexmk`, run
`latexmk -pdf -outdir=build main.tex` from the corresponding folder. On Overleaf, create a project
for each deliverable and upload the files from its folder.

## Five-minute talk

| Time | Slide | Speaking cue |
| --- | --- | --- |
| 0:55 | Research question | Point out the icon on the left and the proposed lunch order on the right. Ask whether successive ratings lead to stable criteria within each task. |
| 1:10 | How EvalLoop learns | Walk through generation, rating, and rule checks. Use the rejected clock badge to show how a specific preference becomes a candidate rule. |
| 1:35 | Where the trials stopped | Follow the lines from round 1 to 4. The Design Loop kept the same four rules across its last two rounds and met its stability rule. Decision Loop had just added its first rule when it hit the cap. |
| 1:20 | Will the criteria hold? | Explain what one AI-rated run per mode tells us. Propose repeated human-rated runs and a check against ratings on new examples. |

## Convergence pilots

The screenshots show round 2 of two exploratory runs. An AI assistant rated each run using a
fixed rubric. Both used `zai/glm-5.3-flash`, four samples per round, a four-round limit, and a
two-quiet-round convergence setting. Proposal support was set to one unexplained rejection. The
results describe these two runs. [EvalLoop classroom app](https://cs269-evalloop.vercel.app/)

- **Design Loop** used the prompt “Design a simple monochrome SVG icon for lunch delivery. Use a
  recognizable takeaway bag and make it readable at 32px.” The rubric favored a clear bag
  silhouette, monochrome simplicity, and legibility at 32 px. The clock badge in the screenshot
  earned a No. The round update added a criterion against a circle in the upper-right corner.
- **Decision Loop** used the prompt “Get me lunch from DoorDash before my next meeting.” The
  one-time task used simulated DoorDash listings, a $20 budget, and 35 minutes until the meeting.
  The rubric accepted an eligible order and allowed clarification when a missing detail blocked
  an order. The first two rounds received only approvals. The app learned one criterion by the
  four-round limit.

| Mode | Ratings | Active criteria after rounds 1–4 | App stop condition |
| --- | ---: | --- | --- |
| Design Loop | 16 | 3, 4, 4, 4 | Converged after round 4 |
| Decision Loop | 16 | 0, 0, 0, 1 | Reached the round limit |
