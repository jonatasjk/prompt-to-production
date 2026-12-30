---
id: WEB-1
title: Mark tasks as done
---

## Context
People want to see what's left to do without deleting finished tasks.

## Acceptance criteria
- AC-1: Each task in the list has a checkbox labelled with the task's title. Checking it marks the task as done, and unchecking it marks it as not done
- AC-2: The state of each checkbox is the same after a reload
- AC-3: `PATCH /api/tasks/:id` with `{"done": true}` or `{"done": false}` updates the task and returns it with its `done` field. An unknown id returns 404, and a `done` that isn't a boolean returns 400
- AC-4: Tasks that already exist in the database when this is released are shown as not done

## Out of scope
- Deleting and filtering tasks
