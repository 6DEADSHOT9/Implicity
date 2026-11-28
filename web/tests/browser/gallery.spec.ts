import { fileURLToPath } from "node:url";
import { expect, test, type Locator, type Page } from "@playwright/test";
import tokens from "../../../contracts/looks/tokens.json" with { type: "json" };
import defaultLook from "../../../contracts/looks/default.json" with { type: "json" };
import focusedLook from "../../../contracts/looks/focused.json" with { type: "json" };
import notebookLook from "../../../contracts/looks/notebook.json" with { type: "json" };
import { tokenNames } from "../../src/registry/token-values.mjs";
import { measureContrast } from "./contrast";
import { builtPreviewUrl, selectGallerySettings } from "./gallery-test-helpers";
import { openPickerPreview } from "./widget-picker-test-helpers";

const lookById = { default: defaultLook, focused: focusedLook, notebook: notebookLook };
const primitiveGalleryUrl = builtPreviewUrl("/tests/browser/focused-gallery.html");
const reviewPanelUrl = builtPreviewUrl("/tests/browser/focused-gallery.html?ids=ReviewPanel&" + new URLSearchParams({ preview: "ReviewPanel · plain" }));

function contentGalleryUrl(previews: readonly string[] = [], device?: "desktop" | "tablet") {
  const search = new URLSearchParams(previews.map((title) => ["preview", title]));
  if (device) search.set("device", device);
  return builtPreviewUrl(`/tests/browser/content-gallery.html${search.size ? `?${search}` : ""}`);
}

async function sampleHeightAcrossFrames(frame: Locator, changeHeightOnFirstFrame = false) {
  return frame.evaluate((element, changeHeight) => {
    const iframe = element as HTMLIFrameElement;
    const root = iframe.contentDocument?.getElementById("root");
    if (!root) return { stable: false, height: 0, contentHeight: 0, firstHeight: 0, firstContentHeight: 0 };
    const read = () => ({ height: Number(iframe.height), contentHeight: root.getBoundingClientRect().height });
    return new Promise<{ stable: boolean; height: number; contentHeight: number; firstHeight: number; firstContentHeight: number }>((resolve) => requestAnimationFrame(() => {
      if (changeHeight) requestAnimationFrame(() => { iframe.height = String(Number(iframe.height) - 30); });
      if (changeHeight) iframe.height = String(Number(iframe.height) + 30);
      const first = read();
      requestAnimationFrame(() => {
        const second = read();
        resolve({
          // The initial 1 px iframe is within rounding tolerance of an empty preview.
          stable: first.height > 1 && first.height === second.height &&
            Math.abs(first.height - first.contentHeight) <= 1 && Math.abs(second.height - second.contentHeight) <= 1,
          height: second.height,
          contentHeight: second.contentHeight,
          firstHeight: first.height,
          firstContentHeight: first.contentHeight,
        });
      });
    }));
  }, changeHeightOnFirstFrame);
}

async function waitForStableHeight(frame: Locator) {
  let sample: Awaited<ReturnType<typeof sampleHeightAcrossFrames>> | undefined;
  await expect.poll(async () => {
    sample = await sampleHeightAcrossFrames(frame);
    return sample.stable;
  }).toBe(true);
  return sample!;
}

test("screen size changes actual Skeleton preview width and all allowed tokens are set", async ({ page }) => {
  await page.goto("/tests/browser/gallery.html");
  const preview = page.frameLocator("iframe[title='ReviewPanel · plain']").locator(".review-panel");
  const frame = page.locator("iframe[title='ReviewPanel · plain']");
  const desktopFrame = await frame.elementHandle();
  const desktop = await preview.boundingBox();
  expect(desktop).not.toBeNull();
  expect(desktop!.width).toBeGreaterThan(1000);
  await page.getByLabel("Screen size").selectOption("tablet");
  const tablet = await preview.boundingBox();
  expect(tablet).not.toBeNull();
  expect(desktop!.width).toBeGreaterThan(tablet!.width);
  expect(await frame.evaluate((element, previous) => element !== previous, desktopFrame)).toBe(true);

  const customProperties = [...tokenNames].filter((name) => name.startsWith("--"));
  const missing = await page.frameLocator("iframe[title='ReviewPanel · plain']").locator("html").evaluate((element, names) => {
    const style = getComputedStyle(element);
    return names.filter((name) => !style.getPropertyValue(name).trim());
  }, customProperties);
  expect(missing).toEqual([]);
});

test("base primitives stay in the gallery across token selections", async ({ page }) => {
  await page.goto("/tests/browser/gallery.html");
  const gallery = page.locator("[data-gallery-root]");
  await expect(page.getByRole("region", { name: "Base primitives" })).toBeVisible();
  await expect(gallery.getByText("Inputs and settings")).toBeVisible();
  const marker = page.getByRole("note", { name: "Remembered from your earlier conversation about travel" });
  for (const [label, value, attribute] of [
    ["Look", "default", "data-look"], ["Look", "focused", "data-look"], ["Look", "notebook", "data-look"],
    ["Mode", "light", "data-mode"], ["Mode", "dark", "data-mode"],
    ["Density", "compact", "data-density"], ["Density", "comfortable", "data-density"], ["Density", "spacious", "data-density"],
    ["Text size", "1", "data-text-size"], ["Text size", "2", "data-text-size"], ["Text size", "3", "data-text-size"], ["Text size", "4", "data-text-size"], ["Text size", "5", "data-text-size"],
    ["Screen size", "desktop", "data-device-class"], ["Screen size", "tablet", "data-device-class"],
  ]) {
    await page.getByLabel(label).selectOption(value);
    await expect(gallery).toHaveAttribute(attribute, value);
    await expect(marker).toBeVisible();
    await marker.scrollIntoViewIfNeeded();
    const bounds = await marker.boundingBox();
    expect(bounds).not.toBeNull();
    expect(bounds!.width).toBeGreaterThan(0);
    expect(bounds!.height).toBeGreaterThan(0);
    expect(bounds!.x).toBeGreaterThanOrEqual(0);
    expect(bounds!.x + bounds!.width).toBeLessThanOrEqual(await page.evaluate(() => innerWidth));
    expect(bounds!.y).toBeGreaterThanOrEqual(0);
    expect(bounds!.y + bounds!.height).toBeLessThanOrEqual(await page.evaluate(() => innerHeight));
  }
});

test("Button variants and Tabs triggers meet 4.5:1 contrast in every look and mode", async ({ page }) => {
  await page.goto(primitiveGalleryUrl, { waitUntil: "domcontentloaded" });
  for (const look of ["default", "focused", "notebook"]) {
    await page.getByLabel("Look").selectOption(look);
    for (const mode of ["light", "dark"]) {
      await page.getByLabel("Mode").selectOption(mode);
      const buttons = page.locator(".primitive-gallery-grid > :first-child [data-slot='button']");
      await expect(buttons).toHaveCount(8);
      expect(await buttons.evaluateAll((elements) => [...new Set(elements.map((element) => element.getAttribute("data-variant")))].sort())).toEqual(["default", "destructive", "ghost", "link", "outline", "secondary"]);
      const triggers = page.locator("[data-slot='tabs-trigger']");
      await expect(triggers).toHaveCount(2);
      const controls = page.locator(".primitive-gallery [data-slot='button'], .primitive-gallery [data-slot='tabs-trigger']");
      for (const result of await controls.evaluateAll(measureContrast<Element[]>)) {
        expect(result.ratio, `${look} ${mode}: ${result.markup} (${result.foreground} on ${result.background})`).toBeGreaterThanOrEqual(4.5);
      }
      if (look === "default" && mode === "light") {
        const ghost = page.locator("[data-slot='button'][data-variant='ghost']").first();
        await ghost.evaluate((element) => { (element as HTMLElement).style.color = "oklab(0.276448 0 0 / 0.1)"; });
        expect((await ghost.evaluate(measureContrast<Element>)).ratio).toBeLessThan(4.5);
        await ghost.evaluate((element) => { (element as HTMLElement).style.color = ""; element.parentElement!.style.opacity = "0.1"; });
        expect((await ghost.evaluate(measureContrast<Element>)).ratio).toBeLessThan(4.5);
        await ghost.evaluate((element) => { element.parentElement!.style.opacity = ""; });
        const outline = page.locator("[data-slot='button'][data-variant='outline']").first();
        await outline.evaluate((element) => { Object.assign((element as HTMLElement).style, { color: "black", backgroundColor: "rgb(100 100 100)", opacity: "0.7" }); });
        expect((await outline.evaluate(measureContrast<Element>)).ratio).toBeLessThan(4.5);
        await outline.evaluate((element) => { (element as HTMLElement).removeAttribute("style"); });
      }
      for (const [opener, overlay, buttons] of [
        ["Open dialog", "[data-slot='dialog-content']", ["Outline dialog", "Ghost dialog"]],
        ["Open sheet", "[data-slot='sheet-content']", ["Outline sheet", "Ghost sheet"]],
      ] as const) {
        await page.getByRole("button", { name: opener }).click();
        if (opener === "Open dialog") await expect(page.locator("[data-slot='dialog-content']")).toHaveCSS("opacity", "1");
        const panel = page.locator(overlay);
        const [close, outline, ghost] = ["Close", ...buttons].map((name) => panel.getByRole("button", { name, exact: true }));
        await Promise.all([close, outline, ghost].map((control) => expect(control).toHaveCount(1)));
        const controls = close.or(outline).or(ghost);
        for (const result of await controls.evaluateAll(measureContrast<Element[]>)) {
          expect(result.ratio, `${look} ${mode} overlay: ${result.markup} (${result.foreground} on ${result.background})`).toBeGreaterThanOrEqual(4.5);
        }
        await page.keyboard.press("Escape");
      }
    }
  }
});

test("Preflight leaves visible token borders on shared form controls", async ({ page }) => {
  await page.goto("/tests/browser/gallery.html");
  const controls = page.locator("[data-slot='input'], [data-slot='textarea'], [data-slot='checkbox'], [data-slot='select-trigger'], [data-slot='input-group'], [role='slider'], [data-slot='attachment']");
  await expect(controls).toHaveCount(8);
  for (const control of await controls.all()) {
    const style = await control.evaluate((element) => ({ width: getComputedStyle(element).borderTopWidth, style: getComputedStyle(element).borderTopStyle }));
    expect(Number.parseFloat(style.width), await control.evaluate((element) => element.outerHTML)).toBeGreaterThan(0);
    expect(style.style).toBe("solid");
    const borderColor: "borderColor" = "borderColor";
    const contrast = await control.evaluate(measureContrast<Element>, borderColor);
    expect(contrast.ratio, `${await control.evaluate((element) => element.outerHTML)} (${contrast.foreground} on ${contrast.background})`).toBeGreaterThanOrEqual(3);
  }
});

