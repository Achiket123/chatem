/**
 * artifact_fetcher.js
 *
 * Fetches a Claude chat page, intercepts file/artifact download URLs
 * from network responses, and downloads them to a local output directory.
 *
 * Usage:
 *   node artifact_fetcher.js --url <chat_url> --cookies ./cookies.json --out ./artifacts/
 */

const puppeteer = require("puppeteer");
const fs = require("fs");
const path = require("path");
const https = require("https");
const http = require("http");
const { URL } = require("url");

const getArg = (args, name, fallback = null) => {
  const idx = args.indexOf(name);
  if (idx === -1 || idx + 1 >= args.length) return fallback;
  return args[idx + 1];
};

const args = process.argv.slice(2);
const chatUrl = getArg(args, "--url", args[0]);
const cookiesPath = getArg(args, "--cookies", "./cookies.json");
const outDir = getArg(args, "--out", "./artifacts");
const timeout = Number(getArg(args, "--timeout", "90000"));
const waitMs = Number(getArg(args, "--wait-ms", "8000"));
const headless = getArg(args, "--headless", "true") !== "false";
const metaOut = getArg(args, "--meta-out", "");

if (!chatUrl) {
  console.error("missing --url");
  process.exit(1);
}

fs.mkdirSync(outDir, { recursive: true });

function sanitizeFilename(name) {
  return (name || "").replace(/[^a-zA-Z0-9._\-]/g, "_").slice(0, 200) || "file";
}

function guessExtension(contentType, url) {
  const map = {
    "application/pdf": ".pdf",
    "text/plain": ".txt",
    "text/markdown": ".md",
    "text/html": ".html",
    "text/css": ".css",
    "text/javascript": ".js",
    "application/javascript": ".js",
    "application/json": ".json",
    "application/zip": ".zip",
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/svg+xml": ".svg",
    "application/octet-stream": ".bin",
  };
  for (const [mime, ext] of Object.entries(map)) {
    if (contentType && contentType.includes(mime)) return ext;
  }
  try {
    const u = new URL(url);
    const parts = u.pathname.split(".");
    if (parts.length > 1) return "." + parts[parts.length - 1].split("?")[0];
  } catch (_) {}
  return ".bin";
}

function withUniquePath(destPath) {
  if (!fs.existsSync(destPath)) return destPath;
  const dir = path.dirname(destPath);
  const ext = path.extname(destPath);
  const base = path.basename(destPath, ext);
  let i = 1;
  let candidate = path.join(dir, `${base}-${i}${ext}`);
  while (fs.existsSync(candidate)) {
    i += 1;
    candidate = path.join(dir, `${base}-${i}${ext}`);
  }
  return candidate;
}

function downloadFile(url, destPath, cookies) {
  return new Promise((resolve, reject) => {
    const cookieHeader = cookies.map((c) => `${c.name}=${c.value}`).join("; ");
    const parsedUrl = new URL(url);
    const lib = parsedUrl.protocol === "https:" ? https : http;

    const req = lib.get(
      url,
      {
        headers: {
          "User-Agent":
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
          Cookie: cookieHeader,
        },
      },
      (res) => {
        if (res.statusCode === 301 || res.statusCode === 302) {
          const loc = res.headers.location || "";
          const redirected = new URL(loc, url).toString();
          return downloadFile(redirected, destPath, cookies).then(resolve).catch(reject);
        }
        if (res.statusCode !== 200) {
          return reject(new Error(`HTTP ${res.statusCode} for ${url}`));
        }
        const stream = fs.createWriteStream(destPath);
        res.pipe(stream);
        stream.on("finish", resolve);
        stream.on("error", reject);
      }
    );
    req.on("error", reject);
  });
}

