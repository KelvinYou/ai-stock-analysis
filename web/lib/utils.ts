import { clsx, type ClassValue } from "clsx";
import { extendTailwindMerge } from "tailwind-merge";

// `text-mini` and `text-micro` are custom font sizes (tailwind.config.ts). Without
// registering them, tailwind-merge reads them as text colours and drops them
// whenever a real colour such as `text-graphite` follows in the same `cn()` call,
// so the element silently falls back to the inherited size.
const twMerge = extendTailwindMerge({
  extend: {
    classGroups: {
      "font-size": [{ text: ["mini", "micro"] }],
    },
  },
});

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}
