import pandas as pd
import yfinance as yf

from bot_avisos import (
    ARCHIVO_UNIVERSO,
    MIN_ADR_PCT,
    MIN_VOLUMEN_MEDIO,
    calcular_senales,
    cargar_universo,
)

VELAS_A_REVISAR = 10


def ejecutar_diagnostico() -> None:
    tickers = cargar_universo(ARCHIVO_UNIVERSO)
    print(f"Diagnóstico en {len(tickers)} activos | Últimas {VELAS_A_REVISAR} velas cerradas")
    print(f"Filtros actuales: VOL_MED20 >= {MIN_VOLUMEN_MEDIO:,} | ADR14_PCT >= {MIN_ADR_PCT}%\n")

    hallazgos = []
    sin_datos = 0
    filtrados_liquidez_adr = 0

    for ticker in tickers:
        try:
            df = yf.download(ticker, period="2y", interval="1d", progress=False, auto_adjust=False)
            if df is None or df.empty or len(df) < 210:
                sin_datos += 1
                continue

            if isinstance(df.columns, pd.MultiIndex):
                df.columns = df.columns.get_level_values(0)

            df = df[["Open", "High", "Low", "Close", "Volume"]].dropna()
            if len(df) < 210:
                sin_datos += 1
                continue

            calc = calcular_senales(df)
            ventana = calc.iloc[-VELAS_A_REVISAR:]

            for idx, fila in ventana.iterrows():
                if fila["VOL_MED20"] < MIN_VOLUMEN_MEDIO or fila["ADR14_PCT"] < MIN_ADR_PCT:
                    filtrados_liquidez_adr += 1
                    continue

                if fila["CONF_ALC"]:
                    senal = "CONF_LARGO"
                elif fila["SENAL_LARGO"]:
                    senal = "LARGO"
                elif fila["CONF_BAJ"]:
                    senal = "CONF_CORTO"
                elif fila["SENAL_CORTO"]:
                    senal = "CORTO"
                else:
                    continue

                hallazgos.append(
                    {
                        "fecha": str(idx.date()),
                        "ticker": ticker,
                        "senal": senal,
                        "close": round(float(fila["Close"]), 2),
                        "vicen": round(float(fila["VICEN"]), 2),
                        "cpm": round(float(fila["CPM"]), 2),
                        "adr14_pct": round(float(fila["ADR14_PCT"]), 2),
                        "flujo": bool(fila.get("F_ALC_FLUJO", False)),
                        "ext": bool(fila.get("F_ALC_EXT", False)),
                        "mom": bool(fila.get("F_ALC_MOM", False)),
                        "vwap": bool(fila.get("F_ALC_VWAP", False)),
                    }
                )

        except Exception as e:
            print(f"[ERROR {ticker}] {e}")

    print(f"Activos sin histórico suficiente (<210 velas): {sin_datos}")
    print(f"Registros en ventana descartados por volumen/ADR: {filtrados_liquidez_adr}")
    print(f"Señales detectadas en los últimos {VELAS_A_REVISAR} días: {len(hallazgos)}\n")

    if hallazgos:
        df_h = pd.DataFrame(hallazgos).sort_values(["fecha", "ticker"])
        print(df_h.to_string(index=False))
    else:
        print("No se han encontrado señales con los filtros y parámetros actuales en esta ventana.")


if __name__ == "__main__":
    ejecutar_diagnostico()
