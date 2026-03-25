"""
strategy_engine.py - Swing Trading Strategy v2.0

Melhorias:
  [#2]  Filtro de horario (08:00-20:00 UTC)
  [#3]  Selecao melhorada: spread + ranking por score
  [#6]  MAX_ATR_PCT reduzido de 2.5% para 2.0%
  [#5]  Integrado com cooldown por simbolo do risk_manager
"""

import pandas as pd
import numpy as np
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

from config import (
    EMA_FAST_TREND, EMA_SLOW_TREND, EMA_ENTRY,
    RSI_PERIOD, RSI_LONG_MIN, RSI_SHORT_MAX,
    BB_PERIOD, BB_STD,
    ATR_PERIOD, MIN_ATR_PCT, MAX_ATR_PCT,
    VOLUME_MA_PERIOD,
    ATR_SL_MULT, ATR_TP1_MULT, ATR_TP2_MULT,
    ATR_BREAKEVEN_ACTIVATION, ATR_TRAILING_ACTIVATION, ATR_TRAILING_DISTANCE,
    TIMEFRAME_TREND, TIMEFRAME_ENTRY,
    KLINES_LIMIT_TREND, KLINES_LIMIT_ENTRY,
    MIN_VOLUME_24H, MIN_PRICE, BLACKLIST, MAX_SYMBOLS_SCAN,
    TRADING_HOURS_ENABLED, TRADING_HOUR_START, TRADING_HOUR_END,
)
from utils.logger import logger


# ============================================
# INDICADORES
# ============================================

