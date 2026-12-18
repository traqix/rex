import { Suspense, lazy } from "react";

import { Skeleton } from "../ui/Feedback";
import type { ToolsPoint, TurnsPoint } from "../ds/Chart";

/// Graficos carregados SOB DEMANDA.
///
/// `recharts` e' o maior pedaco do bundle (o chunk dele passa de 800 kB) e so a
/// aba de metricas desenha grafico. Carrega-lo por `import()` tira esse peso do
/// primeiro paint da janela: a thread e a sidebar aparecem sem esperar por ele.
///
/// O import de `type` acima e' apagado na compilacao — nao puxa o chunk. A
/// pagina de design-system continua importando `ds/Chart` direto (ela e' o
/// catalogo e pode pagar o custo).
const Area = lazy(() => import("../ds/Chart").then((m) => ({ default: m.TurnsArea })));
const Bar = lazy(() => import("../ds/Chart").then((m) => ({ default: m.ToolsBar })));

/// Mesmo espaco do grafico durante o carregamento (sem pulo de layout).
function ChartFallback() {
  return <Skeleton width="100%" height={210} />;
}

export function TurnsArea({ data }: { data: TurnsPoint[] }) {
  return (
    <Suspense fallback={<ChartFallback />}>
      <Area data={data} />
    </Suspense>
  );
}

export function ToolsBar({ data }: { data: ToolsPoint[] }) {
  return (
    <Suspense fallback={<ChartFallback />}>
      <Bar data={data} />
    </Suspense>
  );
}
