import { useTranslation } from "react-i18next";

import { useFlags } from "./flags";
import { Button } from "../ui/Button";
import { Switch } from "../ui/Field";

/// Painel de CANARIO dentro do diagnostico.
///
/// Cada recurso novo do front entra atras de uma flag (ver `flags.ts`). Aqui se
/// vê o valor resolvido e a ORIGEM da decisao (url / override / rollout), e se
/// liga/desliga na hora — sem rebuild, sem reiniciar a janela.
export function CanaryPanel() {
  const { t } = useTranslation();
  const flags = useFlags();

  return (
    <section className="canary" aria-label={t("app.canary.title")}>
      <div className="canary__head">
        <div>
          <div className="canary__title">{t("app.canary.title")}</div>
          <div className="canary__meta">
            {t("app.canary.subtitle", { device: flags.deviceId })}
          </div>
        </div>
        <Button variant="ghost" size="sm" icon="refresh" onClick={flags.clear}>
          {t("app.canary.clear")}
        </Button>
      </div>

      <ul className="canary__list">
        {flags.list.map((row) => (
          <li key={row.def.id} className="canary__row" data-on={row.on ? "true" : undefined}>
            <span className="canary__text">
              <span className="canary__label">
                {t(`app.canary.flag.${row.def.id}`, { defaultValue: row.def.id })}
              </span>
              <code className="canary__id">
                {row.def.id} · {row.def.rollout}% · v{row.def.since}
              </code>
              <span className="canary__meta">
                {t(`app.canary.source.${row.source}`, { defaultValue: row.source })}
              </span>
            </span>
            <Switch
              checked={row.on}
              title={t("app.canary.toggle", { flag: row.def.id })}
              onChange={(value) => flags.set(row.def.id, value)}
            />
          </li>
        ))}
      </ul>
    </section>
  );
}
