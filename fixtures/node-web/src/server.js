import { createApp } from "./app.js";
import { connect, migrate } from "./tasks.js";

const db = connect();
await migrate(db);
const port = Number(process.env.PORT ?? 3000);
createApp(db).listen(port, "127.0.0.1", () => {
  console.log(`Listening on http://127.0.0.1:${port}`);
});
