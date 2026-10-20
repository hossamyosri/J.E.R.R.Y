# J.E.R.R.Y (JARViS)

Voice assistant application (Python). See `PROJECT_ARCHITECTURE.md` and `AI_RULES.md` for current architecture notes.

## Agent skills

### Issue tracker

Issues live as local markdown files under `.scratch/<feature-slug>/`. See `docs/agents/issue-tracker.md`.

### Triage labels

Five canonical triage roles with labels equal to their role names. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context layout (root `GLOSSARY.md` + `docs/adr/`, created lazily). See `docs/agents/domain.md`.
