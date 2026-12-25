# Latch — Groq tool-calling layer

Python layer that lets models on the Groq chat completions API call typed Python functions. Code is in `toolcall/`. Run the tests with `python -m pytest` (no network, no API key). Never commit `.env` or an API key: this repo is public.

## Decision records (mandatory)
`docs/decisions/` documents every architectural and logic decision. Follow the rules in `docs/decisions/README.md`.

Whenever a change adds or changes major logic (a new module, a changed control flow, a new failure mode, a new dependency, a changed default such as timeouts, retries or max_turns, or a reversed decision):
- Update or add the matching `NN-*.md` record **in the same change**, before calling the work done.
- Keep "Where it lives" accurate: real file paths and function names. Flip **Proposed → Accepted** when the code exists.
- Never rewrite a reversed decision. Mark it `Superseded by NN` and add a new record.
- Update the index table and the flow diagram in `docs/decisions/README.md`.
- Add an entry to `docs/BUILD_LOG.md`: what was done, what was skipped and why, the test evidence, and a link to the decision record.