test("gallery progress bar paints its token track and primary value", async ({ page }) => {
  await page.goto("/tests/browser/gallery.html");
  for (const look of ["default", "focused", "notebook"]) {
    await page.getByLabel("Look").selectOption(look);
    for (const mode of ["light", "dark"]) {
      await page.getByLabel("Mode").selectOption(mode);
      const progress = page.getByRole("progressbar", { name: "Task progress", exact: true });
      const colors = await progress.evaluate((element) => {
        const canvas = document.createElement("canvas");
        const context = canvas.getContext("2d")!;
        const rgba = (color: string) => { context.clearRect(0, 0, 1, 1); context.fillStyle = color; context.fillRect(0, 0, 1, 1); return [...context.getImageData(0, 0, 1, 1).data]; };
        const root = getComputedStyle(document.documentElement);
        return { appearance: getComputedStyle(element).appearance, direction: getComputedStyle(element).direction, muted: rgba(root.getPropertyValue("--muted")), primary: rgba(root.getPropertyValue("--primary")) };
      });
      const pixels = await page.evaluate(async (base64) => {
        const image = await createImageBitmap(await fetch(`data:image/png;base64,${base64}`).then((response) => response.blob()));
        const canvas = document.createElement("canvas");
        canvas.width = image.width;
        canvas.height = image.height;
        const context = canvas.getContext("2d")!;
        context.drawImage(image, 0, 0);
        const read = (x: number) => [...context.getImageData(x, Math.floor(image.height / 2), 1, 1).data];
        return { value: read(Math.floor(image.width * 0.2)), track: read(Math.floor(image.width * 0.9)) };
      }, (await progress.screenshot()).toString("base64"));
      expect(colors.appearance).toBe("none");
      expect(pixels.track, JSON.stringify(pixels)).toEqual(colors.muted);
      expect(pixels.value, JSON.stringify(pixels)).toEqual(colors.primary);
    }
  }
  const indeterminate = page.getByLabel("Indeterminate task progress");
  await expect(indeterminate).not.toHaveAttribute("value");
  expect(await indeterminate.evaluate((element) => (element as HTMLProgressElement).position)).toBe(-1);
  const motion = await indeterminate.evaluate((element) => {
    const token = getComputedStyle(document.documentElement).getPropertyValue("--motion-progress-indeterminate").trim();
    const [name, duration, easing, iterations] = token.split(/\s+/);
    const style = getComputedStyle(element);
    return {
      expected: { name, duration, easing, iterations },
      actual: { name: style.animationName, duration: style.animationDuration, easing: style.animationTimingFunction, iterations: style.animationIterationCount },
      durationMs: duration.endsWith("ms") ? Number.parseFloat(duration) : Number.parseFloat(duration) * 1000,
    };
  });
  expect(motion.actual).toEqual(motion.expected);
  await indeterminate.evaluate((element) => (element as HTMLElement).style.setProperty("--motion-progress-indeterminate", "progress-indeterminate 3s linear infinite"));
  await expect(indeterminate).toHaveCSS("animation-duration", "3s");
  await indeterminate.evaluate((element) => (element as HTMLElement).style.removeProperty("--motion-progress-indeterminate"));
  const tokenColors = await indeterminate.evaluate((element) => {
    const root = getComputedStyle(element.ownerDocument.documentElement);
    return { primary: root.getPropertyValue("--primary"), muted: root.getPropertyValue("--muted") };
  });
  const paintedPixels = async () => {
    const image = await indeterminate.screenshot();
    return page.evaluate(async ({ base64, primary, muted }) => {
    const image = await createImageBitmap(await fetch(`data:image/png;base64,${base64}`).then((response) => response.blob()));
    const canvas = document.createElement("canvas");
    canvas.width = image.width;
    canvas.height = image.height;
    const context = canvas.getContext("2d")!;
    context.drawImage(image, 0, 0);
    const data = context.getImageData(0, 0, image.width, image.height).data;
    const probe = document.createElement("canvas").getContext("2d")!;
    const matches = (color: string, x: number) => {
      probe.clearRect(0, 0, 1, 1);
      probe.fillStyle = color;
      probe.fillRect(0, 0, 1, 1);
      const expected = probe.getImageData(0, 0, 1, 1).data;
      const offset = (Math.floor(image.height / 2) * image.width + x) * 4;
      return data[offset] === expected[0] && data[offset + 1] === expected[1] && data[offset + 2] === expected[2];
    };
    const primaryPixels = Array.from({ length: image.width }, (_, x) => x).filter((x) => matches(primary, x));
    return { width: image.width, primaryPixels, hasMuted: Array.from({ length: image.width }, (_, x) => x).some((x) => matches(muted, x)) };
    }, { base64: image.toString("base64"), ...tokenColors });
  };
  const setAnimationTime = (time: number) => indeterminate.evaluate((element, currentTime) => {
    const animation = element.getAnimations()[0];
    animation.pause();
    animation.currentTime = currentTime;
  }, time);
  await setAnimationTime(0);
  const start = await paintedPixels();
  expect(start.hasMuted).toBe(true);
  expect(start.primaryPixels).toHaveLength(0);
  await setAnimationTime(motion.durationMs * 0.25);
  const left = await paintedPixels();
  expect(left.primaryPixels).not.toHaveLength(0);
  expect(left.primaryPixels.at(-1)).toBeLessThan(left.width * 0.5);
  await setAnimationTime(motion.durationMs * 0.5);
  const center = await paintedPixels();
  expect(center.primaryPixels[0]).toBeLessThan(center.width * 0.5);
  expect(center.primaryPixels.at(-1)).toBeGreaterThan(center.width * 0.5);
  expect(center.hasMuted).toBe(true);
  await setAnimationTime(motion.durationMs * 0.75);
  const right = await paintedPixels();
  expect(right.primaryPixels[0]).toBeGreaterThan(right.width * 0.5);
  await setAnimationTime(motion.durationMs * 0.99);
  const leaving = await paintedPixels();
  expect(leaving.primaryPixels[0]).toBeGreaterThan(leaving.width * 0.95);
  expect(leaving.primaryPixels.length).toBeLessThan(leaving.width * 0.05);
  await page.emulateMedia({ reducedMotion: "reduce" });
  await expect(indeterminate).toHaveCSS("animation-name", "none");
  await expect(indeterminate).toHaveCSS("background-position", "50% 0px");
  const still = await paintedPixels();
  expect(still.primaryPixels[0]).toBeGreaterThan(still.width * 0.15);
  expect(still.primaryPixels.at(-1)).toBeLessThan(still.width * 0.85);
  expect(still.hasMuted).toBe(true);
});

test("Preflight preserves gallery heading hierarchy and token-bordered controls", async ({ page }) => {
  await page.goto("/tests/browser/gallery.html");
  for (const heading of [page.getByRole("heading", { name: "Skeleton gallery" }), page.getByRole("heading", { name: "Base primitives" }), page.locator(".gallery-card > header h2").first()]) {
    await expect(heading).toHaveCSS("font-weight", "700");
  }
  for (const select of await page.locator(".gallery-control select").all()) {
    const style = await select.evaluate((element) => {
      const canvas = document.createElement("canvas");
      const context = canvas.getContext("2d")!;
      const rgba = (color: string) => { context.clearRect(0, 0, 1, 1); context.fillStyle = color; context.fillRect(0, 0, 1, 1); return [...context.getImageData(0, 0, 1, 1).data]; };
      return { width: getComputedStyle(element).borderTopWidth, color: rgba(getComputedStyle(element).borderTopColor), input: rgba(getComputedStyle(document.documentElement).getPropertyValue("--input")) };
    });
    expect(style.width).not.toBe("0px");
    expect(style.color).toEqual(style.input);
  }
});

test("focus rings are painted with 3:1 contrast on shared controls in every look and mode", async ({ page }) => {
  await page.goto(primitiveGalleryUrl, { waitUntil: "domcontentloaded" });
  const marker = page.getByRole("note", { name: "Remembered from your earlier conversation about travel" });
  await expect(marker).toBeVisible();
  await expect(marker).toContainText("This answer used saved context.");
  await expect(page.getByRole("button", { name: "Undo marker" })).toBeVisible();
  const parse = (color: string) => {
    const rgb = color.match(/rgba?\(([^)]+)\)/)?.[1];
    if (rgb) return rgb.split(",").slice(0, 3).map((value) => Number.parseFloat(value));
    return color.match(/[\da-f]{2}/gi)!.map((value) => Number.parseInt(value, 16));
  };
  const ratio = (foreground: number[], background: number[], details: string) => {
    const luminance = (rgb: number[]) => rgb.map((value) => {
      const channel = value / 255;
      return channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
    }).reduce((sum, value, index) => sum + value * [0.2126, 0.7152, 0.0722][index], 0);
    const values = [luminance(foreground), luminance(background)];
    const result = (Math.max(...values) + 0.05) / (Math.min(...values) + 0.05);
    expect(result, details).toBeGreaterThanOrEqual(3);
    return result;
  };
  for (const look of ["default", "focused", "notebook"]) {
    await page.getByLabel("Look").selectOption(look);
    for (const mode of ["light", "dark"]) {
      await page.getByLabel("Mode").selectOption(mode);
      const controls = [
        page.getByRole("button", { name: "Continue" }),
        page.getByRole("textbox", { name: "Email" }),
        page.getByRole("textbox", { name: "Notes" }),
        page.getByRole("textbox", { name: "Message" }),
        page.getByRole("checkbox", { name: "Remember this device" }),
        page.getByRole("switch", { name: "Enable notifications" }),
        page.getByRole("combobox", { name: "Theme" }),
        page.getByRole("tab", { name: "Overview" }),
        page.getByRole("slider", { name: "Volume" }),
        page.getByRole("tabpanel", { name: "Overview" }),
        page.getByRole("button", { name: "Undo marker" }),
      ];
      for (const control of controls) {
        await control.press("Tab");
        await page.keyboard.press("Shift+Tab");
        const style = await control.evaluate((element) => {
          const computed = getComputedStyle(element);
          const shadows = [...computed.boxShadow.matchAll(/(rgba?\([^)]+\))\s+-?[\d.]+px\s+-?[\d.]+px\s+-?[\d.]+px\s+(-?[\d.]+)px/g)];
          let surface = element.parentElement;
          while (surface) {
            const color = getComputedStyle(surface).backgroundColor;
            if (!color.startsWith("rgba(") || Number.parseFloat(color.slice(color.lastIndexOf(",") + 1)) > 0) break;
            surface = surface.parentElement;
          }
          return { name: element.getAttribute("aria-label") ?? element.textContent?.trim(), focused: element === document.activeElement, focusVisible: element.matches(":focus-visible"), outlineStyle: computed.outlineStyle, outlineWidth: computed.outlineWidth, outlineColor: computed.outlineColor, shadows: shadows.map(([, color, spread]) => ({ color, spread: Number.parseFloat(spread) })), background: surface ? getComputedStyle(surface).backgroundColor : getComputedStyle(document.documentElement).backgroundColor };
        });
        expect(style.focused, style.name).toBe(true);
        expect(style.focusVisible).toBe(true);
        const shadow = style.shadows.at(-1);
        const outlineVisible = style.outlineStyle !== "none" && !style.outlineColor.endsWith(", 0)");
        if (outlineVisible) {
          expect(Number.parseFloat(style.outlineWidth)).toBeGreaterThan(0);
          ratio(parse(style.outlineColor), parse(style.background), JSON.stringify(style));
        }
        if (style.shadows.length >= 2) {
          expect(shadow!.spread - style.shadows[0].spread, JSON.stringify(style)).toBeGreaterThan(0);
          ratio(parse(shadow!.color), parse(style.background), JSON.stringify(style));
        } else {
          expect(outlineVisible, JSON.stringify(style)).toBe(true);
          expect(Number.parseFloat(style.outlineWidth)).toBeGreaterThan(0);
          ratio(parse(style.outlineColor), parse(style.background), JSON.stringify(style));
        }
      }
    }
  }
});

