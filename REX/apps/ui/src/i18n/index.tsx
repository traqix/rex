import i18next from "i18next";
import { I18nextProvider, initReactI18next } from "react-i18next";
import type { ReactNode } from "react";

import { enUS } from "./locales/en-US";
import { ptBR } from "./locales/pt-BR";
import { esES } from "./locales/es-ES";

/// Idioma DEFAULT do app. pt-BR e es-ES sao traducao; chave faltando cai aqui.
export const DEFAULT_LOCALE = "en-US" as const;

export type LocaleCode = "en-US" | "pt-BR" | "es-ES";

export interface LocaleInfo {
  code: LocaleCode;
  label: string;
  short: string;
}

export const LOCALES: readonly LocaleInfo[] = [
  { code: "en-US", label: "English (US)", short: "EN" },
  { code: "pt-BR", label: "Português (Brasil)", short: "PT" },
  { code: "es-ES", label: "Español (España)", short: "ES" },
] as const;

const STORAGE_KEY = "rex-locale";

function isSupported(code: unknown): code is LocaleCode {
  return LOCALES.some((l) => l.code === code);
}

function savedLocale(): LocaleCode {
  try {
    const saved = localStorage.getItem(STORAGE_KEY);
    return isSupported(saved) ? saved : DEFAULT_LOCALE;
  } catch {
    return DEFAULT_LOCALE;
  }
}

if (!i18next.isInitialized) {
  void i18next.use(initReactI18next).init({
    resources: {
      "en-US": { common: enUS },
      "pt-BR": { common: ptBR },
      "es-ES": { common: esES },
    },
    lng: savedLocale(),
    fallbackLng: DEFAULT_LOCALE,
    supportedLngs: LOCALES.map((l) => l.code),
    defaultNS: "common",
    ns: ["common"],
    interpolation: { escapeValue: false },
    returnNull: false,
  });

  // `lang` do documento acompanha o idioma (leitor de tela e hifenizacao).
  const syncLang = (lng: string) => {
    document.documentElement.lang = lng;
  };
  syncLang(i18next.language);
  i18next.on("languageChanged", syncLang);
}

/// Troca o idioma e persiste. Id fora da lista e ignorado.
export function setLocale(code: string): void {
  if (!isSupported(code)) return;
  void i18next.changeLanguage(code);
  try {
    localStorage.setItem(STORAGE_KEY, code);
  } catch {
    /* sem localStorage: o idioma vale so para esta sessao */
  }
}

export function I18nProvider({ children }: { children?: ReactNode }) {
  return <I18nextProvider i18n={i18next}>{children}</I18nextProvider>;
}
