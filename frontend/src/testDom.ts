import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach } from "vitest";

// Minimal React DOM harness on the existing jsdom + react-dom setup (no extra test dependency).
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let mounted: { root: Root; container: HTMLElement }[] = [];
afterEach(() => {
  for (const { root, container } of mounted) { act(() => root.unmount()); container.remove(); }
  mounted = [];
});

export function render(node: ReactNode): HTMLElement {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  mounted.push({ root, container });
  act(() => root.render(node));
  return container;
}

/** Let pending promises (and the state updates they trigger) settle. */
export async function settle(): Promise<void> {
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
}

/** Type into a React-controlled input/textarea, or pick an option in a select. */
export function change(element: HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement, value: string): void {
  const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(element), "value")?.set;
  act(() => {
    setter?.call(element, value);
    element.dispatchEvent(new Event(element instanceof HTMLSelectElement ? "change" : "input", { bubbles: true }));
  });
}

export function click(element: Element): void {
  act(() => { element.dispatchEvent(new MouseEvent("click", { bubbles: true })); });
}

export function byLabel<T extends Element>(container: HTMLElement, text: string): T {
  const label = [...container.querySelectorAll("label")].find(item => item.textContent?.startsWith(text));
  const control = label?.querySelector("input, select, textarea");
  if (!control) throw new Error(`No control labelled "${text}"`);
  return control as unknown as T;
}
