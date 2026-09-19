import { createReadStream, existsSync, statSync } from "node:fs";
import { createServer } from "node:http";
import { extname, resolve } from "node:path";

const port = 4173;
const root = resolve("/app/dist");
const contentTypes = {
  ".css": "text/css; charset=utf-8",
  ".html": "text/html; charset=utf-8",
  ".ico": "image/x-icon",
  ".js": "text/javascript; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".svg": "image/svg+xml",
};

function sendFile(response, filePath, headOnly) {
  response.writeHead(200, {
    "Content-Type": contentTypes[extname(filePath)] ?? "application/octet-stream",
    "X-Content-Type-Options": "nosniff",
  });
  if (headOnly) {
    response.end();
    return;
  }
  createReadStream(filePath).pipe(response);
}

createServer((request, response) => {
  if (request.method !== "GET" && request.method !== "HEAD") {
    response.writeHead(405, { Allow: "GET, HEAD" }).end();
    return;
  }
  const pathname = decodeURIComponent(new URL(request.url ?? "/", "http://localhost").pathname);
  const candidate = resolve(root, `.${pathname}`);
  if (!candidate.startsWith(`${root}/`) && candidate !== root) {
    response.writeHead(400).end();
    return;
  }
  if (existsSync(candidate) && statSync(candidate).isFile()) {
    sendFile(response, candidate, request.method === "HEAD");
    return;
  }
  if (extname(pathname)) {
    response.writeHead(404).end();
    return;
  }
  sendFile(response, resolve(root, "index.html"), request.method === "HEAD");
}).listen(port, "0.0.0.0");
