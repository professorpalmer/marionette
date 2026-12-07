import { useLayoutEffect, type RefObject } from "react";

/** A textarea as high as its text. The class of the textarea gives the maximum height. */
export function useAutoHeight(ref: RefObject<HTMLTextAreaElement | null>, value: string) {
  useLayoutEffect(() => {
    const field = ref.current;
    if (!field) return;
    field.style.height = "auto";
    if (field.scrollHeight > 0) field.style.height = `${field.scrollHeight}px`;
  }, [ref, value]);
}
