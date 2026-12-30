---
id: PY-1
title: Search notes by text
---

## Context
The list grows quickly, and clients need to find notes without loading all of them.

## Acceptance criteria
- AC-1: `GET /notes?q=milk` returns only the notes whose text contains "milk", ignoring case
- AC-2: `GET /notes` without `q`, or with an empty `q`, still returns every note
- AC-3: Special characters in `q` can be URL-encoded: `q=50%25%20off` finds "Get 50% off"

## Out of scope
- Ranking and pagination
