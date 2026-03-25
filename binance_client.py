"""
binance_client.py - Wrapper Binance Swing v2.1

Funcionalidades:
  - Circuit Breaker com estados (CLOSED/OPEN/HALF_OPEN)
  - Retry com backoff exponencial
  - Cache de klines para evitar chamadas excessivas
  - Ordens MARKET e LIMIT com timeout
  - Stop-Market para SL (com fallback STOP para testnet)
  - Fill price real via account trades
  - Bypass de circuit breaker para operacoes criticas
"""

import time
import threading
from enum import Enum
from functools import wraps
from typing import Optional, List, Dict, Any

from binance.client import Client
from binance.exceptions import BinanceAPIException, BinanceRequestException

from config import (
    CB_FAILURE_THRESHOLD, CB_RECOVERY_TIMEOUT, CB_HALF_OPEN_MAX_CALLS,
    RETRY_MAX_ATTEMPTS, RETRY_BASE_DELAY, RETRY_MAX_DELAY,
    LEVERAGE, MARGIN_TYPE,
    TIMEFRAME_TREND, TIMEFRAME_ENTRY,
)
from utils.logger import logger


# ============================================
# CIRCUIT BREAKER
# ============================================
class CircuitState(Enum):
    CLOSED = "FECHADO"
    OPEN = "ABERTO"
    HALF_OPEN = "SEMI-ABERTO"


class CircuitBreaker:
    def __init__(self):
        self.state = CircuitState.CLOSED
        self.failure_count = 0
        self.success_count = 0
        self.last_failure_time = 0
        self.half_open_calls = 0
        self._lock = threading.Lock()

    def can_execute(self):
        with self._lock:
            if self.state == CircuitState.CLOSED:
                return True
            elif self.state == CircuitState.OPEN:
                if time.time() - self.last_failure_time >= CB_RECOVERY_TIMEOUT:
                    self.state = CircuitState.HALF_OPEN
                    self.half_open_calls = 0
                    self.success_count = 0
                    return True
                return False
            else:
                return self.half_open_calls < CB_HALF_OPEN_MAX_CALLS

    def record_success(self):
        with self._lock:
            if self.state == CircuitState.HALF_OPEN:
                self.success_count += 1
                self.half_open_calls += 1
                if self.success_count >= CB_HALF_OPEN_MAX_CALLS:
                    self.state = CircuitState.CLOSED
                    self.failure_count = 0
            else:
                self.failure_count = max(0, self.failure_count - 1)

    def record_failure(self):
        with self._lock:
            self.failure_count += 1
            self.last_failure_time = time.time()
            if self.state == CircuitState.HALF_OPEN:
                self.state = CircuitState.OPEN
            elif self.failure_count >= CB_FAILURE_THRESHOLD:
                self.state = CircuitState.OPEN

    def force_reset(self):
        with self._lock:
            self.state = CircuitState.CLOSED
            self.failure_count = 0
            self.success_count = 0
            self.half_open_calls = 0


def retry_with_backoff(func):
    """Decorator para retry com backoff exponencial."""
    @wraps(func)
    def wrapper(*args, **kwargs):
        last_exc = None
        for attempt in range(1, RETRY_MAX_ATTEMPTS + 1):
            try:
                return func(*args, **kwargs)
            except (BinanceAPIException, BinanceRequestException, Exception) as e:
                last_exc = e
                if isinstance(e, BinanceAPIException) and e.code in (-1116, -2019):
                    raise  # Erros nao-retriable
                if attempt < RETRY_MAX_ATTEMPTS:
                    delay = min(RETRY_BASE_DELAY * (2 ** (attempt - 1)), RETRY_MAX_DELAY)
                    logger.debug(f"Retry {attempt}/{RETRY_MAX_ATTEMPTS} para {func.__name__}: {e}")
                    time.sleep(delay)
                else:
                    logger.error(f"Todas as {RETRY_MAX_ATTEMPTS} tentativas falharam para {func.__name__}: {e}")
        raise last_exc
    return wrapper


