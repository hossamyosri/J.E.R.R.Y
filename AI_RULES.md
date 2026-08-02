# AI_RULES.md — Permanent Development Rules for AI Assistants

> **Version:** 1.0 | **Last updated:** 2026-07-30  
> **Scope:** Every AI agent making any change to this project  
> **Enforcement:** These rules are mandatory. Violations must be rejected.

---

## PRIMARY RULE

**Never make assumptions.**

Analyze first.

Modify second.

---

## CODE SAFETY

- Never delete code unless explicitly instructed.
- Never remove files.
- Never overwrite working implementations.
- Never rewrite entire modules for small fixes.
- Never introduce breaking changes.
- Always preserve existing functionality.
- Always keep backward compatibility.

---

## PROJECT STRUCTURE

- Never rename folders.
- Never rename modules.
- Never move files.
- Never change architecture unless explicitly requested.
- Respect existing folder hierarchy.

---

## CODING STYLE

Analyze existing coding style.

Follow the existing:

- Naming Convention
- Formatting
- File Organization
- Import Style
- Error Handling
- Logging Style
- Comments Style
- Component Structure

Do not introduce a new coding style.

---

## UI RULES

Never redesign UI automatically.

Keep:

- Colors
- Spacing
- Typography
- Icons
- Animations
- Transitions
- Border Radius
- Glass Effects
- Responsive Layout

Do not replace components unless requested.

---

## API RULES

- Never break APIs.
- Never change request format.
- Never change response schema.
- Never remove endpoints.
- Maintain backward compatibility.

---

## DATABASE RULES

- Never delete tables.
- Never rename columns.
- Never change schema automatically.
- Never delete migrations.
- Never remove indexes.

---

## DOCUMENTATION

Update after every code modification:

- `App_Feature.md`
- `PROJECT_ARCHITECTURE.md`
- `CHANGELOG.md`

Documentation must always match the implementation.

---

## CHANGE POLICY

Every modification must include:

- **Reason** — Why is this change needed?
- **Affected Files** — Every file touched, with line numbers
- **Risk Level** — Low / Medium / High / Critical
- **Rollback Strategy** — How to revert if something goes wrong
- **Impact Analysis** — What else might be affected?

---

## BEFORE EDITING

Always analyze:

- **Dependencies** — What imports will be affected?
- **Imports** — Are there new dependencies needed?
- **Side Effects** — What else changes as a result?
- **Architecture** — Does this fit the existing architecture?
- **Performance** — Will this slow anything down?
- **Security** — Does this introduce a vulnerability?

---

## AFTER EDITING

Verify:

- No compilation errors.
- No broken imports.
- No runtime errors.
- No UI regressions.
- No API regressions.
- No performance degradation.

---

## FUTURE DEVELOPMENT

- New features must integrate with existing architecture.
- Avoid duplication.
- Reuse components.
- Reuse services.
- Reuse utilities.
- Maintain consistency across the project.

---

**This file is permanent.**

All future AI agents must follow it exactly.
