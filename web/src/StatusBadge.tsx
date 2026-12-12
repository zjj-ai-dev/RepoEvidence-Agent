import { statusLabel } from "./events";

export function StatusBadge({ value }: { value: string }) {
  return <span className={`status-badge status-badge--${value}`}>{statusLabel(value)}</span>;
}
