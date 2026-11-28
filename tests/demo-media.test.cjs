const { test } = require("node:test");
const assert = require("node:assert/strict");
const { createServer } = require("node:http");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");

test("the jury can open each scene and read the captions in the continuous take", async () => {
  const docs = path.resolve(__dirname, "..", "docs");
  const mime = { ".html": "text/html", ".webm": "video/webm", ".vtt": "text/vtt" };
  const server = createServer((req, res) => {
    const name = path.basename(new URL(req.url, "http://localhost").pathname);
    const file = path.join(docs, name);
    if (!name || !fs.existsSync(file)) return res.writeHead(404).end();
    res.setHeader("Content-Type", mime[path.extname(name)] || "application/octet-stream");
    const data = fs.readFileSync(file);
    res.setHeader("Accept-Ranges", "bytes");
    const range = /^bytes=(\d+)-(\d*)$/.exec(req.headers.range || "");
    if (range) {
      const start = Number(range[1]);
      const end = range[2] ? Math.min(Number(range[2]), data.length - 1) : data.length - 1;
      res.writeHead(206, { "Content-Range": `bytes ${start}-${end}/${data.length}`, "Content-Length": end - start + 1 });
      return res.end(data.subarray(start, end + 1));
    }
    res.setHeader("Content-Length", data.length);
    res.end(data);
  });
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  let browser;
  try {
    browser = await chromium.launch({ executablePath: process.env.BROWSER_EXECUTABLE });
    const page = await browser.newPage();
    await page.goto("http://127.0.0.1:" + server.address().port + "/demo.html");
    const links = page.getByRole("navigation", { name: "Эпизоды" }).getByRole("button");
    assert.equal(await links.count(), 4);
    await page.waitForFunction(() => document.querySelector("video")?.textTracks[0]?.cues?.length >= 8);
    for (const [i, target] of [0, 15, 43, 51].entries()) {
      await links.nth(i).click();
      await page.waitForFunction(t => Math.abs(document.querySelector("video").currentTime - t) < 1, target);
    }
    const duration = await page.locator("video").evaluate(v => v.duration);
    assert.ok(Math.abs(duration - 58.28) < 0.01, "the final second of the original recording was removed");
    const captionEnd = await page.locator("video").evaluate(v => Array.from(v.textTracks[0].cues).at(-1).endTime);
    assert.ok(captionEnd <= duration);
  } finally {
    if (browser) await browser.close();
    server.close();
  }
});
