# A complete interface comes before the adaptation layer, and the first release follows Stage 2

Stage 2 was "Shape": the automatic adaptations, looks, Undo, locks and Settings. When Stage 1 finished, the real chat used five skeletons and showed answers as text only, so most adaptations had nothing to adapt. The work is now two stages. **Pre-Stage 2** completes the interface: everything a person sees and uses that involves no learning. **Stage 2** is the adaptation layer working completely in that interface, and the first release comes at its end. Stages 3 and 4 keep their meaning and ship as updates.

## Considered options

- **Plan by release, cutting across the layers**, with memory in the first release. Rejected: it mixed three stages' designs into one and blurred what Stage 2 was for.
- **Release at the end of Pre-Stage 2.** Rejected: a complete chat product that adapts nothing would present Implicity as something it is not.
- **Renumber the stages.** Rejected: about 25 references and one ADR title use the current numbers. "Pre-Stage 2" adds a stage without touching them.

## Consequences

- Two things are pulled forward into Stage 2 from Stage 3, because a complete adaptation layer needs them: the five predefined kinds, so that learning is not one blended value, and answer style, whose signals already flow. Custom kinds and memory stay in Stage 3.
- The project panel adaptation leaves Stage 2, since projects are Stage 3. Stage 2 builds seven of the eight automatic adaptations.
- Look offers leave Stage 2. Nothing in Stage 2 can produce one, since Hermes proposals are Stage 3. Stage 2 has look choice among six presets.
- A basic Home is pulled forward into Pre-Stage 2 so the app opens on it. Home that learns stays in Stage 4.
- Pre-Stage 2 closes with the owner's own sign-off that the product is presentable, because that cannot be tested.
