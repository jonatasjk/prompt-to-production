import { readFile } from "node:fs/promises";
import { createServer } from "node:http";
import { addTask, listTasks } from "./tasks.js";

const page = new URL("../public/index.html", import.meta.url);

async function readJson(request) {
  let text = "";
  for await (const chunk of request) text += chunk;
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
}

function sendJson(response, status, body) {
  response.writeHead(status, { "content-type": "application/json" });
  response.end(JSON.stringify(body));
}

async function route(db, request, response) {
  const { pathname } = new URL(request.url, "http://localhost");
  if (request.method === "GET" && pathname === "/") {
    response.writeHead(200, { "content-type": "text/html; charset=utf-8" });
    return response.end(await readFile(page));
  }
  if (request.method === "GET" && pathname === "/api/tasks") {
    return sendJson(response, 200, await listTasks(db));
  }
  if (request.method === "POST" && pathname === "/api/tasks") {
    const body = await readJson(request);
    const title = typeof body?.title === "string" ? body.title.trim() : "";
    if (!title) return sendJson(response, 400, { error: "title is required" });
    return sendJson(response, 201, await addTask(db, title));
  }
  return sendJson(response, 404, { error: "not found" });
}

export function createApp(db) {
  return createServer((request, response) => {
    route(db, request, response).catch((error) => {
      console.error(error);
      if (!response.headersSent) sendJson(response, 500, { error: "internal error" });
      else response.end();
    });
  });
}
