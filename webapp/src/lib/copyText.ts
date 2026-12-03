import { showToast } from "./harnessToast";

/** Copy text. `onCopied` runs only after the clipboard has the text. */
export function copyText(text: string, onCopied: () => void): void {
  const failed = () => showToast("Could not copy. Click the window, then try again.");
  try {
    void Promise.resolve(navigator.clipboard.writeText(text)).then(onCopied, failed);
  } catch {
    failed();
  }
}
