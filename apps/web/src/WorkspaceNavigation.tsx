import { useEffect, useState, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router";

export type WorkspaceNavigationItem = {
  key: string;
  label: string;
  description: string;
  children: ReactNode;
};

export function WorkspaceNavigation({ items }: { items: WorkspaceNavigationItem[] }) {
  const [searchParams] = useSearchParams();
  const current = items.find((item) => item.key === searchParams.get("view")) ?? items[0];
  const currentKey = current?.key;
  const [visited, setVisited] = useState<Set<string>>(
    () => new Set(currentKey === undefined ? [] : [currentKey]),
  );

  useEffect(() => {
    if (currentKey !== undefined)
      setVisited((previous) =>
        previous.has(currentKey) ? previous : new Set([...previous, currentKey]),
      );
  }, [currentKey]);

  return (
    <div className="workspace-layout">
      <nav className="workspace-nav" aria-label="工作区导航">
        <ul>
          {items.map((item) => {
            const next = new URLSearchParams(searchParams);
            next.set("view", item.key);
            return (
              <li key={item.key}>
                <Link
                  to={{ search: `?${next.toString()}` }}
                  aria-current={item.key === currentKey ? "page" : undefined}
                >
                  {item.label}
                </Link>
              </li>
            );
          })}
        </ul>
      </nav>
      <div className="workspace-main">
        {current ? (
          <header>
            <h1>{current.label}</h1>
            <p>{current.description}</p>
          </header>
        ) : null}
        {items
          .filter((item) => item.key === currentKey || visited.has(item.key))
          .map((item) => {
            const hidden = item.key !== currentKey;
            return (
              <section
                key={item.key}
                className="workspace-area"
                aria-label={item.label}
                hidden={hidden}
                inert={hidden}
                aria-hidden={hidden}
              >
                {item.children}
              </section>
            );
          })}
      </div>
    </div>
  );
}