test("Marker truncates long labels without horizontal scrolling at 320 px", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 900 });
  await page.goto("/tests/browser/gallery.html");
  const marker = page.getByRole("note", { name: "Remembered from your earlier conversation about travel" });
  await marker.evaluate((element) => {
    document.querySelector(".gallery-header")?.remove();
    const card = element.closest(".primitive-gallery-grid > *");
    const grid = card?.parentElement;
    if (grid && card) for (const child of [...grid.children]) if (child !== card) child.remove();
    document.querySelector('[aria-label="Registered Skeletons"]')?.remove();
  });
  const bounds = await marker.boundingBox();
  expect(bounds).not.toBeNull();
  expect(bounds!.width).toBeGreaterThan(0);
  expect(bounds!.x + bounds!.width).toBeLessThanOrEqual(320);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(320);
  const label = marker.locator('[data-slot="badge"]');
  expect(await label.evaluate((element) => element.scrollWidth > element.clientWidth)).toBe(true);
  await expect(label).toHaveCSS("text-overflow", "ellipsis");
});

test("desktop Sidebar responds to the token breakpoint", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/tests/browser/gallery.html");
  const sidebar = page.locator('[data-slot="sidebar-container"]');
  await expect(sidebar).toHaveCSS("display", "flex");
  const bounds = await sidebar.boundingBox();
  expect(bounds).not.toBeNull();
  expect(bounds!.width).toBeGreaterThan(0);
  expect(bounds!.x).toBeGreaterThanOrEqual(0);
  expect(bounds!.x + bounds!.width).toBeLessThanOrEqual(1280);
  const screenSize = page.getByLabel("Screen size");
  await screenSize.click();
  await screenSize.selectOption("tablet");
});

test("gallery resets the body margin and Pagination list markers", async ({ page }) => {
  await page.goto("/tests/browser/gallery.html");
  await expect(page.locator("body")).toHaveCSS("margin", "0px");
  await expect(page.locator('[aria-label="pagination"] ul')).toHaveCSS("list-style-type", "none");
  for (const selector of [".primitive-gallery-sidebar", ".primitive-gallery-prompt", '[data-slot="resizable-panel-group"]']) {
    const sample = page.locator(selector);
    const bounds = await sample.boundingBox();
    expect(bounds).not.toBeNull();
    expect(bounds!.height).toBeLessThan(200);
  }
});

test("screen and container breakpoint variants match token thresholds", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/tests/browser/gallery.html");
  const screen = page.locator("[data-screen-breakpoint]");
  const container = page.locator("[data-container-breakpoint]");
  await expect(screen).toHaveCSS("display", "grid");
  await expect(container).toHaveCSS("display", "flex");
  await page.setViewportSize({ width: 900, height: 900 });
  await expect(screen).toHaveCSS("display", "block");
  await page.setViewportSize({ width: 700, height: 900 });
  await expect(screen).toHaveCSS("display", "flex");
  await page.setViewportSize({ width: 400, height: 900 });
  await expect(screen).toHaveCSS("display", "none");
  await expect(container).toHaveCSS("display", "none");
});

test("Resizable handles change panel sizes with keyboard input", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  // Use the built gallery without Skeleton previews so a dev-server reload cannot reset focus.
  await page.goto(builtPreviewUrl("/tests/browser/shell-gallery.html?only="));
  const separator = page.getByRole("region", { name: "Base primitives" }).getByRole("separator");
  // The library publishes the initial ARIA value after registering the layout and key listener.
  await expect(separator).toHaveAttribute("aria-valuenow", "50");
  await separator.focus();
  await expect(separator).toBeFocused();
  await separator.press("ArrowRight");
  await expect(separator).toHaveAttribute("aria-valuenow", "55");
});

test("token animation utilities honor reduced motion", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto("/tests/browser/gallery.html");
  const duration = await page.evaluate(() => {
    const spinner = document.createElement("span");
    spinner.className = "animate-spin";
    document.body.append(spinner);
    return getComputedStyle(spinner).animationDuration.split(",").map((value) => {
      const time = Number.parseFloat(value);
      return value.trim().endsWith("ms") ? time : time * 1000;
    });
  });
  expect(Math.max(...duration)).toBeLessThanOrEqual(0.01);
});

test("all portaled overlays inherit the dark notebook look and stay onscreen", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/tests/browser/gallery.html");
  await page.getByLabel("Look").selectOption("notebook");
  await page.getByLabel("Mode").selectOption("dark");
  await expect(page.locator("html")).toHaveAttribute("data-mode", "dark");
  await expect(page.locator("html")).toHaveAttribute("data-texture", "paper-grain");

  const overlays = [
    { trigger: () => page.getByRole("button", { name: "Open dialog" }).click(), content: '[data-slot="dialog-content"]' },
    { trigger: () => page.getByRole("button", { name: "Open sheet" }).click(), content: '[data-slot="sheet-content"]' },
    { trigger: () => page.getByRole("button", { name: "Popover" }).click(), content: '[data-slot="popover-content"]' },
    { trigger: () => page.getByRole("button", { name: "More" }).click(), content: '[data-slot="dropdown-menu-content"]' },
    { trigger: () => page.getByRole("combobox", { name: "Theme" }).click(), content: '[data-slot="select-content"]' },
    { trigger: () => page.getByRole("button", { name: "Help" }).hover(), content: '[data-slot="tooltip-content"]' },
  ];
  for (const { trigger, content } of overlays) {
    await trigger();
    const overlay = page.locator(content);
    await expect(overlay).toBeVisible();
    const style = await overlay.evaluate((element) => {
      const { backgroundColor, fontFamily } = getComputedStyle(element);
      const { x, y, right, bottom, width, height } = element.getBoundingClientRect();
      return { backgroundColor, fontFamily, x, y, right, bottom, width, height };
    });
    expect(style.backgroundColor).not.toBe("rgba(0, 0, 0, 0)");
    expect(style.fontFamily).toContain("Source Serif 4");
    expect(style.width).toBeGreaterThan(0);
    expect(style.height).toBeGreaterThan(0);
    expect(style.x).toBeGreaterThanOrEqual(0);
    expect(style.y).toBeGreaterThanOrEqual(0);
    expect(style.right).toBeLessThanOrEqual(1280);
    expect(style.bottom).toBeLessThanOrEqual(900);
    await page.keyboard.press("Escape");
    await page.mouse.move(1270, 890);
  }
});

test("primitive surfaces and controls follow token selections", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/tests/browser/gallery.html");
  const styles = () => page.evaluate(() => {
    const card = document.querySelector('[data-slot="card"]')!;
    const input = document.querySelector('[data-slot="input"]')!;
    const button = document.querySelector('[data-slot="button"]')!;
    const ratio = document.querySelector('[data-slot="aspect-ratio"]')!;
    const cardStyle = getComputedStyle(card);
    const inputStyle = getComputedStyle(input);
    const buttonStyle = getComputedStyle(button);
    const { width, height } = ratio.getBoundingClientRect();
    return { card: cardStyle.backgroundColor, inputBorder: inputStyle.borderColor, inputFont: inputStyle.fontFamily, button: buttonStyle.backgroundColor, ratio: width / height };
  });
  const light = await styles();
  expect(light.card).not.toBe("rgba(0, 0, 0, 0)");
  expect(light.inputBorder).not.toBe("rgba(0, 0, 0, 0)");
  expect(light.button).not.toBe("rgba(0, 0, 0, 0)");
  expect(light.ratio).toBeCloseTo(16 / 9, 1);
  await page.getByLabel("Look").selectOption("notebook");
  await page.getByLabel("Mode").selectOption("dark");
  const dark = await styles();
  expect(dark.card).not.toBe(light.card);
  expect(dark.button).not.toBe(light.button);
  expect(dark.inputFont).toContain("Source Serif 4");
});

