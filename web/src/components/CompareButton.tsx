"use client";

import { useCompare } from "@/context/CompareContext";

export function CompareButton({ id }: { id: number }) {
  const { ids, toggle } = useCompare();
  const selected = ids.includes(id);
  return (
    <button
      aria-pressed={selected}
      className="button button-outline button-small"
      onClick={() => toggle(id)}
      type="button"
    >
      {selected ? "Remove from compare" : "Add to compare"}
    </button>
  );
}
