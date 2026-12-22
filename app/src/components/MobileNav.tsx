import { useEffect, useState, type ReactNode } from "react";
import { Icon, type IconName } from "./Icon";

// Navegación del móvil: barra fija abajo con lo que más se mira y «Más» con el resto. Solo se ve en pantallas
// estrechas (styles.css); en el ordenador sigue la barra lateral de siempre.

interface Item {
  id: string;
  group: string;
  label: string;
  icon: IconName;
}

const PRINCIPALES = ["panel", "posiciones", "porque", "noticias"];

export function MobileNav({
  items,
  current,
  onSelect,
  openPositions,
  status,
}: {
  items: readonly Item[];
  current: string;
  onSelect: (id: string) => void;
  openPositions: number;
  status: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);

  const go = (id: string) => {
    setOpen(false);
    onSelect(id);
  };
  const main = PRINCIPALES.flatMap((id) => items.filter((x) => x.id === id));
  const groups = [...new Set(items.map((x) => x.group))];

  return (
    <div className="mobile-nav">
      {open ? (
        <div className="mobile-sheet-back" onClick={() => setOpen(false)}>
          <div className="mobile-sheet" role="dialog" aria-label="Todas las secciones" onClick={(e) => e.stopPropagation()}>
            {status}
            {groups.map((g) => (
              <section key={g}>
                <h2>{g}</h2>
                <div className="mobile-sheet-grid">
                  {items.filter((x) => x.group === g).map((x) => (
                    <button key={x.id} aria-current={x.id === current ? "page" : undefined} onClick={() => go(x.id)}>
                      <Icon name={x.icon} size={20} />
                      {x.label}
                    </button>
                  ))}
                </div>
              </section>
            ))}
          </div>
        </div>
      ) : null}
      <nav className="mobile-tabs" aria-label="Navegación principal">
        {main.map((x) => (
          <button key={x.id} aria-current={!open && x.id === current ? "page" : undefined} onClick={() => go(x.id)}>
            <Icon name={x.icon} size={21} />
            {x.label}
            {x.id === "posiciones" && openPositions > 0 ? <span className="mobile-badge">{openPositions}</span> : null}
          </button>
        ))}
        <button
          aria-expanded={open}
          aria-current={open || !PRINCIPALES.includes(current) ? "page" : undefined}
          onClick={() => setOpen((v) => !v)}
        >
          <Icon name="table" size={21} />
          Más
        </button>
      </nav>
    </div>
  );
}
