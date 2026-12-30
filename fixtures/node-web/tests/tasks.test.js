import assert from "node:assert/strict";
import { after, before, beforeEach, test } from "node:test";
import { createApp } from "../src/app.js";
import { connect, migrate } from "../src/tasks.js";

const db = connect();
const app = createApp(db);
let url;

before(async () => {
  await migrate(db);
  await new Promise((resolve) => app.listen(0, "127.0.0.1", resolve));
  url = `http://127.0.0.1:${app.address().port}/api/tasks`;
});

beforeEach(() => db.query("TRUNCATE tasks RESTART IDENTITY"));

after(async () => {
  app.closeAllConnections();
  await new Promise((resolve) => app.close(resolve));
  await db.end();
});

function post(body) {
  return fetch(url, { method: "POST", body: JSON.stringify(body) });
}

test("adds and lists tasks", async () => {
  const created = await post({ title: "Write docs" });
  assert.equal(created.status, 201);
  const tasks = await (await fetch(url)).json();
  assert.deepEqual(tasks.map((task) => task.title), ["Write docs"]);
});

test("rejects an empty title", async () => {
  assert.equal((await post({ title: " " })).status, 400);
});