test("tablet changes the viewport and media-query layout seen by Skeletons", async ({ page }) => {
  await page.goto("/tests/browser/gallery.html");
  const previewFrame = page.locator("iframe[title='ReviewPanel · plain']");
  const preview = page.frameLocator("iframe[title='ReviewPanel · plain']").locator(".review-panel");
  await expect.poll(() => previewFrame.evaluate((frame) => (frame as HTMLIFrameElement).contentWindow?.innerWidth)).toBe(1440);
  await expect(preview).toHaveCSS("display", "grid");
  await expect(page.frameLocator("iframe[title='ReviewPanel · plain']").locator("[data-match-media]")).toHaveText("wide");
  await page.getByLabel("Screen size").selectOption("tablet");
  await expect.poll(() => previewFrame.evaluate((frame) => (frame as HTMLIFrameElement).contentWindow?.innerWidth)).toBe(800);
  await expect(preview).toHaveCSS("display", "flex");
  await expect(page.frameLocator("iframe[title='ReviewPanel · plain']").locator("[data-match-media]")).toHaveText("narrow");
});

test("tablet viewport stays fixed when text size changes and previews fit their cards", async ({ page }) => {
  await page.goto("/tests/browser/gallery.html");
  await page.getByLabel("Screen size").selectOption("tablet");
  const frame = page.locator("iframe[title='ReviewPanel · plain']");
  await expect.poll(() => frame.evaluate((element) => (element as HTMLIFrameElement).contentWindow?.innerWidth)).toBe(800);
  await expect(frame).toHaveAttribute("width", "800");
  await page.getByLabel("Text size").selectOption("1");
  await expect.poll(() => frame.evaluate((element) => (element as HTMLIFrameElement).contentWindow?.innerWidth)).toBe(800);
  await expect(page.frameLocator("iframe[title='ReviewPanel · plain']").locator("[data-match-media]")).toHaveText("narrow");
  const bounds = await page.locator("[data-skeleton='ReviewPanel'][data-gallery-state='plain'] .gallery-preview").boundingBox();
  const displayed = await frame.boundingBox();
  expect(displayed && bounds && displayed.width).toBeLessThanOrEqual(bounds!.width + 1);
  expect(bounds && displayed && displayed.x + displayed.width).toBeLessThanOrEqual(bounds!.x + bounds!.width + 1);
});

test("desktop preview scales into its card while keeping a 1440 px viewport", async ({ page }) => {
  await page.setViewportSize({ width: 1201, height: 900 });
  await page.goto("/tests/browser/gallery.html");
  const card = page.locator("[data-skeleton='ReviewPanel'][data-gallery-state='plain'] .gallery-preview");
  const frame = card.locator("iframe[title='ReviewPanel · plain']");
  await expect.poll(() => frame.evaluate((element) => (element as HTMLIFrameElement).contentWindow?.innerWidth)).toBe(1440);
  await waitForStableHeight(frame);
  const { cardBounds, frameBounds } = await frame.evaluate((element) => ({
    cardBounds: element.closest(".gallery-preview")!.getBoundingClientRect().toJSON(),
    frameBounds: element.getBoundingClientRect().toJSON(),
  }));
  expect(frameBounds.left).toBeGreaterThanOrEqual(cardBounds.left);
  expect(frameBounds.top).toBeGreaterThanOrEqual(cardBounds.top);
  expect(frameBounds.right).toBeLessThanOrEqual(cardBounds.right + 1);
  expect(frameBounds.bottom).toBeLessThanOrEqual(cardBounds.bottom + 1);
});

test("renders examples and contains a failed Skeleton state to its card", async ({ page }) => {
  await page.goto("/tests/browser/gallery.html");
  await expect(page.frameLocator("iframe[title='ReviewPanel · plain']").locator("body")).toContainText("1one");
  await expect(page.frameLocator("iframe[title='ReviewPanel · busy']").locator("body")).toContainText("4twothree");
  await expect(page.frameLocator("iframe[title='ReviewShell · plain']").locator("body")).toContainText("content");
  await expect(page.frameLocator("iframe[title='ReviewPanel · error']").getByRole("alert")).toContainText("ReviewPanel · error: preview failed");
  await expect(page.locator("[data-skeleton='ReviewPanel'][data-gallery-state='plain']")).toBeVisible();
  const panelResources = await page.locator("iframe[title='ReviewPanel · plain']").evaluate((frame) => (frame as HTMLIFrameElement).contentWindow?.performance.getEntriesByType("resource").map(({ name }) => name) ?? []);
  const shellResources = await page.locator("iframe[title='ReviewShell · plain']").evaluate((frame) => (frame as HTMLIFrameElement).contentWindow?.performance.getEntriesByType("resource").map(({ name }) => name) ?? []);
  expect(panelResources.some((url) => url.includes("/ReviewPanel/entry.ts"))).toBe(true);
  expect(panelResources.some((url) => url.includes("/ReviewShell/entry.ts"))).toBe(false);
  expect(shellResources.some((url) => url.includes("/ReviewShell/entry.ts"))).toBe(true);
  expect(shellResources.some((url) => url.includes("/ReviewPanel/entry.ts"))).toBe(false);
});

test("waits for the requested fixture before sending its first height", async ({ page }) => {
  let releaseImport!: () => void;
  let importRequested!: () => void;
  const heldImport = new Promise<void>((resolve) => { releaseImport = resolve; });
  const importStarted = new Promise<void>((resolve) => { importRequested = resolve; });
  await page.route("**/assets/ReviewPanel-*.js", async (route) => {
    importRequested();
    const response = await route.fetch();
    await heldImport;
    await route.fulfill({ response });
  });
  await page.goto(reviewPanelUrl, { waitUntil: "domcontentloaded" });
  const frame = page.locator("iframe[title='ReviewPanel · plain']");
  await expect(frame).toBeAttached();
  await importStarted;
  const placeholder = await sampleHeightAcrossFrames(frame).finally(releaseImport);
  expect(placeholder).toMatchObject({ firstHeight: 1, height: 1, stable: false });
  await expect(frame.contentFrame().locator(".review-panel")).toBeVisible();
  await expect.poll(() => frame.getAttribute("height").then(Number)).toBeGreaterThan(1);
  const sample = await waitForStableHeight(frame);
  expect(sample.height).toBeGreaterThan(1);
});

