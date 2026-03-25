"""
config.py - Swing Trading Bot v2.0

Todas as 12 melhorias implementadas.
Inclui user_config.json para persistencia de configuracoes interativas.
"""

import os
import json
from dotenv import load_dotenv

load_dotenv()

# ============================================
# CREDENCIAIS
# ============================================
BINANCE_API_KEY = os.getenv("BINANCE_API_KEY", "")
BINANCE_API_SECRET = os.getenv("BINANCE_API_SECRET", "")
BINANCE_TESTNET_API_KEY = os.getenv("BINANCE_TESTNET_API_KEY", "")
BINANCE_TESTNET_API_SECRET = os.getenv("BINANCE_TESTNET_API_SECRET", "")
USE_TESTNET = os.getenv("USE_TESTNET", "true").lower() == "true"

# Telegram
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

# ============================================
# CAPITAL E RISCO
# ============================================
RISK_PER_TRADE_PCT = float(os.getenv("RISK_PER_TRADE_PCT", "0.005"))  # 0.5%
MAX_POSITIONS = int(os.getenv("MAX_POSITIONS", "3"))
LEVERAGE = int(os.getenv("LEVERAGE", "2"))
MARGIN_TYPE = os.getenv("MARGIN_TYPE", "CROSSED")
MAX_EXPOSURE_PCT = float(os.getenv("MAX_EXPOSURE_PCT", "0.60"))  # 60%

# ============================================
# TIMEFRAMES E INDICADORES
# ============================================
TIMEFRAME_TREND = "1h"
TIMEFRAME_ENTRY = "15m"
KLINES_LIMIT_TREND = 100
KLINES_LIMIT_ENTRY = 100

# EMAs de Tendencia (1h)
EMA_FAST_TREND = 20
EMA_SLOW_TREND = 50

# EMA de Entrada (15m)
EMA_ENTRY = 20

# RSI
RSI_PERIOD = 14
RSI_LONG_MIN = 35       # LONG: RSI > 35
RSI_SHORT_MAX = 65      # SHORT: RSI < 65

# Bollinger Bands (15m)
BB_PERIOD = 20
BB_STD = 2.0

# ATR
ATR_PERIOD = 14
MIN_ATR_PCT = 0.005     # ATR minimo 0.5% do preco
MAX_ATR_PCT = 0.020     # [MELHORIA #6] ATR maximo 2.0% (era 2.5%)

# Volume
VOLUME_MA_PERIOD = 20

# ============================================
# STOP LOSS E TAKE PROFIT (multiplicadores ATR)
# ============================================
ATR_SL_MULT = 1.5       # Stop Loss = 1.5x ATR
ATR_TP1_MULT = 1.5      # Take Profit 1 = 1.5x ATR (fecha 50%)
ATR_TP2_MULT = 3.0      # Take Profit 2 = 3.0x ATR (fecha 30%)
TP1_CLOSE_PCT = 0.50    # Fecha 50% no TP1
TP2_CLOSE_PCT = 0.30    # Fecha 30% no TP2 (20% restante com trailing)

# Breakeven e Trailing
ATR_BREAKEVEN_ACTIVATION = 0.5   # Move SL para breakeven apos +0.5x ATR
ATR_TRAILING_ACTIVATION = 1.0    # Ativa trailing apos +1.0x ATR
ATR_TRAILING_DISTANCE = 1.0      # Distancia do trailing = 1.0x ATR

# ============================================
# ORDENS
# ============================================
USE_LIMIT_ORDERS = True
LIMIT_ORDER_TIMEOUT = 900           # [MELHORIA #1] 15 min (era 5 min)
LIMIT_ORDER_OFFSET_PCT = 0.0005
USE_STOP_MARKET_SL = True           # [MELHORIA #7] Usar STOP_MARKET para SL

# ============================================
# FILTROS DE SELECAO
# ============================================
MIN_VOLUME_24H = 10_000_000
MIN_PRICE = 0.01
BLACKLIST = set(os.getenv("BLACKLIST", "BTCDOMUSDT,DEFIUSDT,USDCUSDT,BUSDUSDT,TUSDUSDT,EURUSDT,GBPUSDT").split(","))
MAX_SYMBOLS_SCAN = 50

# ============================================
# FILTRO DE HORARIO [MELHORIA #2]
# ============================================
TRADING_HOURS_ENABLED = os.getenv("TRADING_HOURS_ENABLED", "false").lower() == "true"
TRADING_HOUR_START = int(os.getenv("TRADING_HOUR_START", "8"))    # 08:00 UTC
TRADING_HOUR_END = int(os.getenv("TRADING_HOUR_END", "20"))       # 20:00 UTC

# ============================================
# COOLDOWN POR SIMBOLO [MELHORIA #5]
# ============================================
SYMBOL_COOLDOWN_MIN = int(os.getenv("SYMBOL_COOLDOWN_MIN", "30"))  # 30 min apos perda

# ============================================
# GESTAO DE RISCO DIARIA
# ============================================
DAILY_DRAWDOWN_LIMIT = 0.05          # 5% drawdown diario -> pausa 1h
GLOBAL_DRAWDOWN_LIMIT = 0.20         # [MELHORIA #4] 20% (era 15%)
MAX_CONSECUTIVE_LOSSES = 3
PAUSE_AFTER_LOSSES_MIN = 30
PAUSE_AFTER_DRAWDOWN_MIN = 60

# ============================================
# CIRCUIT BREAKER (API)
# ============================================
CB_FAILURE_THRESHOLD = 10
CB_RECOVERY_TIMEOUT = 60
CB_HALF_OPEN_MAX_CALLS = 3
RETRY_MAX_ATTEMPTS = 3
RETRY_BASE_DELAY = 1.0
RETRY_MAX_DELAY = 10.0

# ============================================
# INTERVALOS DO LOOP
# ============================================
PRICE_UPDATE_INTERVAL = 5
POSITION_CHECK_INTERVAL = 5
SIGNAL_SCAN_INTERVAL = 60
TRAILING_UPDATE_INTERVAL = 5
DASHBOARD_INTERVAL = 3
PENDING_CHECK_INTERVAL = 15
SYNC_INTERVAL = 30                   # [MELHORIA #11] Sync forcada cada 30s
BALANCE_UPDATE_INTERVAL = 60

# ============================================
# PERSISTENCIA
# ============================================
DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
os.makedirs(DATA_DIR, exist_ok=True)

STATE_FILE = os.path.join(DATA_DIR, "positions_state.json")
HISTORY_FILE = os.path.join(DATA_DIR, "trade_history.json")
DAILY_FILE = os.path.join(DATA_DIR, "daily_stats.json")
USER_CONFIG_FILE = os.path.join(DATA_DIR, "user_config.json")


# ============================================
# USER CONFIG (persistencia interativa) [MELHORIA #10 e #12]
# ============================================
def load_user_config() -> dict:
    """Carrega configuracoes interativas do usuario."""
    defaults = {
        "daily_profit_target": 0.0,     # 0 = desabilitado
        "leverage": LEVERAGE,
        "max_positions": MAX_POSITIONS,
    }
    try:
        if os.path.exists(USER_CONFIG_FILE):
            with open(USER_CONFIG_FILE, "r") as f:
                saved = json.load(f)
            defaults.update(saved)
    except Exception:
        pass
    return defaults


def save_user_config(config: dict):
    """Salva configuracoes interativas do usuario."""
    try:
        with open(USER_CONFIG_FILE, "w") as f:
            json.dump(config, f, indent=2)
    except Exception:
        pass
