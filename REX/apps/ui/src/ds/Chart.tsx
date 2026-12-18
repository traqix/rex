import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import type { CSSProperties } from "react";

/// Graficos do produto. Recharts e o unico motor: cores vem dos tokens via CSS,
/// entao o mesmo grafico serve nos dois temas sem recalculo.
const tooltipStyle: CSSProperties = {
  background: "var(--surface-2)",
  border: "1px solid var(--line-strong)",
  borderRadius: "10px",
  color: "var(--text)",
  fontSize: 12,
  boxShadow: "var(--shadow-2)",
};

export interface TurnsPoint {
  turn: number;
  tokens: number;
}

export interface ToolsPoint {
  tool: string;
  calls: number;
}

export function TurnsArea({ data }: { data: TurnsPoint[] }) {
  return (
    <div className="chart">
      <ResponsiveContainer width="100%" height="100%">
        <AreaChart data={data} margin={{ top: 8, right: 8, bottom: 0, left: -18 }}>
          <defs>
            <linearGradient id="rexArea" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor="var(--accent)" stopOpacity={0.42} />
              <stop offset="100%" stopColor="var(--accent)" stopOpacity={0.02} />
            </linearGradient>
          </defs>
          <CartesianGrid vertical={false} strokeDasharray="3 3" />
          <XAxis dataKey="turn" tick={{ fontSize: 11 }} axisLine={false} tickLine={false} />
          <YAxis tick={{ fontSize: 11 }} axisLine={false} tickLine={false} width={44} />
          <Tooltip contentStyle={tooltipStyle} cursor={{ stroke: "var(--line-strong)" }} />
          <Area
            type="monotone"
            dataKey="tokens"
            stroke="var(--accent)"
            strokeWidth={2}
            fill="url(#rexArea)"
          />
        </AreaChart>
      </ResponsiveContainer>
    </div>
  );
}

export function ToolsBar({ data }: { data: ToolsPoint[] }) {
  return (
    <div className="chart">
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={data} margin={{ top: 8, right: 8, bottom: 0, left: -18 }}>
          <CartesianGrid vertical={false} strokeDasharray="3 3" />
          <XAxis dataKey="tool" tick={{ fontSize: 11 }} axisLine={false} tickLine={false} />
          <YAxis tick={{ fontSize: 11 }} axisLine={false} tickLine={false} width={44} />
          <Tooltip contentStyle={tooltipStyle} cursor={{ fill: "var(--surface-2)" }} />
          <Bar dataKey="calls" fill="var(--accent)" radius={[4, 4, 0, 0]} maxBarSize={38} />
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}