# ============================================
# CACHE DE KLINES
# ============================================
class KlineCache:
    def __init__(self, ttl: int = 30):
        self._cache: Dict[str, Dict] = {}
        self._ttl = ttl
        self._lock = threading.Lock()

    def get(self, key: str) -> Optional[List]:
        with self._lock:
            entry = self._cache.get(key)
            if entry and (time.time() - entry["time"]) < self._ttl:
                return entry["data"]
            return None

    def set(self, key: str, data: List):
        with self._lock:
            self._cache[key] = {"data": data, "time": time.time()}

    def clear(self):
        with self._lock:
            self._cache.clear()


# ============================================
# CLIENTE BINANCE
# ============================================
class BinanceClientWrapper:
    def __init__(self, api_key: str, api_secret: str, testnet: bool = True):
        self.testnet = testnet
        self.circuit_breaker = CircuitBreaker()
        self.kline_cache = KlineCache(ttl=30)
        self._stop_market_supported: Dict[str, bool] = {}  # Cache per-symbol

        if testnet:
            self.client = Client(api_key, api_secret, testnet=True)
            self.client.FUTURES_URL = "https://testnet.binancefuture.com/fapi"
            logger.info("Conectado a Binance TESTNET")
        else:
            self.client = Client(api_key, api_secret)
            logger.info("Conectado a Binance MAINNET (CONTA REAL)")

        self._exchange_info_cache = None
        self._exchange_info_time = 0
        self._symbol_filters: Dict[str, Dict] = {}

    def _check_circuit(self):
        if not self.circuit_breaker.can_execute():
            raise Exception("Circuit Breaker ABERTO - aguarde recuperacao")

    def _api_call(self, func, *args, bypass_circuit=False, **kwargs):
        if not bypass_circuit:
            self._check_circuit()
        try:
            result = func(*args, **kwargs)
            self.circuit_breaker.record_success()
            return result
        except Exception as e:
            if not bypass_circuit:
                self.circuit_breaker.record_failure()
            raise

    # ============================================
    # CONTA
    # ============================================

    @retry_with_backoff
    def get_balance(self) -> float:
        balances = self._api_call(self.client.futures_account_balance)
        for b in balances:
            if b["asset"] == "USDT":
                return float(b["balance"])
        return 0.0

    def get_balance_safe(self) -> float:
        try:
            balances = self._api_call(
                self.client.futures_account_balance, bypass_circuit=True
            )
            for b in balances:
                if b["asset"] == "USDT":
                    return float(b["balance"])
        except Exception as e:
            logger.warning(f"Erro ao buscar saldo: {e}")
        return 0.0

    @retry_with_backoff
    def get_open_positions(self) -> List[Dict]:
        account = self._api_call(self.client.futures_account)
        positions = []
        for pos in account.get("positions", []):
            qty = float(pos.get("positionAmt", 0))
            if qty != 0:
                positions.append({
                    "symbol": pos["symbol"],
                    "side": "LONG" if qty > 0 else "SHORT",
                    "quantity": abs(qty),
                    "entry_price": float(pos.get("entryPrice", 0)),
                    "unrealized_pnl": float(pos.get("unrealizedProfit", 0)),
                    "leverage": int(pos.get("leverage", LEVERAGE)),
                    "notional": abs(float(pos.get("notional", 0))),
                })
        return positions

    # ============================================
    # MERCADO (com cache)
    # ============================================

    @retry_with_backoff
    def get_klines(self, symbol: str, interval: str = None, limit: int = 100) -> List:
        if interval is None:
            interval = TIMEFRAME_ENTRY
        cache_key = f"{symbol}_{interval}_{limit}"
        cached = self.kline_cache.get(cache_key)
        if cached:
            return cached
        klines = self._api_call(
            self.client.futures_klines,
            symbol=symbol, interval=interval, limit=limit
        )
        if not klines:
            raise ValueError(f"Klines vazios para {symbol}")
        self.kline_cache.set(cache_key, klines)
        return klines

    @retry_with_backoff
    def get_ticker_24h(self, symbol: str = None) -> Any:
        if symbol:
            return self._api_call(self.client.futures_ticker, symbol=symbol)
        return self._api_call(self.client.futures_ticker)

    @retry_with_backoff
    def get_mark_price(self, symbol: str) -> float:
        data = self._api_call(self.client.futures_mark_price, symbol=symbol)
        price = float(data.get("markPrice", 0))
        if price <= 0:
            raise ValueError(f"Mark price invalido para {symbol}: {price}")
        return price

    def get_mark_price_safe(self, symbol: str) -> float:
        try:
            data = self._api_call(
                self.client.futures_mark_price, symbol=symbol, bypass_circuit=True
            )
            return float(data.get("markPrice", 0))
        except Exception:
            return 0.0

    @retry_with_backoff
    def get_orderbook_ticker(self, symbol: str) -> Dict:
        data = self._api_call(
            self.client.futures_orderbook_ticker, symbol=symbol
        )
        return {
            "bid": float(data.get("bidPrice", 0)),
            "ask": float(data.get("askPrice", 0)),
        }

    # ============================================
    # EXCHANGE INFO E FILTROS
    # ============================================

    @retry_with_backoff
    def get_exchange_info(self) -> Dict:
        now = time.time()
        if self._exchange_info_cache and (now - self._exchange_info_time) < 300:
            return self._exchange_info_cache
        info = self._api_call(self.client.futures_exchange_info)
        self._exchange_info_cache = info
        self._exchange_info_time = now
        return info

    def get_symbol_filters(self, symbol: str) -> Dict:
        if symbol in self._symbol_filters:
            return self._symbol_filters[symbol]
        info = self.get_exchange_info()
        for s in info.get("symbols", []):
            if s["symbol"] == symbol:
                filters = {}
                for f in s.get("filters", []):
                    filters[f["filterType"]] = f
                filters["quantityPrecision"] = s.get("quantityPrecision", 3)
                filters["pricePrecision"] = s.get("pricePrecision", 2)
                # Cache supported order types
                filters["orderTypes"] = s.get("orderTypes", [])
                self._symbol_filters[symbol] = filters
                return filters
        return {}

    def _is_stop_market_supported(self, symbol: str) -> bool:
        """Verifica se STOP_MARKET e suportado para este simbolo."""
        if symbol in self._stop_market_supported:
            return self._stop_market_supported[symbol]
        filters = self.get_symbol_filters(symbol)
        order_types = filters.get("orderTypes", [])
        supported = "STOP_MARKET" in order_types
        self._stop_market_supported[symbol] = supported
        return supported

    def adjust_quantity(self, symbol: str, quantity: float) -> float:
        filters = self.get_symbol_filters(symbol)
        lot_filter = filters.get("LOT_SIZE", {})
        market_lot = filters.get("MARKET_LOT_SIZE", {})
        step_size = float(lot_filter.get("stepSize", 0.001))
        min_qty = float(lot_filter.get("minQty", 0.001))
        max_qty = float(market_lot.get("maxQty", 0))
        if max_qty <= 0:
            max_qty = float(lot_filter.get("maxQty", 999999999))
        if max_qty > 0 and quantity > max_qty:
            quantity = max_qty * 0.95
        precision = len(str(step_size).rstrip('0').split('.')[-1]) if '.' in str(step_size) else 0
        adjusted = max(min_qty, round(quantity - (quantity % step_size), precision))
        return adjusted

    def adjust_price(self, symbol: str, price: float) -> float:
        filters = self.get_symbol_filters(symbol)
        price_filter = filters.get("PRICE_FILTER", {})
        tick_size = float(price_filter.get("tickSize", 0.01))
        precision = len(str(tick_size).rstrip('0').split('.')[-1]) if '.' in str(tick_size) else 0
        adjusted = round(price - (price % tick_size), precision)
        return adjusted

    def get_min_notional(self, symbol: str) -> float:
        filters = self.get_symbol_filters(symbol)
        min_notional = filters.get("MIN_NOTIONAL", {})
        return float(min_notional.get("notional", 5.0))

    # ============================================
    # ORDENS
    # ============================================

    @retry_with_backoff
    def set_leverage(self, symbol: str, leverage: int = None):
        if leverage is None:
            leverage = LEVERAGE
        try:
            self._api_call(
                self.client.futures_change_leverage,
                symbol=symbol, leverage=leverage
            )
        except BinanceAPIException as e:
            if e.code != -4028:
                raise

    @retry_with_backoff
    def set_margin_type(self, symbol: str, margin_type: str = None):
        if margin_type is None:
            margin_type = MARGIN_TYPE
        try:
            self._api_call(
                self.client.futures_change_margin_type,
                symbol=symbol, marginType=margin_type
            )
        except BinanceAPIException as e:
            if e.code != -4046:
                raise

    @retry_with_backoff
    def place_market_order(self, symbol: str, side: str, quantity: float) -> Optional[Dict]:
        quantity = self.adjust_quantity(symbol, quantity)
        logger.info(f"Ordem MARKET: {side} {quantity} {symbol}")
        order = self._api_call(
            self.client.futures_create_order,
            symbol=symbol, side=side, type="MARKET", quantity=quantity
        )
        return order

    @retry_with_backoff
    def place_limit_order(self, symbol: str, side: str, quantity: float, price: float,
                          time_in_force: str = "GTC") -> Optional[Dict]:
        """Coloca ordem limitada."""
        quantity = self.adjust_quantity(symbol, quantity)
        price = self.adjust_price(symbol, price)
        logger.info(f"Ordem LIMIT: {side} {quantity} {symbol} @ {price}")
        order = self._api_call(
            self.client.futures_create_order,
            symbol=symbol, side=side, type="LIMIT",
            quantity=quantity, price=price, timeInForce=time_in_force
        )
        return order

    @retry_with_backoff
    def place_stop_market(self, symbol: str, side: str, quantity: float,
                          stop_price: float) -> Optional[Dict]:
        """
        Coloca stop-market order para SL.
        [FIX] Corrige o erro APIError -4120:
          - Verifica se STOP_MARKET e suportado pelo simbolo
          - Faz fallback para ordem STOP (limit) se nao suportado
          - Valida stop_price > 0 antes de enviar
        """
        if stop_price <= 0:
            logger.warning(f"STOP_MARKET {symbol}: stop_price invalido ({stop_price})")
            return None

        quantity = self.adjust_quantity(symbol, quantity)
        stop_price = self.adjust_price(symbol, stop_price)

        if stop_price <= 0:
            logger.warning(f"STOP_MARKET {symbol}: stop_price zerado apos ajuste")
            return None

        # Metodo 1: Tentar STOP_MARKET se suportado
        if self._is_stop_market_supported(symbol):
            try:
                logger.info(f"Ordem STOP_MARKET: {side} {quantity} {symbol} @ stop={stop_price}")
                order = self._api_call(
                    self.client.futures_create_order,
                    symbol=symbol, side=side, type="STOP_MARKET",
                    quantity=quantity, stopPrice=stop_price,
                    closePosition="false"
                )
                return order
            except BinanceAPIException as e:
                if e.code in (-4120, -1116):
                    logger.warning(f"STOP_MARKET nao suportado para {symbol}: {e}")
                    self._stop_market_supported[symbol] = False
                else:
                    raise

        # Metodo 2: Fallback para STOP (limit order com trigger)
        try:
            logger.info(f"Ordem STOP (fallback): {side} {quantity} {symbol} @ stop={stop_price} price={stop_price}")
            order = self._api_call(
                self.client.futures_create_order,
                symbol=symbol, side=side, type="STOP",
                quantity=quantity, stopPrice=stop_price,
                price=stop_price, timeInForce="GTC"
            )
            return order
        except BinanceAPIException as e:
            if e.code in (-4120, -1116):
                logger.warning(f"STOP tambem nao suportado para {symbol}: {e} (usando SL por software)")
                return None
            raise

    @retry_with_backoff
    def cancel_order(self, symbol: str, order_id: int) -> bool:
        """Cancela uma ordem especifica."""
        try:
            self._api_call(
                self.client.futures_cancel_order,
                symbol=symbol, orderId=order_id
            )
            return True
        except BinanceAPIException as e:
            if e.code == -2011:  # Unknown order
                return True
            raise

    @retry_with_backoff
    def cancel_all_orders(self, symbol: str) -> bool:
        """Cancela todas as ordens de um simbolo."""
        try:
            self._api_call(
                self.client.futures_cancel_all_open_orders,
                symbol=symbol
            )
            return True
        except Exception:
            return False

    @retry_with_backoff
    def get_order_status(self, symbol: str, order_id: int) -> Optional[Dict]:
        """Verifica status de uma ordem."""
        try:
            order = self._api_call(
                self.client.futures_get_order,
                symbol=symbol, orderId=order_id
            )
            return order
        except Exception:
            return None

    def close_position(self, symbol: str, side: str, quantity: float) -> Dict:
        """Fecha posicao de forma robusta com fallback."""
        close_side = "SELL" if side == "LONG" else "BUY"
        result = {"success": False, "order_id": None}

        if self.circuit_breaker.state != CircuitState.CLOSED:
            self.circuit_breaker.force_reset()

        # Cancelar ordens pendentes
        try:
            self._api_call(
                self.client.futures_cancel_all_open_orders,
                symbol=symbol, bypass_circuit=True
            )
        except Exception:
            pass

        # Metodo 1: MARKET
        try:
            qty = self.adjust_quantity(symbol, quantity)
            order = self._api_call(
                self.client.futures_create_order,
                symbol=symbol, side=close_side, type="MARKET",
                quantity=qty, bypass_circuit=True
            )
            result["success"] = True
            result["order_id"] = order.get("orderId") if order else None
            logger.info(f"Posicao {symbol} fechada via MARKET")
            return result
        except Exception as e:
            logger.warning(f"Fechamento MARKET falhou {symbol}: {e}")

        # Metodo 2: reduceOnly
        try:
            qty = self.adjust_quantity(symbol, quantity)
            order = self._api_call(
                self.client.futures_create_order,
                symbol=symbol, side=close_side, type="MARKET",
                quantity=qty, reduceOnly="true", bypass_circuit=True
            )
            result["success"] = True
            result["order_id"] = order.get("orderId") if order else None
            logger.info(f"Posicao {symbol} fechada via reduceOnly")
            return result
        except Exception as e:
            logger.warning(f"Fechamento reduceOnly falhou {symbol}: {e}")

        return result

    def close_all_positions(self) -> int:
        if self.circuit_breaker.state != CircuitState.CLOSED:
            self.circuit_breaker.force_reset()
        try:
            positions = self.get_open_positions()
        except Exception:
            return 0
        closed = 0
        for pos in positions:
            r = self.close_position(pos["symbol"], pos["side"], pos["quantity"])
            if r.get("success"):
                closed += 1
        return closed

    def get_real_fill_price(self, symbol: str, order_id: int = None) -> Dict:
        """Consulta preco real de fill via futures_account_trades."""
        try:
            params = {"symbol": symbol, "limit": 10}
            if order_id:
                params["orderId"] = order_id
            trades = self._api_call(
                self.client.futures_account_trades,
                bypass_circuit=True, **params
            )
            if not trades:
                return {}
            total_qty = 0.0
            total_cost = 0.0
            total_commission = 0.0
            for t in trades[-5:]:
                qty = float(t.get("qty", 0))
                price = float(t.get("price", 0))
                commission = float(t.get("commission", 0))
                total_qty += qty
                total_cost += qty * price
                total_commission += abs(commission)
            avg_price = total_cost / total_qty if total_qty > 0 else 0
            return {
                "avg_price": avg_price,
                "total_qty": total_qty,
                "total_commission": total_commission,
            }
        except Exception as e:
            logger.warning(f"Erro ao buscar fill real de {symbol}: {e}")
            return {}

    def get_circuit_status(self) -> Dict:
        return {
            "estado": self.circuit_breaker.state.value,
            "falhas": self.circuit_breaker.failure_count,
        }
