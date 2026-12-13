import type { ReactNode } from "react";

export type IconName =
  | "branch" | "repo" | "github" | "commit" | "link" | "file" | "code" | "search"
  | "layers" | "clock" | "check" | "warning" | "x" | "play" | "stop"
  | "download" | "copy" | "history" | "chevron" | "shield" | "list" | "terminal" | "plus";

const drawings: Record<IconName, ReactNode> = {
  branch: <><circle cx="6" cy="3" r="2" /><circle cx="6" cy="21" r="2" /><circle cx="18" cy="6" r="2" /><path d="M6 5v14M18 8a6 6 0 0 1-6 6H6" /></>,
  repo: <><path d="M4 5.5 12 2l8 3.5L12 9 4 5.5Zm0 5L12 14l8-3.5M4 15.5 12 19l8-3.5" /><path d="M4 5.5v10L12 19l8-3.5v-10" /></>,
  github: <path fill="currentColor" stroke="none" d="M12 2.2a9.8 9.8 0 0 0-3.1 19.1c.5.1.7-.2.7-.5v-1.8c-2.8.6-3.4-1.2-3.4-1.2-.4-1.1-1.1-1.4-1.1-1.4-.9-.6.1-.6.1-.6 1 .1 1.5 1 1.5 1 .9 1.5 2.3 1.1 2.9.8.1-.6.4-1.1.6-1.3-2.2-.3-4.6-1.1-4.6-4.9 0-1.1.4-2 1-2.7-.1-.3-.4-1.3.1-2.7 0 0 .8-.3 2.7 1a9.4 9.4 0 0 1 5 0c1.9-1.3 2.7-1 2.7-1 .5 1.4.2 2.4.1 2.7.6.7 1 1.6 1 2.7 0 3.8-2.3 4.6-4.6 4.9.4.3.7.9.7 1.8v2.7c0 .3.2.6.7.5A9.8 9.8 0 0 0 12 2.2Z" />,
  commit: <><circle cx="12" cy="12" r="4" /><path d="M1 12h7m8 0h7" /></>,
  link: <><path d="M10 13a5 5 0 0 0 7.5.5l3-3a5 5 0 0 0-7-7l-2 2M14 11a5 5 0 0 0-7.5-.5l-3 3a5 5 0 0 0 7 7l2-2" /></>,
  file: <><path d="M5 2h9l5 5v15H5zM14 2v5h5M8 12h8M8 16h8" /></>,
  code: <><path d="m8 8-4 4 4 4m8-8 4 4-4 4m-3-11-2 14" /></>,
  search: <><circle cx="11" cy="11" r="7" /><path d="m16 16 5 5" /></>,
  layers: <><path d="m12 2 9 5-9 5-9-5 9-5Zm-9 10 9 5 9-5M3 17l9 5 9-5" /></>,
  clock: <><circle cx="12" cy="12" r="9" /><path d="M12 7v5l3 2" /></>,
  check: <><circle cx="12" cy="12" r="9" /><path d="m8 12 3 3 5-6" /></>,
  warning: <><path d="m12 3 10 18H2L12 3Zm0 6v5m0 3h.01" /></>,
  x: <><circle cx="12" cy="12" r="9" /><path d="m9 9 6 6m0-6-6 6" /></>,
  play: <path d="m7 4 13 8-13 8V4Z" />,
  stop: <><circle cx="12" cy="12" r="9" /><path d="M9 9h6v6H9z" /></>,
  download: <><path d="M12 3v12m-4-4 4 4 4-4M4 17v4h16v-4" /></>,
  copy: <><rect x="8" y="8" width="12" height="12" rx="2" /><path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2" /></>,
  history: <><path d="M3 12a9 9 0 1 0 3-7M3 4v5h5" /><path d="M12 7v5l4 2" /></>,
  chevron: <path d="m6 9 6 6 6-6" />,
  shield: <><path d="m12 2 8 3v6c0 5-3 8-8 11-5-3-8-6-8-11V5l8-3Z" /><path d="m9 12 2 2 4-4" /></>,
  list: <><path d="M9 6h12M9 12h12M9 18h12M3 6h2M3 12h2M3 18h2" /></>,
  terminal: <><rect x="2" y="3" width="20" height="18" rx="2" /><path d="m6 8 4 4-4 4m7 0h5" /></>,
  plus: <path d="M12 5v14M5 12h14" />,
};

export function Icon({ name, size = 18, className = "" }: { name: IconName; size?: number; className?: string }) {
  return <svg className={className} width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{drawings[name]}</svg>;
}
