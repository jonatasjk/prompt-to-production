import pg from "pg";

export function connect(port = process.env.DB_PORT ?? 5432) {
  return new pg.Pool({
    host: "127.0.0.1",
    port: Number(port),
    user: "postgres",
    password: "tasks",
    database: "tasks",
  });
}

// Runs at startup, so every statement must be safe to repeat.
export async function migrate(db) {
  await db.query(
    "CREATE TABLE IF NOT EXISTS tasks (id SERIAL PRIMARY KEY, title TEXT NOT NULL)",
  );
}

export async function listTasks(db) {
  const { rows } = await db.query("SELECT id, title FROM tasks ORDER BY id");
  return rows;
}

export async function addTask(db, title) {
  const { rows } = await db.query(
    "INSERT INTO tasks (title) VALUES ($1) RETURNING id, title",
    [title],
  );
  return rows[0];
}
