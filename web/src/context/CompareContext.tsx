"use client";

import { createContext, useContext, useMemo, useState } from "react";

type CompareContextValue = {
  ids: number[];
  toggle: (id: number) => void;
  remove: (id: number) => void;
};

const CompareContext = createContext<CompareContextValue | null>(null);

export function CompareProvider({ children }: { children: React.ReactNode }) {
  const [ids, setIds] = useState<number[]>([]);
  const value = useMemo(
    () => ({
      ids,
      toggle(id: number) {
        setIds((current) =>
          current.includes(id) ? current.filter((value) => value !== id) : [...current, id],
        );
      },
      remove(id: number) {
        setIds((current) => current.filter((value) => value !== id));
      },
    }),
    [ids],
  );
  return <CompareContext.Provider value={value}>{children}</CompareContext.Provider>;
}

export function useCompare(): CompareContextValue {
  const context = useContext(CompareContext);
  if (!context) throw new Error("useCompare must be used within CompareProvider");
  return context;
}
