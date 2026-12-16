"use client";

import dynamic from "next/dynamic";

// Agentation: click an element in the running app, leave a note, and the note
// reaches the coding agent through the local agentation MCP server (port 4747).
// Dev only — the NODE_ENV check is inlined at build time, so production builds
// never load the package (it is a devDependency).
const Agentation =
  process.env.NODE_ENV === "development"
    ? dynamic(() => import("agentation").then((m) => m.Agentation), { ssr: false })
    : null;

export function DevAnnotations() {
  if (!Agentation) return null;
  return <Agentation endpoint="http://localhost:4747" />;
}
