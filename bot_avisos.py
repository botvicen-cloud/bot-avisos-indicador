import os
import time
from datetime import datetime, timezone
import numpy as np
import pandas as pd
import requests
import yfinance as yf

# ======================================================
# 1. CONFIGURACIÓN GENERAL (NO EJECUTA ÓRDENES)
# ======================================================
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "TU_TOKEN_DE_TELEGRAM")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "TU_CHAT_ID")

ARCHIVO_UNIVERSO = "universo.csv"
ARCHIVO_CSV = "registro_alertas.csv"
ARCHIVO_XLSX = "registro_alertas.xlsx"

# Parámetros del indicador y filtros
V_PERIOD = 52
USAR_FILTRO_EMA200 = False
CONFIRMAR_VELA = True
EVITAR_REPETIDAS = True  # Cooldown de 3 velas
USAR_ULTIMA_CERRADA = True  # True = usa iloc[-2] si hay barra en curso; False = iloc[-1]

MIN_VOLUMEN_MEDIO = 1_000_000   # Volumen diario medio mínimo (20 sesiones)
MIN_ADR_PCT = 2.0               # Volatilidad diaria media mínima (%) en 14 sesiones
ATR_MULT_STOP = 1.5             # Stop inicial = 1.5 x ATR(14)
TP1_R = 1.5                     # Objetivo 1 en R
TP2_R = 2.0                     # Objetivo 2 en R


# ======================================================
# 2. FUNCIONES DE INDICADORES (LÓGICA LIMPIA)
# ======================================================
def ema(serie: pd.Series, periodo: int) -> pd.Series:
    return serie.ewm(span=periodo, adjust=False).mean()


def sma(serie: pd.Series, periodo: int) -> pd.Series:
    return serie.rolling(window=periodo, min_periods=periodo).mean()


def wma(serie: pd.Series, periodo: int) -> pd.Series:
    pesos = np.arange(1, periodo + 1, dtype=float)
    denom = pesos.sum()
    return serie.rolling(window=periodo, min_periods=periodo).apply(
        lambda x: np.dot(x, pesos) / denom, raw=True
    )


def mfi(high: pd.Series, low: pd.Series, close: pd.Series, volume: pd.Series, periodo: int = 20) -> pd.Series:
    tp = (high + low + close) / 3.0
    raw_mf = tp * volume
    delta_tp = tp.diff()

    pos_mf = np.where(delta_tp > 0, raw_mf, 0.0)
    neg_mf = np.where(delta_tp < 0, raw_mf, 0.0)

    pos_sum = pd.Series(pos_mf, index=close.index).rolling(periodo, min_periods=periodo).sum()
    neg_sum = pd.Series(neg_mf, index=close.index).rolling(periodo, min_periods=periodo).sum()

    ratio = np.where(neg_sum > 0, pos_sum / neg_sum, np.nan)
    mfi_val = 100.0 - (100.0 / (1.0 + ratio))
    return pd.Series(mfi_val, index=close.index).fillna(50.0)


def dpo(close: pd.Series, periodo: int = 18) -> pd.Series:
    desplazamiento = int(periodo / 2) + 1
    media = sma(close, periodo)
    return close - media.shift(desplazamiento)


def nvi(close: pd.Series, volume: pd.Series) -> pd.Series:
    valores = np.empty(len(close), dtype=float)
    valores[0] = 1000.0
    c_arr = close.to_numpy(dtype=float)
    v_arr = volume.to_numpy(dtype=float)

    for i in range(1, len(close)):
        if v_arr[i] < v_arr[i - 1] and c_arr[i - 1] != 0:
            valores[i] = valores[i - 1] * (1.0 + (c_arr[i] - c_arr[i - 1]) / c_arr[i - 1])
        else:
            valores[i] = valores[i - 1]

    return pd.Series(valores, index=close.index)


