const BAYER = [
  [0, 8, 2, 10],
  [12, 4, 14, 6],
  [3, 11, 1, 9],
  [15, 7, 13, 5],
];
const canvas = document.querySelector(".dither-canvas");
const hero = document.querySelector(".hero-copy");
const context = canvas.getContext("2d");
const theme = globalThis.matchMedia("(prefers-color-scheme: dark)");
const reducedMotion = globalThis.matchMedia("(prefers-reduced-motion: reduce)");
let pixels = null;
let safeZone = null;
let animationFrame = 0;
let lastFrame = 0;
let elapsed = 0;
let isVisible = true;

function drawDither() {
  if (!pixels) {
    return;
  }

  const { data, height, width } = pixels;
  const phase = elapsed * 0.36;
  let opacity = 0.88;

  if (theme.matches) {
    opacity = 0.5;
  }

  for (let column = 0; column < width; column += 2) {
    const x = column / width;
    const crest =
      0.2 +
      0.17 * Math.sin(x * Math.PI * 2 - phase - 0.6) +
      0.065 * Math.sin(x * Math.PI * 4 + phase * 0.7);
    const secondCrest = 0.4 + 0.16 * Math.sin(x * Math.PI * 2 + phase * 0.6 + 0.4);
    const thickness = 0.15 + 0.055 * Math.sin(x * Math.PI * 2 + phase * 0.45);

    for (let row = 0; row < height; row += 2) {
      const y = row / height;
      const wave = Math.exp(-(((y - crest) / thickness) ** 2));
      const secondWave = Math.exp(-(((y - secondCrest) / 0.09) ** 2));
      const fade = Math.max(0, 1 - y / 0.9);
      const density = (wave * 0.62 + secondWave * 0.2) * fade * safeZone[row * width + column];
      const threshold = (BAYER[(row / 2) % 4][(column / 2) % 4] + 0.5) / 16;
      const coverage = Math.max(0, Math.min(1, (density - threshold) / 0.045 + 0.5));
      const smoothCoverage = coverage * coverage * (3 - 2 * coverage);

      data[(row * width + column) * 4 + 3] = Math.round(255 * opacity * smoothCoverage);
    }
  }

  context.putImageData(pixels, 0, 0);
}

function paintColors() {
  if (!pixels) {
    return;
  }

  const { data, height, width } = pixels;
  // Steeper ruby -> marigold split so the two ends stay distinct in both light and dark modes.
  const [r0, g0, b0, r1, g1, b1] = theme.matches
    ? [196, 34, 68, 236, 158, 18]
    : [168, 18, 52, 224, 140, 0];

  for (let column = 0; column < width; column += 2) {
    const t = Math.max(0, Math.min(1, (column / width - 0.25) / 0.5));
    const mix = t * t * (3 - 2 * t);
    const red = Math.round(r0 + (r1 - r0) * mix);
    const green = Math.round(g0 + (g1 - g0) * mix);
    const blue = Math.round(b0 + (b1 - b0) * mix);

    for (let row = 0; row < height; row += 2) {
      const offset = (row * width + column) * 4;

      data[offset] = red;
      data[offset + 1] = green;
      data[offset + 2] = blue;
    }
  }
}

function resizeDither() {
  canvas.width = Math.ceil(canvas.clientWidth / 2);
  canvas.height = Math.ceil(canvas.clientHeight / 2);
  pixels = context.createImageData(canvas.width, canvas.height);
  safeZone = new Float32Array(pixels.width * pixels.height);
  const canvasBounds = canvas.getBoundingClientRect();
  const heroBounds = hero?.getBoundingClientRect();

  for (let column = 0; column < pixels.width; column += 2) {
    const x = column / pixels.width;

    for (let row = 0; row < pixels.height; row += 2) {
      let density = 1;

      if (heroBounds?.width && heroBounds.height) {
        const screenX = canvasBounds.left + x * canvasBounds.width;
        const screenY = canvasBounds.top + (row / pixels.height) * canvasBounds.height;
        const dx = (screenX - heroBounds.left - heroBounds.width / 2) / (heroBounds.width / 2 + 32);
        const dy =
          (screenY - heroBounds.top - heroBounds.height / 2) / (heroBounds.height / 2 + 24);
        const edge = Math.max(0, Math.min(1, (Math.hypot(dx, dy) - 0.65) / 0.8));

        density = edge * edge * (3 - 2 * edge);
      }

      safeZone[row * pixels.width + column] = density;
    }
  }

  paintColors();
  drawDither();
}

function animate(timestamp) {
  if (!lastFrame) {
    lastFrame = timestamp;
  }

  if (timestamp - lastFrame >= 1000 / 24) {
    elapsed += (timestamp - lastFrame) / 1000;
    lastFrame = timestamp;
    drawDither();
  }

  animationFrame = globalThis.requestAnimationFrame(animate);
}

function syncMotion() {
  globalThis.cancelAnimationFrame(animationFrame);
  lastFrame = 0;
  if (document.hidden || !isVisible) {
    return;
  }

  drawDither();
  if (!reducedMotion.matches) {
    animationFrame = globalThis.requestAnimationFrame(animate);
  }
}

const resizeObserver = new ResizeObserver(resizeDither);

resizeObserver.observe(canvas);
if (hero) {
  resizeObserver.observe(hero);
}

const visibilityObserver = new IntersectionObserver(([entry]) => {
  isVisible = entry.isIntersecting;
  syncMotion();
});

visibilityObserver.observe(canvas);

function syncTheme() {
  paintColors();
  drawDither();
}

theme.addEventListener("change", syncTheme);
reducedMotion.addEventListener("change", syncMotion);
document.addEventListener("visibilitychange", syncMotion);
syncMotion();