def calc_ema(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(span=period, adjust=False).mean()


def calc_rsi(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.where(delta > 0, 0.0)
    loss = (-delta).where(delta < 0, 0.0)
    avg_gain = gain.ewm(span=period, adjust=False).mean()
    avg_loss = loss.ewm(span=period, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, 1e-10)
    return 100 - (100 / (1 + rs))


def calc_bollinger(series: pd.Series, period: int = 20, std: float = 2.0) -> Tuple:
    middle = series.rolling(period).mean()
    std_dev = series.rolling(period).std()
    upper = middle + std * std_dev
    lower = middle - std * std_dev
    return upper, middle, lower


def calc_atr(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.Series:
    tr1 = high - low
    tr2 = (high - close.shift(1)).abs()
    tr3 = (low - close.shift(1)).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    return tr.ewm(span=period, adjust=False).mean()


def _scalar(val) -> float:
    """Converte qualquer valor pandas/numpy para float nativo."""
    try:
        if hasattr(val, 'item'):
            return float(val.item())
        return float(val)
    except (TypeError, ValueError):
        return 0.0


def build_dataframe(klines: list) -> pd.DataFrame:
    """Converte klines da Binance para DataFrame."""
    df = pd.DataFrame(klines, columns=[
        'timestamp', 'open', 'high', 'low', 'close', 'volume',
        'close_time', 'quote_volume', 'trades', 'taker_buy_base',
        'taker_buy_quote', 'ignore'
    ])
    for col in ['open', 'high', 'low', 'close', 'volume', 'quote_volume']:
        df[col] = pd.to_numeric(df[col], errors='coerce')
    df.dropna(subset=['close'], inplace=True)
    return df


def add_trend_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """Adiciona indicadores de tendencia (1h)."""
    df['ema_fast'] = calc_ema(df['close'], EMA_FAST_TREND)
    df['ema_slow'] = calc_ema(df['close'], EMA_SLOW_TREND)
    return df


def add_entry_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """Adiciona indicadores de entrada (15m)."""
    df['ema_entry'] = calc_ema(df['close'], EMA_ENTRY)
    df['rsi'] = calc_rsi(df['close'], RSI_PERIOD)
    df['bb_upper'], df['bb_middle'], df['bb_lower'] = calc_bollinger(
        df['close'], BB_PERIOD, BB_STD
    )
    df['atr'] = calc_atr(df['high'], df['low'], df['close'], ATR_PERIOD)
    df['volume_ma'] = df['volume'].rolling(VOLUME_MA_PERIOD).mean()
    return df


# ============================================
# [MELHORIA #2] FILTRO DE HORARIO
# ============================================

def is_trading_hours() -> bool:
    """Verifica se esta dentro do horario de trading (UTC)."""
    if not TRADING_HOURS_ENABLED:
        return True
    now_utc = datetime.now(timezone.utc)
    hour = now_utc.hour
    if TRADING_HOUR_START <= TRADING_HOUR_END:
        return TRADING_HOUR_START <= hour < TRADING_HOUR_END
    else:
        # Horario que cruza meia-noite (ex: 20-08)
        return hour >= TRADING_HOUR_START or hour < TRADING_HOUR_END


def get_trading_hours_status() -> str:
    """Retorna status do filtro de horario."""
    if not TRADING_HOURS_ENABLED:
        return "Desabilitado"
    now_utc = datetime.now(timezone.utc)
    if is_trading_hours():
        return f"ATIVO ({now_utc.strftime('%H:%M')} UTC - janela {TRADING_HOUR_START:02d}:00-{TRADING_HOUR_END:02d}:00)"
    else:
        return f"FORA ({now_utc.strftime('%H:%M')} UTC - janela {TRADING_HOUR_START:02d}:00-{TRADING_HOUR_END:02d}:00)"


# ============================================
# ANALISE DE TENDENCIA (1h)
# ============================================

def get_trend(df_1h: pd.DataFrame) -> str:
    """Determina tendencia no timeframe 1h."""
    if len(df_1h) < EMA_SLOW_TREND + 5:
        return "NEUTRAL"

    last = df_1h.iloc[-1]
    ema_f = _scalar(last['ema_fast'])
    ema_s = _scalar(last['ema_slow'])
    close = _scalar(last['close'])

    if ema_f <= 0 or ema_s <= 0 or close <= 0:
        return "NEUTRAL"

    if ema_f > ema_s and close > ema_f:
        return "LONG"
    if ema_f < ema_s and close < ema_f:
        return "SHORT"

    return "NEUTRAL"


# ============================================
# SINAL DE ENTRADA (15m)
# ============================================

def check_pullback_entry(df_15m: pd.DataFrame, trend: str) -> Optional[Dict]:
    """Verifica sinal de pullback no 15m alinhado com tendencia 1h."""
    min_len = max(BB_PERIOD, EMA_ENTRY, ATR_PERIOD, VOLUME_MA_PERIOD) + 5
    if len(df_15m) < min_len:
        return None

    last = df_15m.iloc[-1]
    prev = df_15m.iloc[-2]

    close = _scalar(last['close'])
    prev_close = _scalar(prev['close'])
    prev_low = _scalar(prev['low'])
    prev_high = _scalar(prev['high'])
    ema_entry = _scalar(last['ema_entry'])
    ema_entry_prev = _scalar(prev['ema_entry'])
    rsi = _scalar(last['rsi'])
    bb_lower = _scalar(last['bb_lower'])
    bb_upper = _scalar(last['bb_upper'])
    atr = _scalar(last['atr'])
    volume = _scalar(last['volume'])
    volume_ma = _scalar(last['volume_ma'])

    if close <= 0 or ema_entry <= 0 or atr <= 0:
        return None

    # [MELHORIA #6] Filtro ATR%: 0.5% a 2.0% (era 2.5%)
    atr_pct = atr / close
    if atr_pct < MIN_ATR_PCT or atr_pct > MAX_ATR_PCT:
        return None

    # Volume acima da media
    if volume_ma > 0 and volume < volume_ma:
        return None

    # Verificar que SL nao fica muito proximo (minimo 0.3% do preco)
    sl_distance = ATR_SL_MULT * atr
    sl_pct = sl_distance / close
    if sl_pct < 0.003:  # SL minimo 0.3%
        return None

    signal = None

    if trend == "LONG":
        pullback_touched = (prev_low <= ema_entry_prev) or (prev_close <= ema_entry_prev)
        pullback_bb = False
        if 'bb_lower' in prev.index:
            pullback_bb = prev_low <= _scalar(prev['bb_lower'])

        if pullback_touched or pullback_bb:
            if close > ema_entry and rsi > RSI_LONG_MIN:
                signal = {
                    "direction": "LONG",
                    "entry_price": close,
                    "pullback_price": ema_entry,
                    "atr": atr,
                    "atr_pct": atr_pct,
                    "rsi": rsi,
                    "volume_ratio": volume / volume_ma if volume_ma > 0 else 1.0,
                }

    elif trend == "SHORT":
        pullback_touched = (prev_high >= ema_entry_prev) or (prev_close >= ema_entry_prev)
        pullback_bb = False
        if 'bb_upper' in prev.index:
            pullback_bb = prev_high >= _scalar(prev['bb_upper'])

        if pullback_touched or pullback_bb:
            if close < ema_entry and rsi < RSI_SHORT_MAX:
                signal = {
                    "direction": "SHORT",
                    "entry_price": close,
                    "pullback_price": ema_entry,
                    "atr": atr,
                    "atr_pct": atr_pct,
                    "rsi": rsi,
                    "volume_ratio": volume / volume_ma if volume_ma > 0 else 1.0,
                }

    if signal:
        entry = signal["entry_price"]
        atr_val = signal["atr"]

        if signal["direction"] == "LONG":
            signal["sl_price"] = entry - (ATR_SL_MULT * atr_val)
            signal["tp1_price"] = entry + (ATR_TP1_MULT * atr_val)
            signal["tp2_price"] = entry + (ATR_TP2_MULT * atr_val)
            signal["breakeven_price"] = entry + (ATR_BREAKEVEN_ACTIVATION * atr_val)
            signal["trailing_activation_price"] = entry + (ATR_TRAILING_ACTIVATION * atr_val)
        else:
            signal["sl_price"] = entry + (ATR_SL_MULT * atr_val)
            signal["tp1_price"] = entry - (ATR_TP1_MULT * atr_val)
            signal["tp2_price"] = entry - (ATR_TP2_MULT * atr_val)
            signal["breakeven_price"] = entry - (ATR_BREAKEVEN_ACTIVATION * atr_val)
            signal["trailing_activation_price"] = entry - (ATR_TRAILING_ACTIVATION * atr_val)

        signal["trailing_distance"] = ATR_TRAILING_DISTANCE * atr_val
        signal["sl_distance"] = ATR_SL_MULT * atr_val

    return signal


# ============================================
# [MELHORIA #3] SELECAO DE SIMBOLOS MELHORADA
# ============================================

def select_symbols(client) -> List[Dict]:
    """
    Seleciona simbolos com ranking por score:
    - Volume 24h (peso 40%)
    - Numero de trades (peso 30%)
    - Variacao % (peso 30%, prefere moderada)
    Retorna lista de dicts com symbol e score.
    """
    try:
        tickers = client.get_ticker_24h()
        if not tickers:
            return []

        candidates = []
        for t in tickers:
            symbol = t.get("symbol", "")
            if not symbol.endswith("USDT"):
                continue
            if symbol in BLACKLIST:
                continue

            volume_24h = float(t.get("quoteVolume", 0))
            price = float(t.get("lastPrice", 0))
            trades_count = int(t.get("count", 0))
            price_change_pct = abs(float(t.get("priceChangePercent", 0)))

            if volume_24h >= MIN_VOLUME_24H and price >= MIN_PRICE:
                candidates.append({
                    "symbol": symbol,
                    "volume_24h": volume_24h,
                    "price": price,
                    "trades": trades_count,
                    "change_pct": price_change_pct,
                })

        if not candidates:
            return []

        # Normalizar e calcular score
        max_vol = max(c["volume_24h"] for c in candidates)
        max_trades = max(c["trades"] for c in candidates) if any(c["trades"] > 0 for c in candidates) else 1

        for c in candidates:
            # Volume score (0-1): maior = melhor
            vol_score = c["volume_24h"] / max_vol if max_vol > 0 else 0

            # Trades score (0-1): mais trades = mais liquido
            trades_score = c["trades"] / max_trades if max_trades > 0 else 0

            # Variacao score (0-1): prefere 1-5% (moderada)
            change = c["change_pct"]
            if 1.0 <= change <= 5.0:
                change_score = 1.0
            elif change < 1.0:
                change_score = change / 1.0  # penaliza parado
            else:
                change_score = max(0, 1.0 - (change - 5.0) / 10.0)  # penaliza muito volatil

            c["score"] = (vol_score * 0.40) + (trades_score * 0.30) + (change_score * 0.30)

        # Ordenar por score descendente
        candidates.sort(key=lambda x: x["score"], reverse=True)
        result = candidates[:MAX_SYMBOLS_SCAN]

        logger.info(f"Selecao: {len(result)} simbolos (top score: {result[0]['symbol']}={result[0]['score']:.2f})")
        return result

    except Exception as e:
        logger.error(f"Erro na selecao de simbolos: {e}")
        return []


# ============================================
# SCAN COMPLETO
# ============================================

def scan_for_signals(
    client,
    existing_positions: List[str],
    risk_manager=None,
) -> List[Dict]:
    """
    Escaneia todos os simbolos e retorna sinais validos.
    Integrado com filtro de horario e cooldown por simbolo.
    """
    # [MELHORIA #2] Filtro de horario
    if not is_trading_hours():
        logger.info(f"Fora do horario de trading ({get_trading_hours_status()})")
        return []

    symbol_data = select_symbols(client)
    if not symbol_data:
        return []

    symbols = [s["symbol"] for s in symbol_data]
    signals = []

    for symbol in symbols:
        if symbol in existing_positions:
            continue

        # [MELHORIA #5] Cooldown por simbolo
        if risk_manager and risk_manager.is_symbol_on_cooldown(symbol):
            remaining = risk_manager.get_symbol_cooldown_remaining(symbol)
            logger.debug(f"{symbol} em cooldown ({remaining:.0f}min)")
            continue

        try:
            # 1. Tendencia (1h)
            klines_1h = client.get_klines(symbol, TIMEFRAME_TREND, KLINES_LIMIT_TREND)
            df_1h = build_dataframe(klines_1h)
            df_1h = add_trend_indicators(df_1h)

            trend = get_trend(df_1h)
            if trend == "NEUTRAL":
                continue

            # 2. Entrada (15m)
            klines_15m = client.get_klines(symbol, TIMEFRAME_ENTRY, KLINES_LIMIT_ENTRY)
            df_15m = build_dataframe(klines_15m)
            df_15m = add_entry_indicators(df_15m)

            # 3. Pullback
            signal = check_pullback_entry(df_15m, trend)
            if signal:
                signal["symbol"] = symbol
                signal["trend"] = trend
                signals.append(signal)
                logger.info(
                    f"SINAL {signal['direction']} {symbol}: "
                    f"RSI={signal['rsi']:.1f} ATR%={signal['atr_pct']*100:.2f}% "
                    f"Vol={signal['volume_ratio']:.1f}x | "
                    f"SL={signal['sl_price']:.4f} TP1={signal['tp1_price']:.4f} TP2={signal['tp2_price']:.4f}"
                )

        except Exception as e:
            logger.debug(f"Erro ao analisar {symbol}: {e}")
            continue

    # Ordenar por volume_ratio (mais forte primeiro)
    signals.sort(key=lambda s: s.get("volume_ratio", 0), reverse=True)

    if signals:
        logger.info(f"Scan: {len(signals)} sinais de {len(symbols)} simbolos")

    return signals
