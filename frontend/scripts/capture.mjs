/**
 * Demo artefact capture: desktop empty/answered/refused, mobile empty/answered.
 *
 * Usage (with the API on :8000 and this app on :3000):
 *   node scripts/capture.mjs
 *
 * Uses the locally installed Chrome/Edge through playwright-core, so no
 * browser download is needed.
 */
import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";
import { chromium } from "playwright-core";

const BASE_URL = process.env.BASE_URL ?? "http://127.0.0.1:3000";
const CHROME =
  process.env.CHROME_PATH ??
  "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe";
const OUT_DIR = path.resolve("screenshots");

await mkdir(OUT_DIR, { recursive: true });

const browser = await chromium.launch({
  executablePath: CHROME,
  headless: true,
});

const consoleErrors = [];

async function openPage(viewport, isMobile = false) {
  const context = await browser.newContext({
    viewport,
    deviceScaleFactor: 2,
    isMobile,
    hasTouch: isMobile,
    reducedMotion: "reduce",
  });
  const page = await context.newPage();
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  page.on("pageerror", (error) => consoleErrors.push(error.message));
  await page.goto(BASE_URL, { waitUntil: "networkidle" });
  return { context, page };
}

async function ask(page, question) {
  const textbox = page.getByRole("textbox", {
    name: /Your question about HDFC Mutual Fund schemes/,
  });
  await textbox.fill(question);
  await page.keyboard.press("Enter");
}

async function newChat(page) {
  const button = page.getByRole("button", { name: "Start a new chat" });
  if (await button.isEnabled()) {
    await button.click();
  }
}

const desktop = await openPage({ width: 1366, height: 768 });
const page = desktop.page;

await page.screenshot({ path: path.join(OUT_DIR, "01-empty-desktop.png") });

await page
  .getByRole("button", { name: "Expense ratio of HDFC Flexi Cap?" })
  .click();
await page.locator(".status--answered").waitFor({ timeout: 30_000 });
await page.locator(".answer__updated").waitFor({ timeout: 5_000 });
await page.screenshot({ path: path.join(OUT_DIR, "02-answered-desktop.png") });

await newChat(page);
await ask(page, "Should I buy HDFC Mid Cap?");
await page.locator(".status--refused").waitFor({ timeout: 10_000 });
await page.screenshot({ path: path.join(OUT_DIR, "03-refused-desktop.png") });

const desktopMetrics = await page.evaluate(() => {
  const disclaimer = document
    .querySelector(".composer__disclaimer")
    ?.getBoundingClientRect();
  return {
    viewport: { width: innerWidth, height: innerHeight },
    scrollWidth: document.documentElement.scrollWidth,
    disclaimerVisible:
      !!disclaimer && disclaimer.top >= 0 && disclaimer.bottom <= innerHeight,
    disclaimerBottom: disclaimer ? Math.round(disclaimer.bottom) : null,
  };
});

// Privacy state: the raw PAN must disappear from the DOM after the 422.
await newChat(page);
const pan = "ABCDE1234F";
await ask(page, `My PAN is ${pan}`);
await page.locator(".status--blocked").waitFor({ timeout: 10_000 });
const piiState = await page.evaluate((raw) => {
  return {
    rawStillInDom: document.body.innerText.includes(raw),
    redactedBubble: document.body.innerText.includes(
      "Message hidden because it contained personal information.",
    ),
  };
}, pan);
await page.screenshot({ path: path.join(OUT_DIR, "04-privacy-desktop.png") });

// Not-found state for the AC-5 corpus gap.
await newChat(page);
await ask(page, "How to download capital gains statement?");
await page.locator(".status--not_found").waitFor({ timeout: 10_000 });
await page.screenshot({ path: path.join(OUT_DIR, "05-not-found-desktop.png") });

const mobile = await openPage({ width: 390, height: 844 }, true);
const mobilePage = mobile.page;
await mobilePage.screenshot({
  path: path.join(OUT_DIR, "06-empty-mobile.png"),
});

await mobilePage.getByRole("button", { name: "ELSS lock-in?" }).click();
await mobilePage.locator(".status--answered").waitFor({ timeout: 30_000 });
await mobilePage.locator(".answer__updated").waitFor({ timeout: 5_000 });
await mobilePage.screenshot({
  path: path.join(OUT_DIR, "07-answered-mobile.png"),
});

const mobileMetrics = await mobilePage.evaluate(() => ({
  viewport: { width: innerWidth, height: innerHeight },
  scrollWidth: document.documentElement.scrollWidth,
  horizontalOverflow: document.documentElement.scrollWidth > innerWidth + 1,
  composerReachable:
    (document.querySelector(".composer")?.getBoundingClientRect().bottom ?? 1) <=
    innerHeight + 1,
}));

// Keyboard: Shift+Enter inserts a newline, plain Enter submits.
await newChat(mobilePage);
const keyboardPage = await openPage({ width: 900, height: 700 });
const textbox = keyboardPage.page.getByRole("textbox", {
  name: /Your question/,
});
await textbox.focus();
await textbox.type("ELSS");
await keyboardPage.page.keyboard.press("Shift+Enter");
await textbox.type("lock-in?");
const multilineValue = await textbox.inputValue();
await keyboardPage.page.keyboard.press("Enter");
await keyboardPage.page.locator(".status--answered").waitFor({
  timeout: 30_000,
});
const keyboardPass = {
  shiftEnterNewline: multilineValue.includes("\n"),
  submittedOnEnter: true,
};

await browser.close();

const evidence = {
  screenshots: [
    "01-empty-desktop.png",
    "02-answered-desktop.png",
    "03-refused-desktop.png",
    "04-privacy-desktop.png",
    "05-not-found-desktop.png",
    "06-empty-mobile.png",
    "07-answered-mobile.png",
  ],
  desktopMetrics,
  mobileMetrics,
  piiState,
  keyboardPass,
  consoleErrors,
};

const evidenceDir = path.resolve("verification");
await mkdir(evidenceDir, { recursive: true });
await writeFile(
  path.join(evidenceDir, "ui-capture.json"),
  `${JSON.stringify(evidence, null, 2)}\n`,
  "utf8",
);

console.log(JSON.stringify(evidence, null, 2));
