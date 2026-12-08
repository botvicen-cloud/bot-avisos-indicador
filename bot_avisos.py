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


def calcular_senales(df: pd.DataFrame) -> pd.DataFrame:
    
    
    
    
    
    out = df.copy()
    high = out["High"]
    low = out["Low"]
    close = out["Close"]
    open_p = out["Open"]
    vol = out["Volume"]
    
    # --- 1. VICEN ---
    p10, p18, p20 = 10, 18, 20
    media_b20 = sma(close, p20)
    std_b20 = close.rolling(p20, min_periods=p20).std()
    bol_down = media_b20 - 2.0 * std_b20
    bol_up = media_b20 + 2.0 * std_b20
    ancho_bol = bol_up - bol_down
    bol_pos = np.where(ancho_bol != 0, (close - bol_down) / ancho_bol, 0.5)
    bol_pos = pd.Series(bol_pos, index=out.index)

    bolinsll = pd.Series(
    np.where(bol_pos < 0.05, -1.5, np.where(bol_pos > 0.95, 5.0, 0.0)),
    index=out.index,
)
   

    # Ease of Movement ajustado a escala estándar en millones
    dm = ((high + low) / 2.0) - ((high.shift(1) + low.shift(1)) / 2.0)
    rango_hl = (high - low).replace(0, np.nan)
    box_ratio = (vol / 1_000_000.0) / rango_hl
    emv = (dm / box_ratio.replace(0, np.nan)).fillna(0.0)
    avg_emv10 = sma(emv, p10)
    emv_diff = emv - avg_emv10
    emvinsb = np.where(emv_diff < 0, np.where(avg_emv10 > 0, 5.0, -1.5), 0.0)

    mfi20 = mfi(high, low, close, vol, p20)
    mfiins = np.where(mfi20 > 80, 10.0, 0.0)
    mfi_neg = np.where(mfi20 < 20, -10.0, 0.0)

    dpo18 = dpo(close, p18)
    avg_dpo10 = sma(dpo18, p10)
    pdo_diff = dpo18 - avg_dpo10
    pdoinsb = np.where((pdo_diff < 0) & (avg_dpo10 < 0), -2.0, 0.0)
    pdoinss = np.where((pdo_diff > 0) & (avg_dpo10 > 0), 5.0, 0.0)
    out["B_BOL"] = bolinsll
    out["B_EMV"] = emvinsb
    out["B_MFI_POS"] = mfiins
    out["B_MFI_NEG"] = mfi_neg
    out["B_DPO_POS"] = pdoinss
    out["B_DPO_NEG"] = pdoinsb
    out["VICEN"] = bolinsll + mfiins + emvinsb + pdoinss + pdoinsb + mfi_neg

    # --- 2. FILTROS Y COMPONENTES ---
    donch_inf = low.rolling(p20, min_periods=p20).min().shift(1)
    donch_sup = high.rolling(p20, min_periods=p20).max().shift(1)
    toque_donch_inf = (close < donch_inf).rolling(3, min_periods=1).sum() >= 1
    toque_donch_sup = (high > donch_sup).rolling(3, min_periods=1).sum() >= 1

    capital = nvi(close, vol) * close
    volmax = capital.rolling(V_PERIOD, min_periods=V_PERIOD).max()
    vol_norm = pd.Series(
        np.where(volmax > 0, ((capital * 100.0 / volmax.replace(0, np.nan)) * 4.0 / 5.0), 0.0),
        index=out.index,
    ).fillna(0.0)
    volpmed = ema(vol_norm, V_PERIOD)
    cpm = vol_norm - volpmed
    out["CPM"] = cpm

    manos_fuertes_compra = (cpm > 0) & (cpm > cpm.shift(1))
    manos_fuertes_venta = (cpm < 0) & (cpm < cpm.shift(1))

    mom14 = close - close.shift(14)
    mom_wma9 = wma(mom14, 9)
    cruce_alc = (mom14 > mom_wma9) & (mom14.shift(1) <= mom_wma9.shift(1))
    cruce_baj = (mom14 < mom_wma9) & (mom14.shift(1) >= mom_wma9.shift(1))

    lowest21 = low.rolling(21, min_periods=21).min()
    highest21 = high.rolling(21, min_periods=21).max()
    rango21 = (highest21 - lowest21).replace(0, np.nan)
    stoch21 = pd.Series(np.where(rango21.notna(), ((close - lowest21) / rango21) * 100.0, 50.0), index=out.index)
    smi7 = ema(stoch21, 7)

    giro_smi_alc = (smi7 > smi7.shift(1)) & (smi7.shift(1) < smi7.shift(2)) & (smi7 < 35)
    giro_smi_baj = (smi7 < smi7.shift(1)) & (smi7.shift(1) > smi7.shift(2)) & (smi7 > 65)

    giro_mom_alc = cruce_alc | giro_smi_alc
    giro_mom_baj = cruce_baj | giro_smi_baj

    # VWAP acumulado por mes
    hl2 = (high + low) / 2.0
    mes_id = out.index.to_period("M")
    vwapsum = (hl2 * vol).groupby(mes_id).cumsum()
    volumesum = vol.groupby(mes_id).cumsum()
    myvwap = pd.Series(np.where(volumesum > 0, vwapsum / volumesum.replace(0, np.nan), close), index=out.index).fillna(close)
    distancia_vwap = pd.Series(np.where(close != 0, ((myvwap - close) / close) * 100.0, 0.0), index=out.index)
    out["DIST_VWAP_PCT"] = distancia_vwap

    ema200 = ema(close, 200)
    filtro_alc_ok = (not USAR_FILTRO_EMA200) | (close > ema200)
    filtro_baj_ok = (not USAR_FILTRO_EMA200) | (close < ema200)

    # --- 3. SEÑALES LIMPIAS ---
    vicen_alc = out["VICEN"] <= -3.0
    vicen_ext_alc = out["VICEN"] <= -8.0
    vicen_baj = out["VICEN"] >= 10.0
    vicen_ext_baj = out["VICEN"] >= 18.0

    if CONFIRMAR_VELA:
        giro_vela_alc = (close > open_p) | (close > close.shift(1))
        giro_vela_baj = (close < open_p) | (close < close.shift(1))
    else:
        giro_vela_alc = pd.Series(True, index=out.index)
        giro_vela_baj = pd.Series(True, index=out.index)

    f_alc_flujo = vicen_alc & manos_fuertes_compra
    f_alc_ext = vicen_ext_alc & toque_donch_inf
    f_alc_mom = vicen_alc & giro_mom_alc
    f_alc_vwap = vicen_alc & (distancia_vwap > 1.2)

    out["F_ALC_FLUJO"] = f_alc_flujo
    out["F_ALC_EXT"] = f_alc_ext
    out["F_ALC_MOM"] = f_alc_mom
    out["F_ALC_VWAP"] = f_alc_vwap

    raw_largo = filtro_alc_ok & giro_vela_alc & f_alc_flujo
    raw_conf_alc = filtro_alc_ok & giro_vela_alc & (
        (f_alc_flujo.astype(int) + f_alc_ext.astype(int) + f_alc_mom.astype(int) + f_alc_vwap.astype(int)) >= 2
    )

    f_baj_flujo = vicen_baj & manos_fuertes_venta
    f_baj_ext = vicen_ext_baj & toque_donch_sup
    f_baj_mom = vicen_baj & giro_mom_baj
    f_baj_vwap = vicen_baj & (distancia_vwap < -1.2)

    raw_corto = filtro_baj_ok & giro_vela_baj & f_baj_flujo
    raw_conf_baj = filtro_baj_ok & giro_vela_baj & (
        (f_baj_flujo.astype(int) + f_baj_ext.astype(int) + f_baj_mom.astype(int) + f_baj_vwap.astype(int)) >= 2
    )

    if EVITAR_REPETIDAS:
        out["SENAL_LARGO"] = raw_largo & (raw_largo.astype(int).rolling(3, min_periods=1).sum() == 1)
        out["SENAL_CORTO"] = raw_corto & (raw_corto.astype(int).rolling(3, min_periods=1).sum() == 1)
        out["CONF_ALC"] = raw_conf_alc & (raw_conf_alc.astype(int).rolling(3, min_periods=1).sum() == 1)
        out["CONF_BAJ"] = raw_conf_baj & (raw_conf_baj.astype(int).rolling(3, min_periods=1).sum() == 1)
    else:
        out["SENAL_LARGO"] = raw_largo
        out["SENAL_CORTO"] = raw_corto
        out["CONF_ALC"] = raw_conf_alc
        out["CONF_BAJ"] = raw_conf_baj

    # --- 4. MÉTRICAS DE VOLATILIDAD Y NIVELES ---
    out["ATR14"] = atr_wilder(high, low, close, 14)
    rango_pct = pd.Series(np.where(low > 0, ((high - low) / low) * 100.0, 0.0), index=out.index)
    out["ADR14_PCT"] = rango_pct.rolling(14, min_periods=14).mean()
    out["VOL_MED20"] = vol.rolling(20, min_periods=20).mean()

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
