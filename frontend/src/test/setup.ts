import "@testing-library/jest-dom/vitest";

// jsdom has no canvas backend; the components skip drawing when getContext returns null.
// Pixel output is covered by the Playwright browser tests (e2e/).
HTMLCanvasElement.prototype.getContext = (() => null) as typeof HTMLCanvasElement.prototype.getContext;