test("waits for fonts requested by a new look before reporting height", async ({ page }) => {
  await page.addInitScript(() => {
    const messages: { source: MessageEventSource | null; height: number }[] = [];
    window.addEventListener("message", (event: MessageEvent) => {
      if (event.data?.type === "preview-height") messages.push({ source: event.source, height: event.data.height });
    });
    (window as Window & { __previewHeightMessages?: typeof messages }).__previewHeightMessages = messages;
  });
  await page.goto(contentGalleryUrl(["List · default"]));
  const frame = page.locator("iframe[title='List · default']");
  await expect(frame.contentFrame().getByText("First item")).toBeVisible();
  await waitForStableHeight(frame);
  const messageCount = () => frame.evaluate((element) => {
    const sourceWindow = (element as HTMLIFrameElement).contentWindow;
    return (window as Window & { __previewHeightMessages?: { source: MessageEventSource | null; height: number }[] }).__previewHeightMessages?.filter(({ source }) => source === sourceWindow).length ?? 0;
  });
  const initialMessageCount = await messageCount();
  const preview = await (await frame.elementHandle()).contentFrame();
  const fontPath = fileURLToPath(new URL("../../public/fonts/source-serif-4/SourceSerif4.ttf", import.meta.url));
  let releaseFont!: () => void;
  let markFontRequested!: () => void;
  const heldFont = new Promise<void>((resolve) => { releaseFont = resolve; });
  const fontRequested = new Promise<void>((resolve) => { markFontRequested = resolve; });
  await page.route("**/fonts/source-serif-4/SourceSerif4.ttf", async (route) => {
    if (route.request().frame() !== preview) return route.continue();
    markFontRequested();
    await heldFont;
    await route.fulfill({ path: fontPath, contentType: "font/ttf" });
  });
  const frameRoot = frame.contentFrame().locator("html");
  const fontStatus = () => frameRoot.evaluate((element) => element.ownerDocument.fonts.status);
  try {
    await page.getByLabel("Look").selectOption("notebook");
    await fontRequested;
    await expect(frameRoot).toHaveAttribute("data-look", "notebook");
    await page.getByLabel("Text size").selectOption("5");
    await expect(frameRoot).toHaveAttribute("data-text-size", "5");
    expect(await fontStatus()).toBe("loading");
    await frame.evaluate(() => new Promise<void>((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
    expect(await messageCount()).toBe(initialMessageCount);
  } finally {
    releaseFont();
    await page.unrouteAll({ behavior: "wait" });
  }
  await expect.poll(fontStatus).toBe("loaded");
  await expect.poll(messageCount).toBeGreaterThan(initialMessageCount);
  const sample = await waitForStableHeight(frame);
  expect(Math.abs(sample.height - sample.contentHeight)).toBeLessThanOrEqual(1);
});

test("fits short and tall content by sizing iframes from their document", async ({ page }) => {
  await page.goto("/tests/browser/gallery.html");
  for (const [state, comparison] of [["busy", (height: number) => height < 900], ["tall", (height: number) => height > 900]] as const) {
    const frame = page.locator(`iframe[title='ReviewPanel · ${state}']`);
    await expect(frame.contentFrame().locator("html")).toHaveAttribute("data-text-size", "3");
    await expect(frame.contentFrame().locator(".review-panel")).toBeVisible();
    const sample = await waitForStableHeight(frame);
    const dimensions = await frame.evaluate((element) => {
      const iframe = element as HTMLIFrameElement;
      const stage = iframe.parentElement!;
      return { height: Number(iframe.height), displayedHeight: iframe.getBoundingClientRect().height, stageHeight: stage.clientHeight };
    });
    expect(dimensions.height).toBe(sample.height);
    expect(Math.abs(sample.height - sample.contentHeight)).toBeLessThanOrEqual(1);
    expect(comparison(sample.height)).toBe(true);
    expect(Math.abs(dimensions.displayedHeight - dimensions.stageHeight)).toBeLessThan(2);
  }
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(await page.evaluate(() => document.documentElement.clientWidth));
});

test("height stability rejects a mismatch on the first animation frame", async ({ page }) => {
  await page.goto("/tests/browser/gallery.html");
  const frame = page.locator("iframe[title='ReviewPanel · plain']");
  await expect(frame.contentFrame().locator(".review-panel")).toBeVisible();
  await waitForStableHeight(frame);
  const sample = await sampleHeightAcrossFrames(frame, true);
  expect(sample.stable).toBe(false);
  expect(Math.abs(sample.firstHeight - sample.firstContentHeight)).toBeGreaterThan(1);
  expect(Math.abs(sample.height - sample.contentHeight)).toBeLessThanOrEqual(1);
});

test("iframe height shrinks after text size changes from 5 to 1", async ({ page }) => {
  await page.goto("/tests/browser/gallery.html");
  const frame = page.locator("iframe[title='ReviewPanel · plain']");
  const frameRoot = frame.contentFrame().locator("html");
  await expect(frame.contentFrame().locator(".review-panel")).toBeVisible();
  await frame.evaluate((element) => {
    const iframe = element as HTMLIFrameElement;
    const root = iframe.contentDocument!.documentElement;
    const snapshots: { textSize: string | undefined; textScale: string }[] = [];
    new MutationObserver((records) => {
      if (records.some(({ attributeName }) => attributeName === "data-text-size")) snapshots.push({
        textSize: root.dataset.textSize,
        textScale: getComputedStyle(root).getPropertyValue("--text-scale").trim(),
      });
    }).observe(root, { attributes: true, attributeFilter: ["data-text-size"] });
    (iframe.contentWindow as Window & { __previewRootSettings?: typeof snapshots }).__previewRootSettings = snapshots;
  });
  await page.getByLabel("Text size").selectOption("5");
  await expect(frameRoot).toHaveAttribute("data-text-size", "5");
  await expect.poll(() => frame.evaluate((element) => {
    const iframe = element as HTMLIFrameElement;
    return (iframe.contentWindow as (Window & { __previewRootSettings?: { textSize: string | undefined; textScale: string }[] }) | null)?.__previewRootSettings?.some(({ textSize }) => textSize === "5") ?? false;
  })).toBe(true);
  const firstTextSizeApplication = await frame.evaluate((element) => {
    const iframe = element as HTMLIFrameElement;
    return (iframe.contentWindow as (Window & { __previewRootSettings?: { textSize: string | undefined; textScale: string }[] }) | null)?.__previewRootSettings?.find(({ textSize }) => textSize === "5");
  });
  expect(firstTextSizeApplication?.textScale).toBe(tokens.derivedTokens.textSize["5"]["--text-scale"]);
  const largeSample = await waitForStableHeight(frame);
  const largeHeight = largeSample.height;
  await page.getByLabel("Text size").selectOption("1");
  await expect(frameRoot).toHaveAttribute("data-text-size", "1");
  const smallSample = await waitForStableHeight(frame);
  const smallHeight = smallSample.height;
  expect(smallHeight).toBeLessThan(largeHeight);
});

test("ignores forged preview height messages from the parent window", async ({ page }) => {
  await page.goto("/tests/browser/gallery.html");
  const frame = page.locator("iframe[title='ReviewPanel · plain']");
  await expect(frame.contentFrame().locator("html")).toHaveAttribute("data-text-size", "3");
  await expect(frame.contentFrame().locator(".review-panel")).toBeVisible();
  const sample = await waitForStableHeight(frame);
  const height = sample.height;
  await page.evaluate(() => window.postMessage({ type: "preview-height", height: 9999 }, location.origin));
  await expect(frame).toHaveAttribute("height", String(height));
});

test("production build includes and serves the preview page", async ({ page }) => {
  const response = await page.goto(builtPreviewUrl("/preview.html?entry=missing&state=plain"));
  expect(response?.status()).toBe(200);
  await page.evaluate(() => window.postMessage({ styles: "", texture: "none", look: "default", mode: "light", density: "comfortable", textSize: "3", deviceClass: "desktop" }, location.origin));
  await expect(page.getByRole("alert")).toHaveText("Preview unavailable");
});

test("preview ignores styling messages from unrelated same-origin frames", async ({ page }) => {
  await page.goto("/tests/browser/gallery.html");
  const frame = page.locator("iframe[title='ReviewPanel · plain']");
  await expect(page.frameLocator("iframe[title='ReviewPanel · plain']").locator("body")).toContainText("Preview heading");
  await page.evaluate(async () => {
    const target = (document.querySelector("iframe[title='ReviewPanel · plain']") as HTMLIFrameElement).contentWindow!;
    const sender = document.createElement("iframe");
    sender.src = "/tests/browser/preview-frame.html?entry=missing&state=plain";
    document.body.append(sender);
    await new Promise<void>((resolve) => sender.addEventListener("load", () => resolve(), { once: true }));
    const targetScript = target.document.createElement("script");
    targetScript.textContent = "window.addEventListener('message', () => document.documentElement.dataset.messageSeen = 'yes', { once: true })";
    target.document.body.append(targetScript);
    Object.defineProperty(sender.contentWindow!, "targetPreview", { value: target });
    const senderScript = sender.contentDocument!.createElement("script");
    senderScript.textContent = "targetPreview.postMessage({ styles: '--foreground: rgb(255, 0, 0)', texture: 'paper-grain', look: 'default', mode: 'light', density: 'comfortable', textSize: '3', deviceClass: 'desktop' }, location.origin)";
    sender.contentDocument!.body.append(senderScript);
  });
  await expect.poll(() => frame.evaluate((element) => (element as HTMLIFrameElement).contentDocument?.documentElement.dataset.messageSeen)).toBe("yes");
  expect(await frame.evaluate((element) => (element as HTMLIFrameElement).contentDocument?.documentElement.dataset.texture)).toBe("none");
});

test("Notebook applies its bundled body font, paper texture, and both mode palettes without changing Skeleton headings", async ({ page }) => {
  await page.goto(reviewPanelUrl, { waitUntil: "domcontentloaded" });
  await page.getByLabel("Look").selectOption("notebook");
  const frame = page.locator("iframe[title='ReviewPanel · plain']");
  await expect(frame.contentFrame().locator("html")).toHaveAttribute("data-look", "notebook");
  await waitForStableHeight(frame);
  const root = page.locator("[data-gallery-root]");
  await expect(root).toHaveCSS("font-family", /Source Serif 4/);
  const preview = page.frameLocator("iframe[title='ReviewPanel · plain']");
  const previewRoot = preview.locator("html");
  await expect(previewRoot).toHaveAttribute("data-look", "notebook");
  await expect.poll(() => frame.evaluate((element) => (element as HTMLIFrameElement).contentDocument?.fonts.status)).toBe("loaded");
  await waitForStableHeight(frame);
  const previewHeading = preview.locator("[data-preview-heading]");
  const previewBody = preview.locator("body");
  await expect(previewBody).toHaveCSS("font-family", /Source Serif 4/);
  const previewBodyFont = await previewBody.evaluate(async (element) => {
    await element.ownerDocument.fonts.load('16px "Source Serif 4"');
    return getComputedStyle(element).fontFamily;
  });
  expect(await previewHeading.evaluate((element) => getComputedStyle(element).fontFamily)).toBe(previewBodyFont);
  for (const size of ["1", "2", "3", "4", "5"] as const) {
    await page.getByLabel("Text size").selectOption(size);
    await expect(previewRoot).toHaveAttribute("data-text-size", size);
    await waitForStableHeight(frame);
    const actual = Number.parseFloat(await previewHeading.evaluate((element) => getComputedStyle(element).fontSize));
    const expected = Number.parseFloat(tokens.derivedTokens.textSize[size].headings["--heading-2"]) * 16;
    expect(actual).toBeCloseTo(expected, 1);
  }
  expect(await root.evaluate((element) => getComputedStyle(element).backgroundImage)).toContain("paper-grain.svg");
  const textureDetails = async () => previewRoot.evaluate(async (element) => {
    const url = getComputedStyle(element).backgroundImage.match(/url\(["']?(.*?)["']?\)/)?.[1];
    if (!url) return null;
    const image = new Image();
    image.src = url;
    await image.decode();
    return [url, image.naturalWidth, image.naturalHeight, getComputedStyle(element).backgroundColor];
  });
  expect((await textureDetails())?.slice(0, 1)[0]).toMatch(/\/textures\/paper-grain\.svg$/);
  expect((await textureDetails())?.slice(1)).toEqual([160, 160, "rgb(251, 247, 237)"]);
  expect(await root.evaluate((element) => getComputedStyle(element).backgroundColor)).toBe("rgb(251, 247, 237)");
  await page.getByLabel("Mode").selectOption("dark");
  await expect(previewRoot).toHaveAttribute("data-mode", "dark");
  await waitForStableHeight(frame);
  expect(await root.evaluate((element) => getComputedStyle(element).backgroundColor)).toBe("rgb(32, 31, 26)");
  expect(await root.evaluate((element) => getComputedStyle(element).backgroundImage)).toContain("paper-grain.svg");
  expect((await textureDetails())?.slice(0, 1)[0]).toMatch(/\/textures\/paper-grain\.svg$/);
  expect((await textureDetails())?.slice(1)).toEqual([160, 160, "rgb(32, 31, 26)"]);
});


async function waitForContentPreviewSettings(page: Page, titles: string[], settings: { look: string; mode: string; density: string; textSize: string; deviceClass: string }, allPreviews = false) {
  await expect.poll(() => page.locator("iframe.gallery-preview-frame").evaluateAll((frames, args) => {
    if (args.allPreviews && frames.length !== args.titles.length) return `frames: ${frames.length}/${args.titles.length}`;
    const byTitle = new Map((frames as HTMLIFrameElement[]).map((frame) => [frame.title, frame]));
    for (const title of args.titles) {
      const frame = byTitle.get(title);
      const doc = frame?.contentDocument;
      const root = doc?.getElementById("root");
      if (!frame || !doc || !root?.children.length) return `${title}: loading preview`;
      if (/Preview unavailable|preview failed/.test(root.textContent ?? "")) return `${title}: ${root.textContent}`;
      if (args.allPreviews && frame.dataset.deviceClass !== args.settings.deviceClass) return `${title}: iframe device ${frame.dataset.deviceClass}`;
      for (const [key, value] of Object.entries(args.settings)) {
        if (doc.documentElement.dataset[key] !== value) return `${title}: ${key} ${doc.documentElement.dataset[key]}, expected ${value}`;
      }
      if (doc.fonts.status !== "loaded") return `${title}: fonts loading`;
    }
    return "ready";
  }, { titles, settings, allPreviews }), { timeout: allPreviews ? 10000 : 15000 }).toBe("ready");
}

test("content skeletons render every declared gallery state across gallery settings", async ({ page }) => {
  await page.goto(contentGalleryUrl(), { waitUntil: "domcontentloaded" });
  await expect(page.locator("[data-gallery-root]")).toBeAttached();
  const { cards, settings } = await page.locator("[data-gallery-root]").evaluate((gallery) => {
    const value = (label: string) => gallery.querySelector<HTMLSelectElement>(`select[aria-label="${label}"]`)!.value;
    const cards = [...gallery.querySelectorAll<HTMLElement>(".gallery-card[data-skeleton]")].map(({ dataset }) => ({
      name: dataset.skeleton!,
      state: dataset.galleryState!,
    }));
    const settings = { look: value("Look"), mode: value("Mode"), density: value("Density"), textSize: value("Text size"), deviceClass: value("Screen size") };
    return { cards, settings };
  });
  const names = new Set(cards.map(({ name }) => name));
  const titles = cards.map(({ name, state }) => `${name} · ${state}`);
  expect(names).toEqual(new Set(["DataTable", "DataChart", "CodeBlock", "MediaPlayer", "ArtifactWorkspace", "Checklist", "List", "Metric", "Tabs", "Card", "ChangeNotice", "ProposalCard", "Nudge"]));
  await waitForContentPreviewSettings(page, titles, settings, true);
  const cardEmpty = page.frameLocator('iframe[title="Card · empty"]').locator("[data-slot='empty']");
  const emptyBorder = await cardEmpty.evaluate((element) => ({
    width: getComputedStyle(element).borderTopWidth,
    style: getComputedStyle(element).borderTopStyle,
    token: getComputedStyle(element.ownerDocument.documentElement).getPropertyValue("--border-width").trim(),
  }));
  expect(emptyBorder.width).toBe(emptyBorder.token);
  expect(emptyBorder.style).toBe("dashed");

  await selectGallerySettings(page, { Look: "notebook", Mode: "dark", Density: "spacious", "Text size": "5", "Screen size": "tablet" });
  await expect(page.locator("[data-gallery-root]")).toHaveAttribute("data-look", "notebook");
  await expect(page.locator("[data-gallery-root]")).toHaveAttribute("data-mode", "dark");
  await expect(page.locator("[data-gallery-root]")).toHaveAttribute("data-device-class", "tablet");
  const selectedSettings = { look: "notebook", mode: "dark", density: "spacious", textSize: "5", deviceClass: "tablet" };
  await waitForContentPreviewSettings(page, titles, selectedSettings, true);
  await expect(page.frameLocator('iframe[title="DataTable · table"]').locator("html")).toHaveAttribute("data-mode", "dark");
  await expect(page.frameLocator('iframe[title="DataTable · table"]').locator("table")).toBeVisible();
  await expect(page.frameLocator('iframe[title="Tabs · default"]').getByRole("tablist")).toBeVisible();
  const chartView = page.frameLocator('iframe[title="DataTable · chart"]');
  await expect(chartView.locator("svg")).toBeVisible();
  await expect(chartView.getByText("January: 120")).toBeAttached();
  await expect(page.frameLocator('iframe[title="DataChart · long_content"]').locator("svg")).toBeVisible();
  await expect(page.frameLocator('iframe[title="CodeBlock · diff"]').locator("pre")).toContainText("current");
  await expect(page.frameLocator('iframe[title="CodeBlock · stack_trace"]').getByRole("button", { name: /TypeError/ })).toBeVisible();
  await expect(page.frameLocator('iframe[title="CodeBlock · terminal"]').locator("[role=region] .text-terminal-success")).toContainText("All tests passed");
  const checklist = page.frameLocator('iframe[title="Checklist · default"]');
  const checkbox = checklist.getByRole("checkbox").first();
  await checkbox.click();
  await expect(checkbox).toHaveAttribute("aria-checked", "false");
  const tabs = page.frameLocator('iframe[title="Tabs · default"]');
  await tabs.getByRole("tab", { name: "Details" }).click();
  await expect(tabs.getByRole("tab", { name: "Details" })).toHaveAttribute("aria-selected", "true");
  await expect(tabs.getByRole("tabpanel").getByText("additional-details")).toBeVisible();
  for (const device of ["desktop", "tablet"] as const) {
    await selectGallerySettings(page, { "Screen size": device });
    await waitForContentPreviewSettings(page, titles, { ...selectedSettings, deviceClass: device }, true);
  }
});

for (const look of ["default", "focused", "notebook"] as const) {
  test(`WidgetPicker gallery dialog Close meets the target size across modes and screens in ${look}`, async ({ page }) => {
    await page.goto("/tests/browser/widget-picker-gallery.html");
    const frame = page.locator('iframe[title="WidgetPicker · open"]');
    const preview = frame.contentFrame();
    const waitForDialog = () => page.waitForFunction(() => {
      const dialog = document.querySelector<HTMLIFrameElement>('iframe[title="WidgetPicker · open"]')?.contentDocument?.querySelector("[data-widget-picker-dialog]");
      return !!dialog && dialog.getBoundingClientRect().width > 0;
    });
    await openPickerPreview(page, "WidgetPicker · open");
    const dialog = preview.locator("[data-widget-picker-dialog]");
    const close = dialog.getByRole("button", { name: "Close widget picker" });
    await waitForDialog();
    await page.getByLabel("Look").selectOption(look);
    for (const mode of ["light", "dark"]) {
      await page.getByLabel("Mode").selectOption(mode);
      for (const device of ["desktop", "tablet"]) {
        await page.getByLabel("Screen size").selectOption(device);
        await expect(frame).toHaveAttribute("data-device-class", device);
        await page.waitForFunction((expectedDevice) => {
          const preview = document.querySelector<HTMLIFrameElement>('iframe[title="WidgetPicker · open"]')?.contentDocument;
          return preview?.documentElement?.dataset.deviceClass === expectedDevice && !!preview.querySelector("#root")?.childElementCount;
        }, device);
        if (!(await dialog.count())) {
          await openPickerPreview(page, "WidgetPicker · open");
          await waitForDialog();
        }
        const bounds = await close.evaluate((element) => {
          const control = getComputedStyle(element);
          const style = getComputedStyle(element.ownerDocument.documentElement);
          const target = parseFloat(style.getPropertyValue("--control-height")) * parseFloat(style.fontSize);
          return { width: parseFloat(control.width), height: parseFloat(control.height), target };
        });
        expect(bounds.width, `${look} ${mode} ${device}`).toBeGreaterThanOrEqual(bounds.target);
        expect(bounds.height, `${look} ${mode} ${device}`).toBeGreaterThanOrEqual(bounds.target);
      }
    }
  });
}

test("open WidgetPicker gallery states show dialogs without moving focus on page load", async ({ page }) => {
  await page.goto("/");
  for (const state of ["open", "long-content"]) {
    await page.locator(`iframe[title="WidgetPicker · ${state}"]`).contentFrame().locator("#root > *").first().waitFor({ state: "attached" });
    const frame = page.frameLocator(`iframe[title="WidgetPicker · ${state}"]`);
    const dialog = frame.getByRole("dialog");
    await expect(dialog).toBeVisible();
    await expect(dialog.getByRole("switch")).toHaveCount(5);
  }
  await expect.poll(() => page.evaluate(() => {
    const pickerFrames = Array.from(document.querySelectorAll<HTMLIFrameElement>('iframe[title^="WidgetPicker · "]'));
    return pickerFrames
      .filter(({ title }) => /WidgetPicker · (open|long-content)$/.test(title))
      .every((frame) => {
        const frameDocument = frame.contentDocument;
        return !!frameDocument && frameDocument.activeElement === frameDocument.body;
      });
  })).toBe(true);
});

test("conversation gallery renders every declared state", async ({ page }) => {
  await page.goto(builtPreviewUrl("/tests/browser/conversation-gallery.html"), { waitUntil: "domcontentloaded" });
  await expect(page.locator("[data-gallery-root]")).toBeAttached();
  const states = await page.locator(".gallery-card[data-skeleton]").evaluateAll((elements) => elements.map((element) => `${element.getAttribute("data-skeleton")} · ${element.getAttribute("data-gallery-state")}`));
  expect(new Set(states.map((title) => title.split(" · ")[0]))).toEqual(new Set(["MessageBody", "Details", "RunActivity", "MessageActions", "AttachmentTray", "Citation", "ContextChip", "ShortcutChips", "ApprovalRequest"]));
  await expect.poll(() => page.locator("iframe").evaluateAll((frames, expectedTitles) => {
    if (frames.length !== expectedTitles.length) return `frames: ${frames.length}/${expectedTitles.length}`;
    const remainingTitles = new Set(expectedTitles);
    for (const frame of frames as HTMLIFrameElement[]) {
      if (!remainingTitles.delete(frame.title)) return `${frame.title}: unexpected`;
      const root = frame.contentDocument?.querySelector("#root");
      if (!root?.children.length) return `${frame.title}: loading`;
      if (/Preview unavailable|preview failed/.test(root.textContent ?? "")) return `${frame.title}: ${root.textContent}`;
    }
    return remainingTitles.size ? `${remainingTitles.size} states missing` : "ready";
  }, states), { timeout: 10000 }).toBe("ready");
});

test("combined gallery mounts T10 content and T9 conversation previews", async ({ page }) => {
  await page.goto("/");
  await waitForContentPreviewSettings(page, ["DataTable · table", "MessageBody · message"], {
    look: await page.getByLabel("Look").inputValue(),
    mode: await page.getByLabel("Mode").inputValue(),
    density: await page.getByLabel("Density").inputValue(),
    textSize: await page.getByLabel("Text size").inputValue(),
    deviceClass: await page.getByLabel("Screen size").inputValue(),
  });
  const table = page.frameLocator('iframe[title="DataTable · table"]');
  await expect(table.getByRole("table")).toBeVisible();
  const message = page.frameLocator('iframe[title="MessageBody · message"]');
  await expect(message.getByRole("article", { name: "Message" })).toBeVisible();
});

test("compact tablet conversation controls meet the 44px target in both dimensions", async ({ page }) => {
  const titles = ["RunActivity · folded", "MessageActions · prose"];
  const search = new URLSearchParams(titles.map((title) => ["preview", title]));
  search.set("device", "tablet");
  await page.goto(builtPreviewUrl(`/tests/browser/conversation-gallery.html?${search}`));
  await selectGallerySettings(page, { Density: "compact", "Text size": "1" });
  await waitForContentPreviewSettings(page, titles, {
    look: "default", mode: "light", density: "compact", textSize: "1", deviceClass: "tablet",
  }, true);
  const activity = page.frameLocator('iframe[title="RunActivity · folded"]');
  const disclosure = activity.getByRole("button");
  await expect.poll(() => disclosure.boundingBox()).toMatchObject({ width: expect.any(Number), height: expect.any(Number) });
  const activitySize = await disclosure.boundingBox();
  expect(activitySize!.width).toBeGreaterThanOrEqual(44);
  expect(activitySize!.height).toBeGreaterThanOrEqual(44);
  const actions = page.frameLocator('iframe[title="MessageActions · prose"]');
  for (const name of ["Helpful", "Not helpful", "Prose", "List", "Table"]) {
    const button = actions.getByRole("button", { name, exact: true });
    const size = await button.boundingBox();
    expect(size, name).not.toBeNull();
    expect(size!.width, `${name} width`).toBeGreaterThanOrEqual(44);
    expect(size!.height, `${name} height`).toBeGreaterThanOrEqual(44);
  }
});


async function assertGalleryMatrix(page: Page, device: "desktop" | "tablet", fixture: string, skeletonNames: string[], styleNames: string[]) {
  await page.goto(fixture, { waitUntil: "domcontentloaded" });
  await expect(page.locator("[data-gallery-root]"), `initial gallery device is ${device}`).toHaveAttribute("data-device-class", device);
  await expect.poll(() => page.locator("iframe.gallery-preview-frame").evaluateAll((frames, { names, device }) => {
    const previews = (frames as HTMLIFrameElement[]).filter((frame) => names.some((name) => frame.title.startsWith(`${name} · `)));
    return names.every((name) => previews.some((frame) => frame.title.startsWith(`${name} · `))) && previews.every((frame) => {
      const root = frame.contentDocument?.getElementById("root");
      return frame.dataset.deviceClass === device && !!root && !/Preview unavailable|preview failed/.test(root.textContent ?? "");
    });
  }, { names: skeletonNames, device }), { timeout: 10000 }).toBe(true);
  const looks = ["default", "focused", "notebook"] as const;
  const densities = ["compact", "comfortable", "spacious"] as const;
  const sizes = ["1", "2", "3", "4", "5"] as const;
  const modes = ["light", "dark"] as const;
  let combinations = 0;
  for (const look of looks) for (const mode of modes) {
    const lookConfig = lookById[look];
    const variants = densities.flatMap((density) => sizes.map((textSize) => ({
      density,
      textSize,
      densitySpace: tokens.derivedTokens.density[density]["--space-1"],
      checkStyles: textSize === "1",
      checkHeight: textSize === "1" && density === "compact",
    })));
    const expected = {
      skeletonNames, styleNames, variants, look, mode, device,
      width: device === "tablet" ? 800 : 1440,
      background: lookConfig[mode].background,
      font: tokens.typefaces[lookConfig.typeface.body as keyof typeof tokens.typefaces].family,
    };
    const result = await test.step(`${look}/${mode}/${device}`, () => page.evaluate(async ({
      skeletonNames, styleNames, variants, look, mode, device, width, background, font,
    }) => {
      const gallery = document.querySelector<HTMLElement>("[data-gallery-root]")!;
      const controls = new Map([...gallery.querySelectorAll("select[aria-label]")].map((select) => [select.getAttribute("aria-label"), select as HTMLSelectElement]));
      const frames = [...gallery.querySelectorAll<HTMLIFrameElement>("iframe")].filter((frame) => skeletonNames.some((name) => frame.title.startsWith(`${name} · `)));
      const styledFrames = new Set(frames.filter((frame) => styleNames.some((name) => frame.title.startsWith(`${name} · `))));
      const nextFrame = () => new Promise<void>((resolve) => requestAnimationFrame(() => resolve()));

      function checkPreviews({ density, textSize, densitySpace, checkStyles, checkHeight }: typeof variants[number]) {
        const settings = { look, mode, density, textSize, deviceClass: device };
        if (Object.entries(settings).some(([key, value]) => gallery.dataset[key] !== value)) return "gallery settings";
        if (frames.length < skeletonNames.length) return "missing frames";
        for (const frame of frames) {
          const doc = frame.contentDocument;
          const root = doc?.getElementById("root");
          if (!doc || !root?.children.length || !root.textContent?.trim()) return `${frame.title}: content`;
          if (/Preview unavailable|preview failed/.test(root.textContent)) return `${frame.title}: preview fallback`;
          const html = doc.documentElement;
          for (const [key, value] of Object.entries(settings)) {
            if (html.dataset[key] !== value) return `${frame.title}: ${key} ${html.dataset[key]}, expected ${value}`;
          }
          if (frame.contentWindow?.innerWidth !== width) return `${frame.title}: viewport width`;
          if (checkStyles && styledFrames.has(frame)) {
            const style = getComputedStyle(html);
            if (style.getPropertyValue("--space-1").trim() !== densitySpace) return `${frame.title}: density token`;
            if (style.getPropertyValue("--background").trim() !== background) return `${frame.title}: mode palette`;
            if (doc.fonts.status !== "loaded" || !getComputedStyle(root).fontFamily.includes(font)) return `${frame.title}: font not ready`;
            if (checkHeight && Math.abs(Number(frame.height) - root.getBoundingClientRect().height) > 1) return `${frame.title}: unstable frame height`;
          }
        }
        return "ready";
      }

      let count = 0;
      for (const variant of variants) {
        const deadline = performance.now() + 10000;
        for (const [label, value] of Object.entries({ Look: look, Mode: mode, Density: variant.density, "Text size": variant.textSize })) {
          const select = controls.get(label);
          if (!select || ![...select.options].some((option) => option.value === value)) {
            throw new Error(`Gallery setting ${label} has no option ${value}`);
          }
          if (select.value === value) continue;
          select.value = value;
          select.dispatchEvent(new Event("input", { bubbles: true }));
          select.dispatchEvent(new Event("change", { bubbles: true }));
        }
        if (variant.checkHeight) {
          await nextFrame();
          await nextFrame();
        }
        let status = checkPreviews(variant);
        while (status !== "ready" && performance.now() < deadline) {
          await nextFrame();
          status = checkPreviews(variant);
        }
        if (status !== "ready") return { count, failure: `${variant.density}/${variant.textSize}: ${status}` };
        count++;
      }
      return { count, failure: undefined };
    }, expected));
    expect(result.failure, `${look}/${mode}/${device}`).toBeUndefined();
    combinations += result.count;
  }
  expect(combinations).toBe(90);
}

const contentMatrixNames = ["DataTable", "DataChart", "CodeBlock", "MediaPlayer", "ArtifactWorkspace", "Checklist", "List", "Metric", "Tabs", "Card"];
const contentMatrixStyles = ["DataChart", "Tabs", "CodeBlock", "Card"];
const conversationMatrixNames = ["MessageBody", "Details", "RunActivity", "MessageActions", "AttachmentTray", "Citation", "ContextChip", "ShortcutChips", "ApprovalRequest"];

test("content skeletons survive every desktop gallery setting", async ({ page }) => {
  await assertGalleryMatrix(page, "desktop", contentGalleryUrl(), contentMatrixNames, contentMatrixStyles);
});

test("content skeletons survive every tablet gallery setting", async ({ page }) => {
  await assertGalleryMatrix(page, "tablet", contentGalleryUrl([], "tablet"), contentMatrixNames, contentMatrixStyles);
});

test("conversation skeletons survive every desktop gallery setting", async ({ page }) => {
  await assertGalleryMatrix(page, "desktop", builtPreviewUrl("/tests/browser/conversation-gallery.html"), conversationMatrixNames, conversationMatrixNames);
});

test("conversation skeletons survive every tablet gallery setting", async ({ page }) => {
  await assertGalleryMatrix(page, "tablet", builtPreviewUrl("/tests/browser/conversation-gallery.html?device=tablet"), conversationMatrixNames, conversationMatrixNames);
});

test("content controls use their host, show focus rings, preserve list markers, and apply chart tokens", async ({ page }) => {
  await page.goto(contentGalleryUrl([
    "DataTable · table", "Checklist · default", "Tabs · default", "List · default", "DataChart · bar",
  ]), { waitUntil: "domcontentloaded" });
  const table = page.frameLocator('iframe[title="DataTable · table"]');
  const tableButton = table.getByRole("button", { name: "Table" });
  await tableButton.focus();
  expect(await tableButton.evaluate((element) => getComputedStyle(element).boxShadow)).not.toBe("none");
  await page.keyboard.press("Tab");
  const chartButton = table.getByRole("button", { name: "Chart" });
  await expect(chartButton).toBeFocused();
  expect(await chartButton.evaluate((element) => getComputedStyle(element).boxShadow)).not.toBe("none");
  await chartButton.click();
  await expect(chartButton).toHaveAttribute("aria-pressed", "true");
  await expect(table.locator("svg")).toBeVisible();

  const checklist = page.frameLocator('iframe[title="Checklist · default"]');
  const checkbox = checklist.getByRole("checkbox").nth(1);
  await checklist.getByText("Share with team").click();
  await expect(checkbox).toHaveAttribute("aria-checked", "true");
  await checkbox.press("Space");
  await expect(checkbox).toHaveAttribute("aria-checked", "false");
  expect(await checkbox.evaluate((element) => getComputedStyle(element).boxShadow)).not.toBe("none");

  const tabs = page.frameLocator('iframe[title="Tabs · default"]');
  await tabs.getByRole("tab", { name: "Overview" }).focus();
  await tabs.getByRole("tab", { name: "Overview" }).press("End");
  await expect(tabs.getByRole("tab", { name: "Details" })).toHaveAttribute("aria-selected", "true");
  const listItem = page.frameLocator('iframe[title="List · default"]').locator("li").first();
  await expect(listItem).toHaveCSS("display", "list-item");
  await expect(listItem).toHaveCSS("list-style-type", "disc");

  const chart = page.frameLocator('iframe[title="DataChart · bar"]');
  await chart.locator(".recharts-bar-rectangle").first().hover();
  const tooltip = chart.locator(".recharts-tooltip-wrapper .recharts-default-tooltip");
  await expect(tooltip).toBeVisible();
  const style = await tooltip.evaluate((element) => ({ padding: element.getAttribute("style"), border: element.getAttribute("style") }));
  expect(style.padding).toContain("var(--space-3)");
  expect(style.border).toContain("var(--border-width)");
  await expect(chart.locator(".recharts-tooltip-cursor")).toHaveAttribute("stroke", "var(--border)");
  const fill = await chart.locator(".recharts-bar-rectangle path").first().evaluate((element) => ({ computed: getComputedStyle(element).fill, attr: element.getAttribute("fill") }));
  const series = await chart.locator("html").evaluate((element) => getComputedStyle(element).getPropertyValue("--chart-1").trim());
  const normalizedSeries = await chart.locator("html").evaluate((element, value) => {
    const probe = document.createElement("span");
    probe.style.color = value;
    element.append(probe);
    const color = getComputedStyle(probe).color;
    probe.remove();
    return color;
  }, series);
  expect(fill.attr).toBe("var(--color-value)");
  expect(fill.computed).toBe(normalizedSeries);
});

test("DataChart reads the live chart axis token when the host updates styles", async ({ page }) => {
  await page.goto(contentGalleryUrl(["DataChart · line"]));
  const frame = page.locator('iframe[title="DataChart · line"]');
  await expect(frame.contentFrame().locator(".recharts-dot").first()).toBeVisible();
  await page.evaluate(() => {
    const iframe = document.querySelector<HTMLIFrameElement>('iframe[title="DataChart · line"]')!;
    const root = iframe.contentDocument!.documentElement;
    root.style.setProperty("--chart-axis-width", "5rem");
    iframe.contentWindow!.postMessage({
      styles: root.style.cssText,
      texture: root.dataset.texture ?? "",
      look: root.dataset.look ?? "",
      mode: root.dataset.mode ?? "",
      density: root.dataset.density ?? "",
      textSize: root.dataset.textSize ?? "",
      deviceClass: root.dataset.deviceClass ?? "",
    }, location.origin);
  });
  await expect.poll(() => frame.contentFrame().locator(".recharts-dot").first().getAttribute("cx")).toBe("80");
});

test("rendered code, diff, stack trace and terminal text stay readable in every look and mode", async ({ page }) => {
  const titles = ["CodeBlock · code", "CodeBlock · diff", "CodeBlock · stack_trace", "CodeBlock · terminal", "DataChart · long_content"];
  await page.goto(contentGalleryUrl(titles), { waitUntil: "domcontentloaded" });
  const lineChart = page.frameLocator('iframe[title="DataChart · long_content"]');
  const ratio = (foreground: string, background: string) => {
    const luminance = (input: string) => {
      const rgb = input.match(/[\d.]+/g)?.slice(0, 3).map(Number);
      if (!rgb || rgb.length !== 3) return 0;
      const channels = rgb.map((channel) => { const value = channel / 255; return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4; });
      return 0.2126 * channels[0]! + 0.7152 * channels[1]! + 0.0722 * channels[2]!;
    };
    const a = luminance(foreground); const b = luminance(background);
    return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
  };
  for (const look of ["default", "focused", "notebook"]) {
    for (const mode of ["light", "dark"]) {
      await test.step(`${look}/${mode}`, async () => {
        if (mode === "light") await page.getByLabel("Look").selectOption(look);
        await page.getByLabel("Mode").selectOption(mode);
        const readPreviews = () => page.evaluate(({ titles, look, mode }) => {
          const frameDocuments = new Map([...document.querySelectorAll("iframe")].map((frame) => [frame.title, frame.contentDocument]));
          const previews = titles.map((title) => frameDocuments.get(title));
          const pending = titles.filter((_, index) => {
            const settings = previews[index]?.documentElement?.dataset;
            return settings?.look !== look || settings.mode !== mode;
          });
          if (pending.length) return { pending };

          const [code, diff, stack, terminal, chart] = previews.map((preview) => preview!);
          const blocks = [code, diff].map((preview) => preview.querySelector("pre code"));
          const syntax = blocks.map((block) => [...block?.querySelectorAll("span[class*='text-code-']") ?? []]);
          const visible = (element: Element | null) => {
            if (!element?.checkVisibility({ visibilityProperty: true })) return false;
            const { width, height } = element.getBoundingClientRect();
            return width > 0 && height > 0;
          };
          const stackButton = stack.querySelector("button");
          const stackText = stackButton?.querySelector("span.text-code-foreground");
          const terminalSpans = [...terminal.querySelectorAll("[role=region] pre span[class*='text-terminal-']")];
          const line = chart.querySelector(".recharts-line-curve");
          const dot = chart.querySelector(".recharts-dot");
          if (blocks.some((block) => !visible(block)) || syntax.some((spans) => !spans.length)) pending.push("code and diff syntax");
          if (!stackButton || !stackText) pending.push("stack trace");
          if (!terminalSpans.length) pending.push("terminal text");
          if (!line || !visible(dot)) pending.push("chart line and dot");
          if (pending.length) return { pending };

          const surfaceColors = new Map<Element, string>();
          const colors = (element: Element, surface: Element) => {
            let background = surfaceColors.get(surface);
            if (background === undefined) {
              background = getComputedStyle(surface).backgroundColor;
              surfaceColors.set(surface, background);
            }
            return { color: getComputedStyle(element).color, background };
          };
          const style = getComputedStyle(chart.documentElement);
          const rem = Number.parseFloat(style.fontSize);
          const traceControls = stackButton!.getAttribute("aria-controls");
          return {
            syntaxColors: syntax.map((spans) => spans.filter((span) => span.textContent?.trim()).map((span) => colors(span, span.closest("pre")!))),
            diffText: blocks[1]!.textContent,
            diffLineColors: [...blocks[1]!.querySelectorAll(":scope > span.block")]
              .filter((line) => line.textContent?.includes("const old") || line.textContent?.includes("const current"))
              .map((line) => getComputedStyle(line.querySelector("span")!).color),
            stackColors: colors(stackText!, stackButton!),
            traceControls,
            traceContentAttached: !!traceControls && !!stack.getElementById(traceControls),
            terminalText: terminalSpans.map((span) => ({
              role: span.className,
              ...colors(span, span.closest("[role=region]")!),
            })),
            lineStroke: line!.getAttribute("stroke"),
            lineWidth: line!.getAttribute("stroke-width"),
            dotStroke: dot!.getAttribute("stroke"),
            dotFill: dot!.getAttribute("fill"),
            dotX: Number(dot!.getAttribute("cx")),
            dotRadius: Number(dot!.getAttribute("r")),
            axisWidth: Number.parseFloat(style.getPropertyValue("--chart-axis-width")) * rem,
            baseRadius: Number.parseFloat(style.getPropertyValue("--space-2")) * rem,
            activeRadius: Number.parseFloat(style.getPropertyValue("--space-3")) * rem,
          };
        }, { titles, look, mode });

        let preview: Awaited<ReturnType<typeof readPreviews>> | undefined;
        await expect.poll(async () => {
          preview = await readPreviews();
          return preview.pending ?? [];
        }, { message: `Previews apply ${look}/${mode} and render their content` }).toEqual([]);
        if (!preview || preview.pending) throw new Error(`Previews could not be read for ${look}/${mode}`);

        expect(preview.diffText).toContain("const old");
        expect(preview.diffText).toContain("const current");
        expect(preview.diffLineColors).toHaveLength(2);
        expect(preview.diffLineColors[0]).not.toBe(preview.diffLineColors[1]);
        for (const [index, colors] of preview.syntaxColors.entries()) {
          const state = index === 0 ? "code" : "diff";
          expect(colors.length, `${look}/${mode}/${state} rendered syntax`).toBeGreaterThan(0);
          for (const { color, background } of colors) expect(ratio(color, background), `${look}/${mode}/${state}: ${color} on ${background}`).toBeGreaterThanOrEqual(4.5);
        }
        const { stackColors, traceControls, traceContentAttached, terminalText } = preview;
        expect(ratio(stackColors.color, stackColors.background), `${look}/${mode}/stack trace`).toBeGreaterThanOrEqual(4.5);
        expect(traceControls).toBeTruthy();
        expect(traceContentAttached).toBe(true);
        expect(terminalText.map(({ role }) => role)).toEqual(expect.arrayContaining(["text-terminal-success", "text-terminal-warning", "text-terminal-error", "text-terminal-info"]));
        for (const { color, background } of terminalText) expect(ratio(color, background), `${look}/${mode}/terminal`).toBeGreaterThanOrEqual(4.5);

        expect(preview.lineStroke, "chart line stroke").toBe("var(--color-value)");
        expect(preview.lineWidth, "chart line stroke width").toBe("1");
        expect(preview.dotStroke, "chart dot stroke").toBe("var(--color-value)");
        expect(preview.dotFill, "chart dot fill").toBe("var(--color-value)");
        expect(preview.dotX).toBe(preview.axisWidth);
        expect(preview.dotRadius).toBe(preview.baseRadius);

        await lineChart.locator(".recharts-dot").nth(1).hover();
        await expect.poll(() => lineChart.locator("html").evaluate((html) => {
          const dot = html.querySelector(".recharts-active-dot circle");
          return {
            fill: dot?.getAttribute("fill"),
            stroke: dot?.getAttribute("stroke"),
            radius: Number(dot?.getAttribute("r")),
            cursorStroke: html.querySelector(".recharts-tooltip-cursor")?.getAttribute("stroke"),
          };
        })).toEqual({ fill: "var(--color-value)", stroke: "var(--foreground)", radius: preview.activeRadius, cursorStroke: "var(--border)" });
      });
    }
  }
  const stackHeader = page.frameLocator('iframe[title="CodeBlock · stack_trace"]').locator("button");
  await stackHeader.press("Enter");
  expect(await stackHeader.evaluate((element) => getComputedStyle(element).outlineStyle)).not.toBe("none");
});

test("long terminal logs stay inside the token-bounded scroll region", async ({ page }) => {
  await page.goto(contentGalleryUrl(["CodeBlock · terminal_long"]));
  const frame = page.frameLocator('iframe[title="CodeBlock · terminal_long"]');
  const content = frame.getByRole("region", { name: "Terminal output" }).locator('[tabindex="0"]');
  await expect(content).toContainText("Info: log line 200");
  await expect.poll(() => content.evaluate((element) => ({ maxHeight: getComputedStyle(element).maxHeight, overflowY: getComputedStyle(element).overflowY, scrollHeight: element.scrollHeight, clientHeight: element.clientHeight }))).toMatchObject({ maxHeight: "640px", overflowY: "auto" });
  expect(await content.evaluate((element) => element.scrollHeight > element.clientHeight)).toBe(true);
});
