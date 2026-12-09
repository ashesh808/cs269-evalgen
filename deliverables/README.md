# CS 269 deliverables

## Hackathon

- [Hackathon report](hackathon/hackathon-report.pdf)
- [Agent implementation transcript](<hackathon/agent transcript evalgen implementation.pdf>)

## Final

| Deliverable | Source | Format |
| --- | --- | --- |
| CriteriaLoop | [PDF](final/final-paper/CriteriaLoop.pdf), [LaTeX source](final/final-paper/main.tex), and [bibliography](final/final-paper/references.bib) | ACM manuscript |
| Final presentation | [PDF](final/final-presentation/final_presentation.pdf) and [Beamer source](final/final-presentation/main.tex) | 16:9 slides |

### Build locally

Run these commands from the repository root with Tectonic installed.

```sh
(cd deliverables/final/final-paper && mkdir -p build && tectonic --outdir build main.tex)
(cd deliverables/final/final-presentation && mkdir -p build && tectonic --outdir build main.tex)
```

Each build writes `build/main.pdf` inside its own folder. With a TeX distribution and `latexmk`, run
`latexmk -pdf -outdir=build main.tex` from the corresponding folder. On Overleaf, create a project
for each deliverable and upload the files from its folder.

### Convergence pilots

An AI assistant rated each exploratory run using a fixed rubric. Both pilots used
`zai/glm-5.3-flash`, four samples per round, a four-round limit, and a two-quiet-round convergence
setting. Proposal support was set to one unexplained rejection. [EvalLoop classroom app](https://cs269-evalloop.vercel.app/)

- **Design Loop** used the prompt “Design a simple monochrome SVG icon for lunch delivery. Use a
  recognizable takeaway bag and make it readable at 32px.” The rubric favored a clear bag
  silhouette, monochrome simplicity, and legibility at 32 px. The clock badge in the
  [pilot screenshot](final/final-presentation/assets/design-loop.png) earned a No. The round update
  added a criterion against a circle in the upper-right corner.
- **Decision Loop** used the prompt “Get me lunch from DoorDash before my next meeting.” The
  one-time task used simulated DoorDash listings, a $20 budget, and 35 minutes until the meeting.
  The rubric accepted an eligible order and allowed clarification when a missing detail blocked
  an order. The first two rounds received only approvals. The app learned one criterion by the
  four-round limit.

| Mode | Ratings | Active criteria after rounds 1–4 | App stop condition |
| --- | ---: | --- | --- |
| Design Loop | 16 | 3, 4, 4, 4 | Converged after round 4 |
| Decision Loop | 16 | 0, 0, 0, 1 | Reached the round limit |

### File explorer icon run

The supplied [Design Loop screenshot](final/final-presentation/assets/design-file-explorer.png) shows
the Samples view for “Design an icon for file explorer.” The first five rounds received 1, 1, 6,
7, and 8 Yes or Hard Yes ratings out of eight drafts each.

### DoorDash follow-up

The new Decision Loop screenshots come from a run of the deployed app with the same one-time
request, $20 budget, and 35-minute deadline. An AI assistant applied the pilot rubric to 25
simulated decisions across six complete four-card batches and one card from batch seven. The run
recorded 11 agreements and 14 disagreements, including five Hard No ratings. Selecting **I'm done**
generated the [decision policy](final/final-presentation/doordash-policy.txt) from those ratings.
The download preserves the app's standard session-status text. The policy captures a total-cost
limit and adds a familiarity rule outside the rating rubric. The deadline appears in the objective only.
