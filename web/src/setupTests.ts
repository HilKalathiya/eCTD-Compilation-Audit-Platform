// Test setup: adds the extra "expect(...).toBeInTheDocument()" checks, cleans the page after each test, and fills the few browser functions the fake browser (jsdom) lacks and the editor needs.
import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach } from "vitest";

const emptyRect = { x: 0, y: 0, width: 0, height: 0, top: 0, left: 0, right: 0, bottom: 0, toJSON: () => ({}) };
const emptyRects = Object.assign([], { item: () => null });
if (!Range.prototype.getBoundingClientRect) Range.prototype.getBoundingClientRect = () => emptyRect as DOMRect;
if (!Range.prototype.getClientRects) Range.prototype.getClientRects = () => emptyRects as unknown as DOMRectList;
if (!Element.prototype.getClientRects) Element.prototype.getClientRects = () => emptyRects as unknown as DOMRectList;
if (!document.elementFromPoint) document.elementFromPoint = () => null;

afterEach(() => {
  cleanup();
});
