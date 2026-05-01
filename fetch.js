const puppeteer = require("puppeteer");
const fs = require("fs");
const path = require("path");

(async () => {
  const args = process.argv.slice(2);

  const getArg = (name, fallback = null) => {
    const idx = args.indexOf(name);
    if (idx === -1 || idx + 1 >= args.length) return fallback;
    return args[idx + 1];
  };

  const url = getArg("--url", args[0]);
  if (!url) {
    console.error("missing URL. pass it as first arg or with --url");
    process.exit(1);
  }

  const cookiesPath = getArg("--cookies", "./cookies.json");
  const outPath = getArg("--out", "./temp.html");
  const jsonOutPath = getArg("--json-out", "");
  const timeout = Number(getArg("--timeout", "90000"));
  const waitMs = Number(getArg("--wait-ms", "8000"));
  const headlessArg = getArg("--headless", "true");
  const headless = headlessArg !== "false";

  const cookieFile = path.resolve(cookiesPath);
  const cookies = fs.existsSync(cookieFile)
    ? JSON.parse(fs.readFileSync(cookieFile, "utf-8"))
    : [];

  const browser = await puppeteer.launch({
    headless,
    args: [
      "--no-sandbox",
      "--disable-setuid-sandbox",
      "--disable-blink-features=AutomationControlled",
    ],
  });

  try {
    const page = await browser.newPage();
    const jsonCandidates = [];
    const desktopUA =
      "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36";
    await page.setUserAgent(desktopUA);
    await page.setViewport({ width: 1366, height: 900 });
    await page.evaluateOnNewDocument(() => {
      Object.defineProperty(navigator, "webdriver", { get: () => undefined });
    });

    page.on("response", async (resp) => {
      try {
        const contentType = (resp.headers()["content-type"] || "").toLowerCase();
        if (!contentType.includes("json")) return;
        const text = await resp.text();
        if (
          text.includes("chat_messages") ||
          text.includes("linear_conversation") ||
          text.includes("\"sender\"") ||
          text.includes("\"assistant\"")
        ) {
          jsonCandidates.push(text);
        }
      } catch (_) {}
    });

    if (cookies.length) {
      await page.setCookie(...cookies);
    }

    await page.goto(url, {
      waitUntil: "networkidle2",
      timeout,
    });
    await page
      .waitForSelector(
        "[data-testid='user-message'], [data-testid='human-turn'], article[data-testid], .human-turn, .ai-turn",
        { timeout: Math.min(timeout, 20000) }
      )
      .catch(() => {});
    await new Promise((r) => setTimeout(r, waitMs));

    fs.writeFileSync(path.resolve(outPath), await page.content());
    if (jsonOutPath && jsonCandidates.length) {
      fs.writeFileSync(path.resolve(jsonOutPath), jsonCandidates[0]);
    }
    console.log(`saved ${outPath}`);
  } finally {
    await browser.close();
  }
})();
