import i18next from "i18next";
import { I18nextProvider, initReactI18next } from "react-i18next";

import { enUS } from "./locales/en-US.js";
import { ptBR } from "./locales/pt-BR.js";
import { esES } from "./locales/es-ES.js";

/// Idioma DEFAULT do app. pt-BR e es-ES sao traducao; chave faltando cai aqui.
export const DEFAULT_LOCALE = "en-US";

export const LOCALES = [
  { code: "en-US", label: "English (US)", short: "EN" },
  { code: "pt-BR", label: "Português (Brasil)", short: "PT" },
  { code: "es-ES", label: "Español (España)", short: "ES" },
];

const STORAGE_KEY = "rex-locale";

function isSupported(code) {
  return LOCALES.some((l) => l.code === code);
}

function savedLocale() {
  try {
    const saved = localStorage.getItem(STORAGE_KEY);
    return isSupported(saved) ? saved : DEFAULT_LOCALE;
  } catch (e) {
    return DEFAULT_LOCALE;
  }
}

if (!i18next.isInitialized) {
  i18next.use(initReactI18next).init({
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
  const syncLang = (lng) => {
    document.documentElement.lang = lng;
  };
  syncLang(i18next.language);
  i18next.on("languageChanged", syncLang);
}

/// Troca o idioma e persiste. Id fora da lista e ignorado.
export function setLocale(code) {
  if (!isSupported(code)) return;
  i18next.changeLanguage(code);
  try {
    localStorage.setItem(STORAGE_KEY, code);
  } catch (e) {
    /* sem localStorage: o idioma vale so para esta sessao */
  }
}

export function I18nProvider({ children }) {
  return <I18nextProvider i18n={i18next}>{children}</I18nextProvider>;
}