def atr_wilder(high: pd.Series, low: pd.Series, close: pd.Series, periodo: int = 14) -> pd.Series:
    prev_close = close.shift(1)
    tr = pd.concat(
        [
            (high - low).abs(),
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return tr.ewm(alpha=1.0 / periodo, adjust=False).mean()

import numpy as np
import pandas as pd

EXIGIR_FLUJO_EN_CONF_ALC = True
DIST_VWAP_MIN_PCT = 1.5


def _ema(series: pd.Series, span: int) -> pd.Series:
    return series.ewm(span=span, adjust=False).mean()


def _sma(series: pd.Series, period: int) -> pd.Series:
    return series.rolling(window=period, min_periods=period).mean()


def _wma(series: pd.Series, period: int) -> pd.Series:
    weights = np.arange(1, period + 1, dtype=float)
    weights /= weights.sum()
    return series.rolling(window=period, min_periods=period).apply(
        lambda x: float(np.dot(x, weights)), raw=True
    )


def _wilder_smooth(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(alpha=1.0 / period, adjust=False).mean()


def calcular_senales(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    close = out["Close"].astype(float)
    high = out["High"].astype(float)
    low = out["Low"].astype(float)
    volume = out["Volume"].astype(float).fillna(0.0)

    # Liquidez y ADR14
    out["VOL_MED20"] = _sma(volume, 20)
    rango_diario_pct = np.where(close > 0, ((high - low) / close) * 100.0, 0.0)
    out["ADR14_PCT"] = _sma(pd.Series(rango_diario_pct, index=out.index), 14)

    # 1. VICEN (6 componentes discretos)
    bol_mid = _sma(close, 20)
    bol_std = close.rolling(window=20, min_periods=20).std(ddof=0)
    bol_up = bol_mid + 2.0 * bol_std
    bol_down = bol_mid - 2.0 * bol_std
    ancho_bol = bol_up - bol_down

    bol_pos_arr = np.where(ancho_bol != 0, (close - bol_down) / ancho_bol, 0.5)
    bol_pos = pd.Series(bol_pos_arr, index=out.index)

    bolinsll = pd.Series(
        np.where(bol_pos < 0.05, -1.5, np.where(bol_pos > 0.95, 5.0, 0.0)),
        index=out.index,
    )

    tp = (high + low + close) / 3.0
    rmf = tp * volume
    tp_diff = tp.diff()
    pos_mf = pd.Series(np.where(tp_diff > 0, rmf, 0.0), index=out.index)
    neg_mf = pd.Series(np.where(tp_diff < 0, rmf, 0.0), index=out.index)
    pos_mf_20 = pos_mf.rolling(window=20, min_periods=20).sum()
    neg_mf_20 = neg_mf.rolling(window=20, min_periods=20).sum()
    mfi = pd.Series(
        np.where(
            neg_mf_20 > 0,
            100.0 - (100.0 / (1.0 + (pos_mf_20 / neg_mf_20.replace(0, np.nan)))),
            100.0,
        ),
        index=out.index,
    ).fillna(50.0)

    mfiins = pd.Series(np.where(mfi > 80.0, 10.0, 0.0), index=out.index)
    mfi_neg = pd.Series(np.where(mfi < 20.0, -10.0, 0.0), index=out.index)

    hl2 = (high + low) / 2.0
    hl2_prev = hl2.shift(1)
    vol_safe = volume.replace(0, np.nan)
    emv_raw = ((hl2 - hl2_prev) / vol_safe) * 1e7
    emv_10 = _sma(emv_raw.fillna(0.0), 10)
    avg_emv_10 = _sma(emv_10, 10)
    emvinsb = pd.Series(
        np.where(
            (emv_10 < 0.0) & (avg_emv_10 > 0.0),
            5.0,
            np.where((emv_10 < 0.0) & (avg_emv_10 <= 0.0), -1.5, 0.0),
        ),
        index=out.index,
    )

    n_dpo = 18
    desplazamiento = int(n_dpo / 2) + 1
    sma_dpo = _sma(close, n_dpo)
    dpo = close - sma_dpo.shift(desplazamiento)
    avg_dpo_10 = _sma(dpo.fillna(0.0), 10)

    pdoinss = pd.Series(
        np.where((dpo > 0.0) & (avg_dpo_10 > 0.0), 5.0, 0.0),
        index=out.index,
    )
    pdoinsb = pd.Series(
        np.where((dpo < 0.0) & (avg_dpo_10 < 0.0), -2.0, 0.0),
        index=out.index,
    )

    vicen = (bolinsll + mfiins + emvinsb + pdoinss + pdoinsb + mfi_neg).fillna(0.0)
    out["VICEN"] = vicen
    out["B_BOL"] = bolinsll
    out["B_EMV"] = emvinsb
    out["B_MFI_POS"] = mfiins
    out["B_MFI_NEG"] = mfi_neg
    out["B_DPO_POS"] = pdoinss
    out["B_DPO_NEG"] = pdoinsb

    # 2. CPM (Compresión / Momentum de precio)
    ema20 = _ema(close, 20)
    ema50 = _ema(close, 50)
    ema200 = _ema(close, 200)
    cpm = np.where(
        ema200 != 0,
        (((close - ema20) / ema200) + ((close - ema50) / ema200)) * 100.0,
        0.0,
    )
    cpm_series = pd.Series(cpm, index=out.index).fillna(0.0)
    out["CPM"] = cpm_series

    # 3. Factores de confluencia
    f_alc_flujo = (cpm_series > 0.0) & (cpm_series > cpm_series.shift(1))
    f_baj_flujo = (cpm_series < 0.0) & (cpm_series < cpm_series.shift(1))

    # Extremos (estocástico rápido de 21 periodos)
    ll21 = low.rolling(window=21, min_periods=21).min()
    hh21 = high.rolling(window=21, min_periods=21).max()
    denom_k = (hh21 - ll21).replace(0, np.nan)
    k21 = ((close - ll21) / denom_k) * 100.0
    d21 = _sma(k21.fillna(50.0), 3)
    f_alc_ext = (d21 < 25.0) & (d21 > d21.shift(1))
    f_baj_ext = (d21 > 75.0) & (d21 < d21.shift(1))

    # Momentum (MOM 14 vs WMA 9 + giro SMI 7)
    mom14 = close - close.shift(14)
    wma_mom9 = _wma(mom14.fillna(0.0), 9)
    cruce_alc = (mom14 > wma_mom9) & (mom14.shift(1) <= wma_mom9.shift(1))
    cruce_baj = (mom14 < wma_mom9) & (mom14.shift(1) >= wma_mom9.shift(1))

    smi_raw = ((close - ((hh21 + ll21) / 2.0)) / (denom_k / 2.0).replace(0, np.nan)) * 50.0
    smi7 = _ema(smi_raw.fillna(0.0), 7)
    giro_smi_alc = (smi7 < 35.0) & (smi7 > smi7.shift(1))
    giro_smi_baj = (smi7 > -35.0) & (smi7 < smi7.shift(1))

    f_alc_mom = cruce_alc | giro_smi_alc
    f_baj_mom = cruce_baj | giro_smi_baj

    # VWAP acumulado mensual aproximado
    mes_key = out.index.to_period("M")
    tp_vol = tp * volume
    cum_tp_vol = tp_vol.groupby(mes_key).cumsum()
    cum_vol = volume.groupby(mes_key).cumsum().replace(0, np.nan)
    vwap_mensual = (cum_tp_vol / cum_vol).ffill().fillna(close)
    dist_vwap_pct = np.where(vwap_mensual > 0, ((close - vwap_mensual) / vwap_mensual) * 100.0, 0.0)
    dist_vwap_s = pd.Series(dist_vwap_pct, index=out.index)
    out["DIST_VWAP_PCT"] = dist_vwap_s

    f_alc_vwap = dist_vwap_s > DIST_VWAP_MIN_PCT
    f_baj_vwap = dist_vwap_s < -DIST_VWAP_MIN_PCT

    out["F_ALC_FLUJO"] = f_alc_flujo.fillna(False)
    out["F_ALC_EXT"] = f_alc_ext.fillna(False)
    out["F_ALC_MOM"] = f_alc_mom.fillna(False)
    out["F_ALC_VWAP"] = f_alc_vwap.fillna(False)

    otros_alc = f_alc_ext.astype(int) + f_alc_mom.astype(int) + f_alc_vwap.astype(int)
    otros_baj = f_baj_ext.astype(int) + f_baj_mom.astype(int) + f_baj_vwap.astype(int)

    if EXIGIR_FLUJO_EN_CONF_ALC:
        conf_alc = (vicen <= -3.0) & f_alc_flujo & (otros_alc >= 1)
    else:
        conf_alc = (vicen <= -3.0) & ((f_alc_flujo.astype(int) + otros_alc) >= 2)

    conf_baj = (vicen >= 3.0) & ((f_baj_flujo.astype(int) + otros_baj) >= 2)

    senal_largo = (vicen <= -3.0) & (~conf_alc) & ((f_alc_flujo.astype(int) + otros_alc) >= 1)
    senal_corto = (vicen >= 3.0) & (~conf_baj) & ((f_baj_flujo.astype(int) + otros_baj) >= 1)

    out["CONF_ALC"] = conf_alc.fillna(False)
    out["CONF_BAJ"] = conf_baj.fillna(False)
    out["SENAL_LARGO"] = senal_largo.fillna(False)
    out["SENAL_CORTO"] = senal_corto.fillna(False)

    return out


# ======================================================
# 3. ENVÍO A TELEGRAM Y GUARDADO EN CSV / EXCEL
# ======================================================
def enviar_telegram(mensaje: str) -> None:
    if "TU_TOKEN_DE_TELEGRAM" in TELEGRAM_TOKEN or "TU_CHAT_ID" in TELEGRAM_CHAT_ID:
        print("[AVISO] Configura TELEGRAM_TOKEN y TELEGRAM_CHAT_ID para enviar mensajes.")
        return

    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    payload = {"chat_id": TELEGRAM_CHAT_ID, "text": mensaje}
    try:
        resp = requests.post(url, json=payload, timeout=15)
        resp.raise_for_status()
    except Exception as e:
        print(f"[ERROR TELEGRAM] {e}")


def guardar_registro(nueva_fila: dict) -> None:
    df_nuevo = pd.DataFrame([nueva_fila])

    if os.path.exists(ARCHIVO_CSV):
        df_hist = pd.read_csv(ARCHIVO_CSV)
        df_total = pd.concat([df_hist, df_nuevo], ignore_index=True)
    else:
        df_total = df_nuevo

    df_total.to_csv(ARCHIVO_CSV, index=False, encoding="utf-8-sig")
    df_total.to_excel(ARCHIVO_XLSX, index=False, engine="openpyxl")


def ya_registrado(ticker: str, fecha_vela: str, senal: str) -> bool:
    if not os.path.exists(ARCHIVO_CSV):
        return False
    df_hist = pd.read_csv(ARCHIVO_CSV)
    if df_hist.empty:
        return False
    mask = (
        (df_hist["ticker"] == ticker)
        & (df_hist["fecha_vela"] == fecha_vela)
        & (df_hist["senal"] == senal)
    )
    return bool(mask.any())


# ======================================================
# 4. EJECUCIÓN PRINCIPAL (SOLO AVISO E INFORMACIÓN)
# ======================================================
def cargar_universo(ruta: str) -> list[str]:
    if not os.path.exists(ruta):
        return [
            "AAPL", "MSFT", "NVDA", "AMZN", "META", "GOOGL", "TSLA", "AVGO", "COST", "NFLX",
            "AMD", "ADBE", "PEP", "LIN", "INTU", "QCOM", "AMAT", "ISRG", "BKNG", "TXN",
        ]
    df_u = pd.read_csv(ruta)
    col = "ticker" if "ticker" in df_u.columns else df_u.columns[0]
    return [str(t).strip().upper() for t in df_u[col].dropna() if str(t).strip()]


def ejecutar_bot() -> None:
    tickers = cargar_universo(ARCHIVO_UNIVERSO)
    print(f"Analizando {len(tickers)} activos...")

    for ticker in tickers:
        try:
            df = yf.download(ticker, period="2y", interval="1d", progress=False, auto_adjust=False)
            if df is None or df.empty or len(df) < 220:
                continue

            if isinstance(df.columns, pd.MultiIndex):
                df.columns = df.columns.get_level_values(0)

            df = df[["Open", "High", "Low", "Close", "Volume"]].dropna()
            if len(df) < 220:
                continue

            calc = calcular_senales(df)
            idx_objetivo = -2 if (USAR_ULTIMA_CERRADA and len(calc) >= 2) else -1
            ultima = calc.iloc[idx_objetivo]
            fecha_vela = str(calc.index[idx_objetivo].date())

            if ultima["VOL_MED20"] < MIN_VOLUMEN_MEDIO or ultima["ADR14_PCT"] < MIN_ADR_PCT:
                continue

            if ultima["CONF_ALC"]:
                senal = "CONF_LARGO"
                lado = "LONG"
            elif ultima["SENAL_LARGO"]:
                senal = "LARGO"
                lado = "LONG"
            elif ultima["CONF_BAJ"]:
                senal = "CONF_CORTO"
                lado = "SHORT"
            elif ultima["SENAL_CORTO"]:
                senal = "CORTO"
                lado = "SHORT"
            else:
                continue

            if ya_registrado(ticker, fecha_vela, senal):
                continue

            entry = float(ultima["Close"])
            atr = float(ultima["ATR14"])
            riesgo_pts = max(atr * ATR_MULT_STOP, entry * 0.005)

            if lado == "LONG":
                stop_loss = entry - riesgo_pts
                tp1 = entry + (riesgo_pts * TP1_R)
                tp2 = entry + (riesgo_pts * TP2_R)
            else:
                stop_loss = entry + riesgo_pts
                tp1 = entry - (riesgo_pts * TP1_R)
                tp2 = entry - (riesgo_pts * TP2_R)

            stop_pct = abs((stop_loss - entry) / entry) * 100.0 if entry > 0 else 0.0
            tp1_pct = abs((tp1 - entry) / entry) * 100.0 if entry > 0 else 0.0
            tp2_pct = abs((tp2 - entry) / entry) * 100.0 if entry > 0 else 0.0

            fila = {
                "timestamp_aviso": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
                "fecha_vela": fecha_vela,
                "ticker": ticker,
                "lado": lado,
                "senal": senal,
                "entry_ref": round(entry, 2),
                "stop_loss": round(stop_loss, 2),
                "stop_pct": round(stop_pct, 2),
                "tp1": round(tp1, 2),
                "tp1_pct": round(tp1_pct, 2),
                "tp2": round(tp2, 2),
                "tp2_pct": round(tp2_pct, 2),
                "vicen": round(float(ultima["VICEN"]), 2),
                "cpm": round(float(ultima["CPM"]), 2),
                "adr14_pct": round(float(ultima["ADR14_PCT"]), 2),
                "vol_med20": int(ultima["VOL_MED20"]),
                "modo": "SOLO_AVISO_MANUAL",
            }

            guardar_registro(fila)

            mensaje = (
                f"[AVISO INDICADOR] {ticker} | Vela: {fecha_vela}\n"
                f"Señal: {senal} ({lado})\n"
                f"Entrada ref.: {fila['entry_ref']:.2f}\n"
                f"Stop Loss:    {fila['stop_loss']:.2f} ({fila['stop_pct']:.2f}%)\n"
                f"TP1 ({TP1_R}R): {fila['tp1']:.2f} ({fila['tp1_pct']:.2f}%)\n"
                f"TP2 ({TP2_R}R): {fila['tp2']:.2f} ({fila['tp2_pct']:.2f}%)\n"
                f"VICEN: {fila['vicen']:.2f} | CPM: {fila['cpm']:.2f} | ADR14: {fila['adr14_pct']:.2f}%\n"
                f"Modo: SOLO AVISO (revisar en ProRealTime)"
            )

            print(mensaje)
            enviar_telegram(mensaje)
            time.sleep(0.5)

        except Exception as e:
            print(f"[ERROR {ticker}] {e}")

def inspeccionar_ultimas_velas(ticker: str = "AMAT", n: int = 5) -> None:
    df = yf.download(ticker, period="2y", interval="1d", progress=False, auto_adjust=False)
    if df is None or df.empty:
        print(f"No hay datos para {ticker}")
        return

    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)

    df = df[["Open", "High", "Low", "Close", "Volume"]].dropna()
    calc = calcular_senales(df)

    print(f"\n=== Últimas {n} velas en DataFrame para {ticker} ===")
    cols = ["Open", "High", "Low", "Close", "Volume", "VICEN", "CPM", "CONF_ALC", "SENAL_LARGO"]
    cols = ["Close", "VICEN", "B_BOL", "B_EMV", "B_MFI_POS", "B_MFI_NEG", "B_DPO_POS", "B_DPO_NEG"]
    print(calc[cols].tail(n).to_string())

    print("\n--- Comparación de índices ---")
    print("iloc[-1] -> fecha:", calc.index[-1].date(), "| Close:", round(float(calc["Close"].iloc[-1]), 2), "| VICEN:", round(float(calc["VICEN"].iloc[-1]), 2))
    if len(calc) >= 2:
        print("iloc[-2] -> fecha:", calc.index[-2].date(), "| Close:", round(float(calc["Close"].iloc[-2]), 2), "| VICEN:", round(float(calc["VICEN"].iloc[-2]), 2))


if __name__ == "__main__":
    inspeccionar_ultimas_velas("AMAT", 5)
if __name__ == "__main__":
    ejecutar_bot()