const ARTIFACT_URL_PATTERNS = [
  /\/api\/organizations\/[^/]+\/files\/[^/]+\/download/,
  /\/api\/[^/]+\/files\/[^"'\s]+/,
  /files\.anthropic\.com/,
  /s3\.amazonaws\.com.*\/(.*\.(?:pdf|zip|png|jpg|jpeg|gif|svg|txt|md|py|js|ts|json|csv|html|css|sh|go|rs|rb|java|cpp|c|h))/i,
  /cloudfront\.net.*\/(.*\.(?:pdf|zip|png|jpg|jpeg|gif|svg|txt|md|py|js|ts|json|csv|html|css))/i,
];

function isArtifactUrl(url) {
  return ARTIFACT_URL_PATTERNS.some((p) => p.test(url));
}

function extractArtifactsFromJson(jsonText) {
  const results = [];
  let blob;
  try {
    blob = JSON.parse(jsonText);
  } catch (_) {
    return results;
  }

  const walk = (obj, depth = 0) => {
    if (!obj || depth > 15) return;

    if (Array.isArray(obj)) {
      obj.forEach((item) => walk(item, depth + 1));
      return;
    }

    if (typeof obj === "object") {
      if (obj.file_name && obj.download_url) {
        results.push({
          filename: obj.file_name,
          url: obj.download_url,
          type: obj.file_type || obj.content_type || "",
        });
      }
      if (obj.type === "tool_result" && Array.isArray(obj.content)) {
        obj.content.forEach((c) => {
          if (c.type === "document" && c.source?.url) {
            results.push({
              filename: c.title || "document",
              url: c.source.url,
              type: "",
            });
          }
        });
      }
      if (obj.files && Array.isArray(obj.files)) {
        obj.files.forEach((f) => {
          if (f.url || f.download_url) {
            results.push({
              filename: f.file_name || f.name || "file",
              url: f.url || f.download_url,
              type: f.file_type || f.content_type || "",
            });
          }
        });
      }
      Object.values(obj).forEach((v) => walk(v, depth + 1));
    }
  };

  walk(blob);
  return results;
}

function extractFilesFromBashCommand(command) {
  const files = [];
  if (!command || typeof command !== "string") return files;

  const patterns = [
    /cat\s+>\s*([^\s]+)\s*<<\s*['"]?([A-Za-z0-9_]+)['"]?\n([\s\S]*?)\n\2/g,
    /cat\s*<<\s*['"]?([A-Za-z0-9_]+)['"]?\s*>\s*([^\s]+)\n([\s\S]*?)\n\1/g,
  ];

  for (const re of patterns) {
    let match;
    while ((match = re.exec(command)) !== null) {
      const first = match[1] || "";
      const second = match[2] || "";
      const third = match[3] || "";

      let filePath = "";
      let content = "";
      if (re === patterns[0]) {
        filePath = first;
        content = third;
      } else {
        filePath = second;
        content = third;
      }

      const cleanPath = String(filePath).replace(/^['"]|['"]$/g, "");
      if (!cleanPath || !content) continue;

      files.push({
        filename: path.basename(cleanPath),
        content,
        source: "conversation_json:bash_heredoc",
        original_path: cleanPath,
      });
    }
  }

  return files;
}

function extractInlineArtifactsFromConversationJson(jsonText) {
  const inlineFiles = [];
  const placeholders = [];

  let blob;
  try {
    blob = JSON.parse(jsonText);
  } catch (_) {
    return { inlineFiles, placeholders };
  }

  const chatMessages = Array.isArray(blob?.chat_messages) ? blob.chat_messages : [];

  for (const msg of chatMessages) {
    const blocks = Array.isArray(msg?.content) ? msg.content : [];
    for (const block of blocks) {
      if (!block || typeof block !== "object") continue;

      if (block.type === "tool_use" && block.name === "create_file") {
        const input = block.input || {};
        const fileText = input.file_text;
        const rawPath = input.path || input.filename || input.file_name || "";
        if (typeof fileText === "string" && fileText.length > 0 && rawPath) {
          inlineFiles.push({
            filename: path.basename(String(rawPath)),
            content: fileText,
            source: "conversation_json:create_file",
            original_path: String(rawPath),
          });
        }
      }

      if (block.type === "tool_use" && block.name === "bash_tool") {
        const command = block?.input?.command || "";
        inlineFiles.push(...extractFilesFromBashCommand(command));
      }

      if (block.type === "tool_result" && Array.isArray(block.content)) {
        for (const c of block.content) {
          if (c?.type === "local_resource" && c?.file_path) {
            placeholders.push({
              filename: path.basename(String(c.file_path)),
              source: "conversation_json:local_resource_ref",
              original_path: String(c.file_path),
              note: "Resource reference found in conversation JSON; raw bytes not included.",
            });
          }
        }
      }
    }
  }

  return { inlineFiles, placeholders };
}

(async () => {
  const loadedCookies = fs.existsSync(cookiesPath)
    ? JSON.parse(fs.readFileSync(cookiesPath, "utf-8"))
    : [];

  const browser = await puppeteer.launch({
    headless,
    args: [
      "--no-sandbox",
      "--disable-setuid-sandbox",
      "--disable-blink-features=AutomationControlled",
    ],
  });

  const collectedUrls = new Map();
  const inlineArtifacts = [];
  const placeholderArtifacts = [];
  let latestConversationJson = "";

  try {
    const page = await browser.newPage();
    await page.setUserAgent(
      "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    );
    await page.setViewport({ width: 1366, height: 900 });
    await page.evaluateOnNewDocument(() => {
      Object.defineProperty(navigator, "webdriver", { get: () => undefined });
    });

    page.on("response", async (resp) => {
      try {
        const url = resp.url();
        const ct = (resp.headers()["content-type"] || "").toLowerCase();
        const cd = resp.headers()["content-disposition"] || "";

        if (cd.includes("attachment") || cd.includes("filename")) {
          const fnMatch = cd.match(/filename[^;=\n]*=["']?([^"';\n]+)/i);
          const filename = fnMatch ? fnMatch[1].trim() : sanitizeFilename(url);
          collectedUrls.set(url, { filename, type: ct });
        }

        if (ct.includes("json")) {
          const text = await resp.text().catch(() => "");
          if (
            text.includes("download_url") ||
            text.includes("file_name") ||
            text.includes('"files"') ||
            text.includes('"chat_messages"')
          ) {
            const extracted = extractArtifactsFromJson(text);
            extracted.forEach(({ filename, url: fileUrl, type }) => {
              if (fileUrl) collectedUrls.set(fileUrl, { filename, type });
            });

            if (text.includes('"chat_messages"')) {
              latestConversationJson = text;
            }
          }
        }

        if (isArtifactUrl(url) && !collectedUrls.has(url)) {
          const ext = guessExtension(ct, url);
          const urlPath = new URL(url).pathname;
          const nameFromPath = urlPath.split("/").pop() || `artifact${ext}`;
          collectedUrls.set(url, { filename: nameFromPath, type: ct });
        }
      } catch (_) {}
    });

    if (loadedCookies.length) await page.setCookie(...loadedCookies);

    await page.goto(chatUrl, { waitUntil: "networkidle2", timeout });
    await page
      .waitForSelector(
        "[data-testid='user-message'], [data-testid='human-turn'], article[data-testid]",
        { timeout: Math.min(timeout, 20000) }
      )
      .catch(() => {});
    await new Promise((r) => setTimeout(r, waitMs));

    const domArtifacts = await page.evaluate(() => {
      const results = [];
      const hidden = [];

      document.querySelectorAll("pre code, .code-block code").forEach((el, i) => {
        const lang = el.className.match(/language-(\w+)/)?.[1] || "txt";
        const content = el.textContent || "";
        if (content.trim().length > 50) {
          results.push({ index: i, lang, content: content.trim() });
        }
      });

      document
        .querySelectorAll("[data-testid='artifact-content'], .artifact-panel")
        .forEach((el, i) => {
          const title =
            el
              .closest("[data-testid]")
              ?.querySelector("h1,h2,h3,h4,span.font-medium")
              ?.textContent?.trim() || `artifact_${i}`;
          const content = el.textContent || "";
          if (content.trim()) {
            results.push({
              index: `art_${i}`,
              lang: "txt",
              content: content.trim(),
              title,
            });
          }
        });

      document.querySelectorAll("[data-testid='file-thumbnail'] h3").forEach((el, i) => {
        const title = (el.textContent || "").trim();
        if (title.toLowerCase().includes("files hidden in shared chats")) {
          hidden.push({
            index: i,
            title,
          });
        }
      });

      return { results, hidden };
    });

    if (latestConversationJson) {
      const extracted = extractInlineArtifactsFromConversationJson(latestConversationJson);
      inlineArtifacts.push(...extracted.inlineFiles);
      placeholderArtifacts.push(...extracted.placeholders);
    }

    if (inlineArtifacts.length === 0) {
      inlineArtifacts.push(...domArtifacts.results);
    }

    for (const item of domArtifacts.hidden) {
      placeholderArtifacts.push({
        filename: `user_hidden_attachment_${item.index + 1}.txt`,
        source: "dom:hidden_shared_attachment",
        note: `${item.title}. Shared snapshots do not expose raw file bytes for this upload.`,
      });
    }
  } finally {
    await browser.close();
  }

  const manifest = [];
  let downloadCount = 0;

  for (const [url, { filename, type }] of collectedUrls.entries()) {
    const ext = guessExtension(type, url);
    const nameWithExt = filename.includes(".") ? filename : filename + ext;
    const safeName = sanitizeFilename(nameWithExt);
    const uniquePath = withUniquePath(path.join(outDir, safeName));
    const uniqueName = path.basename(uniquePath);

    try {
      await downloadFile(url, uniquePath, loadedCookies);
      console.log(`downloaded: ${uniqueName}`);
      manifest.push({ filename: uniqueName, source_url: url, type, path: uniquePath });
      downloadCount++;
    } catch (e) {
      console.error(`failed: ${uniqueName} — ${e.message}`);
    }
  }

  for (const art of inlineArtifacts) {
    const extMap = {
      javascript: ".js",
      typescript: ".ts",
      python: ".py",
      bash: ".sh",
      shell: ".sh",
      html: ".html",
      css: ".css",
      json: ".json",
      markdown: ".md",
      md: ".md",
      sql: ".sql",
      go: ".go",
      rust: ".rs",
      ruby: ".rb",
      java: ".java",
      cpp: ".cpp",
      c: ".c",
      txt: ".txt",
    };
    const ext = extMap[art.lang] || path.extname(art.filename || "") || ".txt";
    const defaultName = art.filename || art.title || `code_block_${art.index}`;
    const hasExt = String(defaultName).includes(".");
    const name = sanitizeFilename(hasExt ? defaultName : `${defaultName}${ext}`);
    const uniquePath = withUniquePath(path.join(outDir, name));
    const uniqueName = path.basename(uniquePath);
    fs.writeFileSync(uniquePath, art.content, "utf-8");
    console.log(`saved inline: ${uniqueName}`);
    manifest.push({
      filename: uniqueName,
      source: art.source || "dom",
      type: art.lang || "txt",
      original_path: art.original_path || null,
      path: uniquePath,
    });
    downloadCount++;
  }

  const inlineBasenames = new Set(
    inlineArtifacts.map((a) => path.basename(String(a.filename || ""))).filter(Boolean)
  );
  const dedupedPlaceholders = [];
  const seenPlaceholderKeys = new Set();
  for (const ph of placeholderArtifacts) {
    const base = path.basename(String(ph.filename || ph.original_path || ""));
    if (base && inlineBasenames.has(base)) continue;
    const key = String(ph.original_path || ph.filename || ph.note || "");
    if (!key || seenPlaceholderKeys.has(key)) continue;
    seenPlaceholderKeys.add(key);
    dedupedPlaceholders.push(ph);
  }

  for (const ph of dedupedPlaceholders) {
    const name = sanitizeFilename(ph.filename || "hidden_attachment.txt");
    const uniquePath = withUniquePath(path.join(outDir, name));
    const uniqueName = path.basename(uniquePath);
    const note = [
      "This attachment/artifact was referenced but raw file bytes were not available in the shared snapshot.",
      ph.note || "",
      ph.original_path ? `Original path/reference: ${ph.original_path}` : "",
    ]
      .filter(Boolean)
      .join("\n");
    fs.writeFileSync(uniquePath, `${note}\n`, "utf-8");
    manifest.push({
      filename: uniqueName,
      source: ph.source || "placeholder",
      type: "text/plain",
      original_path: ph.original_path || null,
      path: uniquePath,
    });
    console.log(`saved placeholder: ${uniqueName}`);
    downloadCount++;
  }

  if (metaOut) {
    fs.writeFileSync(metaOut, JSON.stringify(manifest, null, 2), "utf-8");
    console.log(`manifest: ${metaOut}`);
  }

  console.log(`\ntotal artifacts saved: ${downloadCount}`);
  if (downloadCount === 0) {
    console.log("(no downloadable files found — Claude may not have generated any files in this chat)");
  }
})();
