"""
position_manager.py - Gestao de Posicoes Swing v2.1

Melhorias:
  [#7]  STOP_MARKET para SL na exchange
  [#8]  Trailing stop dinamico baseado em ATR
  [#9]  Breakeven automatico apos 0.5x ATR
  [#11] Sync forcada a cada 30s
  FIX:  Metodos check_sl, check_tp1, check_tp2, check_breakeven, update_trailing
  FIX:  check_pending_orders, get_positions_summary
  FIX:  Persistencia e reconciliacao robusta
"""

import time
import json
import os
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Optional

from config import (
    ATR_SL_MULT, ATR_TP1_MULT, ATR_TP2_MULT,
    ATR_BREAKEVEN_ACTIVATION, ATR_TRAILING_ACTIVATION, ATR_TRAILING_DISTANCE,
    TP1_CLOSE_PCT, TP2_CLOSE_PCT,
    STATE_FILE, USE_STOP_MARKET_SL,
    LIMIT_ORDER_TIMEOUT,
)
from utils.logger import logger
from utils.helpers import format_price, format_pnl


# ============================================
# FASES DA POSICAO
# ============================================

class PositionPhase:
    PENDING = "PENDING"
    OPEN = "OPEN"
    TP1_HIT = "TP1_HIT"
    TP2_HIT = "TP2_HIT"
    BREAKEVEN = "BREAKEVEN"
    TRAILING = "TRAILING"
    CLOSED = "CLOSED"


# ============================================
# SWING POSITION
# ============================================

@dataclass
class SwingPosition:
    """Representa uma posicao de swing trading."""
    symbol: str = ""
    direction: str = ""
    entry_price: float = 0.0
    current_price: float = 0.0
    initial_quantity: float = 0.0
    current_quantity: float = 0.0
    tp1_quantity: float = 0.0
    tp2_quantity: float = 0.0
    trailing_quantity: float = 0.0
    sl_price: float = 0.0
    original_sl_price: float = 0.0
    tp1_price: float = 0.0
    tp2_price: float = 0.0
    breakeven_price: float = 0.0
    trailing_activation_price: float = 0.0
    trailing_distance: float = 0.0
    atr: float = 0.0
    atr_pct: float = 0.0
    phase: str = PositionPhase.OPEN
    tp1_filled: bool = False
    tp2_filled: bool = False
    breakeven_active: bool = False
    trailing_active: bool = False
    trailing_high: float = 0.0
    trailing_low: float = float('inf')
    trailing_stop_price: float = 0.0
    realized_pnl: float = 0.0
    total_commission: float = 0.0
    created_at: float = 0.0
    order_id: int = 0
    pending_order: bool = False
    pending_expire_at: float = 0.0
    sl_order_id: int = 0
    signal_data: Dict = field(default_factory=dict)

    # ============================================
    # PROPRIEDADES
    # ============================================

    @property
    def unrealized_pnl(self) -> float:
        if self.entry_price <= 0 or self.current_price <= 0 or self.current_quantity <= 0:
            return 0.0
        if self.direction == "LONG":
            return (self.current_price - self.entry_price) * self.current_quantity
        else:
            return (self.entry_price - self.current_price) * self.current_quantity

    @property
    def unrealized_pnl_pct(self) -> float:
        if self.entry_price <= 0:
            return 0.0
        if self.direction == "LONG":
            return ((self.current_price - self.entry_price) / self.entry_price) * 100
        else:
            return ((self.entry_price - self.current_price) / self.entry_price) * 100

    def profit_in_atr(self) -> float:
        if self.atr <= 0:
            return 0.0
        if self.direction == "LONG":
            return (self.current_price - self.entry_price) / self.atr
        else:
            return (self.entry_price - self.current_price) / self.atr

    def elapsed_minutes(self) -> float:
        if self.created_at <= 0:
            return 0
        return (time.time() - self.created_at) / 60

    def update_pnl(self, current_price: float):
        if current_price <= 0:
            return
        self.current_price = current_price

        # Atualizar trailing high/low
        if self.direction == "LONG":
            if current_price > self.trailing_high:
                self.trailing_high = current_price
        else:
            if current_price < self.trailing_low:
                self.trailing_low = current_price

    # ============================================
    # METODOS DE VERIFICACAO (FIX: faltavam no codigo original)
    # ============================================

    def check_sl(self, price: float) -> bool:
        """
        Verifica se o Stop Loss foi atingido.
        Retorna True se o preco atingiu o SL.
        """
        if self.sl_price <= 0 or price <= 0:
            return False

        if self.direction == "LONG":
            return price <= self.sl_price
        else:  # SHORT
            return price >= self.sl_price

    def check_tp1(self, price: float) -> bool:
        """
        Verifica se o Take Profit 1 foi atingido.
        Retorna True se o preco atingiu TP1 e ainda nao foi preenchido.
        """
        if self.tp1_filled or self.tp1_price <= 0 or price <= 0:
            return False

        if self.direction == "LONG":
            return price >= self.tp1_price
        else:  # SHORT
            return price <= self.tp1_price

    def check_tp2(self, price: float) -> bool:
        """
        Verifica se o Take Profit 2 foi atingido.
        Retorna True se o preco atingiu TP2 e TP1 ja foi preenchido.
        """
        if self.tp2_filled or not self.tp1_filled or self.tp2_price <= 0 or price <= 0:
            return False

        if self.direction == "LONG":
            return price >= self.tp2_price
        else:  # SHORT
            return price <= self.tp2_price

    def check_breakeven(self, price: float) -> bool:
        """
        [MELHORIA #9] Verifica se deve mover SL para breakeven.
        Ativa apos +0.5x ATR de lucro.
        Retorna True se breakeven foi ativado nesta chamada.
        """
        if self.breakeven_active or self.breakeven_price <= 0 or price <= 0:
            return False

        activated = False
        if self.direction == "LONG":
            if price >= self.breakeven_price:
                activated = True
        else:  # SHORT
            if price <= self.breakeven_price:
                activated = True

        if activated:
            self.breakeven_active = True
            # Mover SL para preco de entrada (breakeven)
            self.sl_price = self.entry_price
            self.phase = PositionPhase.BREAKEVEN
            logger.info(
                f"BREAKEVEN {self.symbol}: SL movido para {format_price(self.sl_price)} "
                f"(era {format_price(self.original_sl_price)})"
            )
            return True

        return False

    def update_trailing(self, price: float) -> bool:
        """
        [MELHORIA #8] Atualiza trailing stop dinamico baseado em ATR.
        Retorna True se o trailing stop foi atingido (deve fechar posicao).
        """
        if price <= 0 or self.trailing_distance <= 0:
            return False

        # Verificar se ativacao do trailing foi atingida
        if not self.trailing_active:
            if self.trailing_activation_price <= 0:
                return False

            should_activate = False
            if self.direction == "LONG":
                if price >= self.trailing_activation_price:
                    should_activate = True
            else:  # SHORT
                if price <= self.trailing_activation_price:
                    should_activate = True

            if should_activate:
                self.trailing_active = True
                self.phase = PositionPhase.TRAILING
                # Definir trailing stop price inicial
                if self.direction == "LONG":
                    self.trailing_stop_price = price - self.trailing_distance
                else:
                    self.trailing_stop_price = price + self.trailing_distance
                logger.info(
                    f"TRAILING ATIVADO {self.symbol}: stop={format_price(self.trailing_stop_price)} "
                    f"dist={self.trailing_distance:.4f}"
                )
                return False  # Nao fecha, apenas ativou

        # Trailing ativo: atualizar stop e verificar hit
        if self.trailing_active:
            if self.direction == "LONG":
                # Atualizar trailing high e stop
                if price > self.trailing_high:
                    self.trailing_high = price
                new_stop = self.trailing_high - self.trailing_distance
                if new_stop > self.trailing_stop_price:
                    self.trailing_stop_price = new_stop
                    # Tambem atualizar o SL principal
                    if new_stop > self.sl_price:
                        self.sl_price = new_stop
                # Verificar se trailing stop foi atingido
                if price <= self.trailing_stop_price:
                    logger.info(
                        f"TRAILING HIT {self.symbol}: price={format_price(price)} "
                        f"<= stop={format_price(self.trailing_stop_price)}"
                    )
                    return True
            else:  # SHORT
                # Atualizar trailing low e stop
                if price < self.trailing_low:
                    self.trailing_low = price
                new_stop = self.trailing_low + self.trailing_distance
                if new_stop < self.trailing_stop_price:
                    self.trailing_stop_price = new_stop
                    # Tambem atualizar o SL principal
                    if new_stop < self.sl_price:
                        self.sl_price = new_stop
                # Verificar se trailing stop foi atingido
                if price >= self.trailing_stop_price:
                    logger.info(
                        f"TRAILING HIT {self.symbol}: price={format_price(price)} "
                        f">= stop={format_price(self.trailing_stop_price)}"
                    )
                    return True

        return False

    # ============================================
    # SERIALIZACAO
    # ============================================

    def to_dict(self) -> Dict:
        return {
            "symbol": self.symbol,
            "direction": self.direction,
            "entry_price": self.entry_price,
            "current_price": self.current_price,
            "initial_quantity": self.initial_quantity,
            "current_quantity": self.current_quantity,
            "tp1_quantity": self.tp1_quantity,
            "tp2_quantity": self.tp2_quantity,
            "trailing_quantity": self.trailing_quantity,
            "sl_price": self.sl_price,
            "original_sl_price": self.original_sl_price,
            "tp1_price": self.tp1_price,
            "tp2_price": self.tp2_price,
            "breakeven_price": self.breakeven_price,
            "trailing_activation_price": self.trailing_activation_price,
            "trailing_distance": self.trailing_distance,
            "atr": self.atr,
            "atr_pct": self.atr_pct,
            "phase": self.phase,
            "tp1_filled": self.tp1_filled,
            "tp2_filled": self.tp2_filled,
            "breakeven_active": self.breakeven_active,
            "trailing_active": self.trailing_active,
            "trailing_high": self.trailing_high,
            "trailing_low": self.trailing_low if self.trailing_low != float('inf') else 0.0,
            "trailing_stop_price": self.trailing_stop_price,
            "realized_pnl": self.realized_pnl,
            "total_commission": self.total_commission,
            "created_at": self.created_at,
            "order_id": self.order_id,
            "pending_order": self.pending_order,
            "pending_expire_at": self.pending_expire_at,
            "sl_order_id": self.sl_order_id,
        }

    @classmethod
    def from_dict(cls, data: Dict) -> "SwingPosition":
        pos = cls(symbol=data["symbol"], direction=data["direction"])
        fields = [
            "entry_price", "current_price", "initial_quantity", "current_quantity",
            "tp1_quantity", "tp2_quantity", "trailing_quantity",
            "sl_price", "original_sl_price", "tp1_price", "tp2_price",
            "breakeven_price", "trailing_activation_price", "trailing_distance",
            "atr", "atr_pct", "phase", "tp1_filled", "tp2_filled",
            "breakeven_active", "trailing_active", "trailing_high", "trailing_low",
            "trailing_stop_price", "realized_pnl", "total_commission",
            "created_at", "order_id", "pending_order", "pending_expire_at",
            "sl_order_id",
        ]
        for key in fields:
            if key in data:
                val = data[key]
                # trailing_low precisa de tratamento especial
                if key == "trailing_low" and (val == 0.0 or val is None):
                    val = float('inf')
                setattr(pos, key, val)
        return pos

    def summary(self) -> Dict:
        return {
            "symbol": self.symbol,
            "direction": self.direction,
            "entry_price": self.entry_price,
            "current_price": self.current_price,
            "qty": self.current_quantity,
            "init_qty": self.initial_quantity,
            "sl_price": self.sl_price,
            "tp1": self.tp1_price,
            "tp2": self.tp2_price,
            "phase": self.phase,
            "tp1_filled": self.tp1_filled,
            "tp2_filled": self.tp2_filled,
            "breakeven": self.breakeven_active,
            "trailing": self.trailing_active,
            "trailing_stop": self.trailing_stop_price,
            "unrealized_pnl": self.unrealized_pnl,
            "pnl": self.unrealized_pnl + self.realized_pnl,
            "pnl_pct": self.unrealized_pnl_pct,
            "realized": self.realized_pnl,
            "atr": self.atr,
            "profit_atr": self.profit_in_atr(),
            "elapsed_min": self.elapsed_minutes(),
            "pending": self.pending_order,
            "sl_order_id": self.sl_order_id,
        }


# ============================================
# POSITION MANAGER
# ============================================

class PositionManager:
    """Gerencia todas as posicoes abertas."""

    def __init__(self, client, notifier=None):
        self.client = client
        self.notifier = notifier
        self.positions: Dict[str, SwingPosition] = {}
        self.trade_history: List[Dict] = []
        self.last_sync_time: float = 0.0

    # --- Persistencia ---

    def save_state(self):
        try:
            state = {sym: pos.to_dict() for sym, pos in self.positions.items()}
            with open(STATE_FILE, "w") as f:
                json.dump(state, f, indent=2)
        except Exception as e:
            logger.warning(f"Erro ao salvar estado: {e}")

    def load_state(self) -> int:
        try:
            if not os.path.exists(STATE_FILE):
                return 0
            with open(STATE_FILE, "r") as f:
                state = json.load(f)
            count = 0
            for sym, data in state.items():
                if data.get("phase") != PositionPhase.CLOSED:
                    pos = SwingPosition.from_dict(data)
                    self.positions[sym] = pos
                    count += 1
            if count > 0:
                logger.info(f"Estado carregado: {count} posicoes restauradas")
            return count
        except Exception as e:
            logger.warning(f"Erro ao carregar estado: {e}")
            return 0

    def clear_state(self):
        try:
            if os.path.exists(STATE_FILE):
                os.remove(STATE_FILE)
        except Exception:
            pass

    # --- [MELHORIA #11] Sync Forcada com Exchange ---

    def sync_with_exchange(self, force: bool = False):
        """
        Reconcilia posicoes locais com a Binance.
        Executa a cada 30s ou quando force=True.
        """
        now = time.time()
        if not force and (now - self.last_sync_time) < 30:
            return
        self.last_sync_time = now

        try:
            exchange_positions = self.client.get_open_positions()
        except Exception as e:
            logger.error(f"Sync falhou: {e}")
            return

        exchange_symbols = {p["symbol"] for p in exchange_positions}
        exchange_map = {p["symbol"]: p for p in exchange_positions}

        changes = 0

        # Remover posicoes locais que nao existem na exchange
        for sym in list(self.positions.keys()):
            pos = self.positions[sym]
            # Nao remover posicoes pendentes (ordem limite ainda nao preenchida)
            if pos.pending_order:
                continue
            if sym not in exchange_symbols:
                logger.warning(f"SYNC: {sym} nao existe na exchange -> removendo local")
                # Registrar como trade fechado se tinha posicao
                if pos.phase != PositionPhase.CLOSED and pos.entry_price > 0:
                    self.trade_history.append({
                        "symbol": sym,
                        "direction": pos.direction,
                        "entry_price": pos.entry_price,
                        "exit_price": pos.current_price,
                        "quantity": pos.initial_quantity,
                        "pnl": pos.unrealized_pnl + pos.realized_pnl,
                        "reason": "SYNC_REMOVED",
                        "duration_min": pos.elapsed_minutes(),
                        "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    })
                del self.positions[sym]
                changes += 1

        # Adicionar posicoes orfas da exchange ao estado local (em vez de fechar)
        for sym, ex_pos in exchange_map.items():
            if sym not in self.positions:
                logger.warning(
                    f"SYNC: {sym} orfa na exchange "
                    f"(side={ex_pos['side']} qty={ex_pos['quantity']:.4f} "
                    f"entry={ex_pos['entry_price']:.4f}) -> adicionando ao controle local"
                )
                # Criar posicao local a partir dos dados da exchange
                pos = SwingPosition(
                    symbol=sym,
                    direction=ex_pos["side"],
                    entry_price=ex_pos["entry_price"],
                    current_price=ex_pos["entry_price"],
                    initial_quantity=ex_pos["quantity"],
                    current_quantity=ex_pos["quantity"],
                    phase=PositionPhase.OPEN,
                    created_at=time.time(),
                )
                # Tentar calcular SL/TP basicos (sem ATR, usar 1.5% do preco)
                fallback_atr = ex_pos["entry_price"] * 0.01  # 1% como ATR fallback
                if pos.direction == "LONG":
                    pos.sl_price = pos.entry_price - (ATR_SL_MULT * fallback_atr)
                    pos.tp1_price = pos.entry_price + (ATR_TP1_MULT * fallback_atr)
                    pos.tp2_price = pos.entry_price + (ATR_TP2_MULT * fallback_atr)
                    pos.breakeven_price = pos.entry_price + (ATR_BREAKEVEN_ACTIVATION * fallback_atr)
                    pos.trailing_activation_price = pos.entry_price + (ATR_TRAILING_ACTIVATION * fallback_atr)
                else:
                    pos.sl_price = pos.entry_price + (ATR_SL_MULT * fallback_atr)
                    pos.tp1_price = pos.entry_price - (ATR_TP1_MULT * fallback_atr)
                    pos.tp2_price = pos.entry_price - (ATR_TP2_MULT * fallback_atr)
                    pos.breakeven_price = pos.entry_price - (ATR_BREAKEVEN_ACTIVATION * fallback_atr)
                    pos.trailing_activation_price = pos.entry_price - (ATR_TRAILING_ACTIVATION * fallback_atr)
                pos.original_sl_price = pos.sl_price
                pos.atr = fallback_atr
                pos.atr_pct = 0.01
                pos.trailing_distance = ATR_TRAILING_DISTANCE * fallback_atr
                pos.tp1_quantity = self.client.adjust_quantity(sym, ex_pos["quantity"] * TP1_CLOSE_PCT)
                pos.tp2_quantity = self.client.adjust_quantity(sym, ex_pos["quantity"] * TP2_CLOSE_PCT)
                pos.trailing_quantity = self.client.adjust_quantity(
                    sym, ex_pos["quantity"] - pos.tp1_quantity - pos.tp2_quantity
                )
                pos.trailing_high = ex_pos["entry_price"]
                pos.trailing_low = ex_pos["entry_price"]

                self.positions[sym] = pos
                changes += 1

                # Tentar colocar STOP_MARKET
                self.place_stop_market_sl(sym)

        # Atualizar quantidades e precos de entrada
        for sym in list(self.positions.keys()):
            if sym in exchange_map:
                ex = exchange_map[sym]
                pos = self.positions[sym]
                # Atualizar quantidade se divergente
                if abs(pos.current_quantity - ex["quantity"]) > 0.0001:
                    logger.info(f"SYNC: {sym} qty {pos.current_quantity:.4f} -> {ex['quantity']:.4f}")
                    pos.current_quantity = ex["quantity"]
                    changes += 1
                # Atualizar preco de entrada se disponivel
                if ex.get("entry_price", 0) > 0:
                    if abs(pos.entry_price - ex["entry_price"]) > 0.0001:
                        pos.entry_price = ex["entry_price"]

        if changes > 0:
            self.save_state()
            logger.info(f"SYNC completo: {changes} alteracoes")

    # --- [MELHORIA #7] STOP_MARKET para SL ---

    def place_stop_market_sl(self, symbol: str) -> bool:
        """Coloca ordem STOP_MARKET na exchange como SL."""
        if not USE_STOP_MARKET_SL:
            return False

        pos = self.positions.get(symbol)
        if not pos or pos.sl_price <= 0:
            return False

        try:
            # Cancelar SL anterior se existir
            if pos.sl_order_id > 0:
                try:
                    self.client.cancel_order(symbol, pos.sl_order_id)
                except Exception:
                    pass

            close_side = "SELL" if pos.direction == "LONG" else "BUY"
            result = self.client.place_stop_market(
                symbol=symbol,
                side=close_side,
                stop_price=pos.sl_price,
                quantity=pos.current_quantity,
            )

            if result and result.get("orderId"):
                pos.sl_order_id = result["orderId"]
                self.save_state()
                logger.info(f"STOP_MARKET {symbol}: SL @ {format_price(pos.sl_price)} (order={pos.sl_order_id})")
                return True
            return False

        except Exception as e:
            logger.warning(f"Erro ao colocar STOP_MARKET {symbol}: {e} (usando SL por software)")
            return False

    def update_stop_market_sl(self, symbol: str, new_sl_price: float) -> bool:
        """Atualiza a ordem STOP_MARKET com novo preco de SL."""
        if not USE_STOP_MARKET_SL:
            return False

        pos = self.positions.get(symbol)
        if not pos:
            return False

        try:
            # Cancelar ordem antiga
            if pos.sl_order_id > 0:
                try:
                    self.client.cancel_order(symbol, pos.sl_order_id)
                except Exception:
                    pass

            # Colocar nova
            pos.sl_price = new_sl_price
            return self.place_stop_market_sl(symbol)

        except Exception as e:
            logger.warning(f"Erro ao atualizar STOP_MARKET {symbol}: {e}")
            return False

    # --- Verificar Ordens Pendentes ---

    def check_pending_orders(self):
        """
        Verifica ordens limite pendentes.
        Se a ordem foi preenchida, atualiza a posicao.
        Se expirou (timeout), cancela e remove.
        """
        now = time.time()
        for sym in list(self.positions.keys()):
            pos = self.positions.get(sym)
            if not pos or not pos.pending_order:
                continue

            try:
                # Verificar se a ordem expirou
                if pos.pending_expire_at > 0 and now >= pos.pending_expire_at:
                    logger.info(f"PENDING EXPIRADA {sym}: cancelando ordem {pos.order_id}")
                    try:
                        if pos.order_id > 0:
                            self.client.cancel_order(sym, pos.order_id)
                    except Exception as e:
                        logger.debug(f"Erro ao cancelar ordem pendente {sym}: {e}")
                    del self.positions[sym]
                    self.save_state()
                    continue

                # Verificar status da ordem na exchange
                if pos.order_id > 0:
                    order_info = self.client.get_order_status(sym, pos.order_id)
                    if order_info:
                        status = order_info.get("status", "")
                        if status == "FILLED":
                            # Ordem preenchida: atualizar posicao
                            exec_qty = float(order_info.get("executedQty", 0))
                            avg_price = float(order_info.get("avgPrice", 0))
                            if avg_price <= 0:
                                avg_price = float(order_info.get("price", 0))

                            if exec_qty > 0:
                                pos.current_quantity = exec_qty
                                pos.initial_quantity = exec_qty
                            if avg_price > 0:
                                pos.entry_price = avg_price
                                pos.current_price = avg_price
                                # Recalcular SL/TP com preco real
                                self._recalculate_levels(pos)

                            pos.pending_order = False
                            pos.phase = PositionPhase.OPEN
                            self.save_state()
                            self.place_stop_market_sl(sym)

                            logger.info(
                                f"PENDING FILLED {sym}: {exec_qty:.4f} @ {format_price(avg_price)} | "
                                f"SL={format_price(pos.sl_price)} TP1={format_price(pos.tp1_price)}"
                            )

                        elif status in ("CANCELED", "EXPIRED", "REJECTED"):
                            logger.info(f"PENDING {status} {sym}: removendo")
                            del self.positions[sym]
                            self.save_state()

                        # Se ainda NEW ou PARTIALLY_FILLED, manter aguardando

            except Exception as e:
                logger.debug(f"Erro check pending {sym}: {e}")

    def _recalculate_levels(self, pos: SwingPosition):
        """Recalcula SL/TP/BE/Trail com base no preco de entrada atual."""
        atr_val = pos.atr
        if atr_val <= 0:
            return

        if pos.direction == "LONG":
            pos.sl_price = pos.entry_price - (ATR_SL_MULT * atr_val)
            pos.tp1_price = pos.entry_price + (ATR_TP1_MULT * atr_val)
            pos.tp2_price = pos.entry_price + (ATR_TP2_MULT * atr_val)
            pos.breakeven_price = pos.entry_price + (ATR_BREAKEVEN_ACTIVATION * atr_val)
            pos.trailing_activation_price = pos.entry_price + (ATR_TRAILING_ACTIVATION * atr_val)
        else:
            pos.sl_price = pos.entry_price + (ATR_SL_MULT * atr_val)
            pos.tp1_price = pos.entry_price - (ATR_TP1_MULT * atr_val)
            pos.tp2_price = pos.entry_price - (ATR_TP2_MULT * atr_val)
            pos.breakeven_price = pos.entry_price - (ATR_BREAKEVEN_ACTIVATION * atr_val)
            pos.trailing_activation_price = pos.entry_price - (ATR_TRAILING_ACTIVATION * atr_val)

        pos.original_sl_price = pos.sl_price
        pos.trailing_distance = ATR_TRAILING_DISTANCE * atr_val

    # --- Abrir Posicao ---

    def open_position(self, signal: Dict, capital: float) -> Optional[SwingPosition]:
        """Abre uma nova posicao baseada no sinal."""
        symbol = signal["symbol"]
        direction = signal["direction"]

        if symbol in self.positions:
            logger.warning(f"{symbol} ja tem posicao aberta")
            return None

        try:
            self.client.set_leverage(symbol)
            self.client.set_margin_type(symbol)

            price = self.client.get_mark_price(symbol)
            if price <= 0:
                return None

            # Position sizing
            sl_distance = signal.get("sl_distance", signal["atr"] * ATR_SL_MULT)
            risk_amount = capital
            quantity = risk_amount / sl_distance
            notional = quantity * price

            min_notional = self.client.get_min_notional(symbol)
            if notional < min_notional:
                notional = min_notional * 1.1
                quantity = notional / price

            quantity = self.client.adjust_quantity(symbol, quantity)

            # Executar ordem
            side = "BUY" if direction == "LONG" else "SELL"
            order = self.client.place_market_order(symbol, side, quantity)

            if not order:
                logger.error(f"Ordem falhou para {symbol}")
                return None

            # Buscar preco real de fill
            real_price = price
            commission = 0.0
            time.sleep(0.3)
            fill_info = self.client.get_real_fill_price(symbol, order.get("orderId"))
            if fill_info and fill_info.get("avg_price", 0) > 0:
                real_price = fill_info["avg_price"]
                commission = fill_info.get("total_commission", 0)

            exec_qty = float(order.get("executedQty", quantity))
            if exec_qty > 0:
                quantity = exec_qty

            # Recalcular SL/TP com preco real de fill
            atr_val = signal["atr"]
            if direction == "LONG":
                sl_price = real_price - (ATR_SL_MULT * atr_val)
                tp1_price = real_price + (ATR_TP1_MULT * atr_val)
                tp2_price = real_price + (ATR_TP2_MULT * atr_val)
                be_price = real_price + (ATR_BREAKEVEN_ACTIVATION * atr_val)
                trail_act = real_price + (ATR_TRAILING_ACTIVATION * atr_val)
            else:
                sl_price = real_price + (ATR_SL_MULT * atr_val)
                tp1_price = real_price - (ATR_TP1_MULT * atr_val)
                tp2_price = real_price - (ATR_TP2_MULT * atr_val)
                be_price = real_price - (ATR_BREAKEVEN_ACTIVATION * atr_val)
                trail_act = real_price - (ATR_TRAILING_ACTIVATION * atr_val)

            # Criar posicao
            pos = SwingPosition(
                symbol=symbol,
                direction=direction,
                entry_price=real_price,
                current_price=real_price,
                initial_quantity=quantity,
                current_quantity=quantity,
                tp1_quantity=self.client.adjust_quantity(symbol, quantity * TP1_CLOSE_PCT),
                tp2_quantity=self.client.adjust_quantity(symbol, quantity * TP2_CLOSE_PCT),
                sl_price=sl_price,
                original_sl_price=sl_price,
                tp1_price=tp1_price,
                tp2_price=tp2_price,
                breakeven_price=be_price,
                trailing_activation_price=trail_act,
                trailing_distance=ATR_TRAILING_DISTANCE * atr_val,
                atr=atr_val,
                atr_pct=signal.get("atr_pct", 0),
                total_commission=commission,
                created_at=time.time(),
                order_id=order.get("orderId", 0),
                signal_data=signal,
            )
            pos.trailing_quantity = self.client.adjust_quantity(
                symbol, quantity - pos.tp1_quantity - pos.tp2_quantity
            )
            pos.trailing_high = real_price
            pos.trailing_low = real_price

            self.positions[symbol] = pos
            self.save_state()

            # [MELHORIA #7] Colocar STOP_MARKET na exchange
            self.place_stop_market_sl(symbol)

            logger.info(
                f"ENTRADA {direction} {symbol}: {quantity:.4f} @ {format_price(real_price)} | "
                f"SL={format_price(sl_price)} TP1={format_price(tp1_price)} "
                f"TP2={format_price(tp2_price)} | ATR={atr_val:.4f}"
            )

            if self.notifier:
                try:
                    self.notifier.notify_entry(
                        symbol, direction, real_price, quantity, capital, 0
                    )
                except Exception:
                    pass

            return pos

        except Exception as e:
            logger.error(f"Erro ao abrir posicao {symbol}: {e}")
            return None

    # --- Executar TP Parcial ---

    def execute_tp1(self, symbol: str) -> Optional[float]:
        """Fecha 50% da posicao no TP1."""
        pos = self.positions.get(symbol)
        if not pos or pos.tp1_filled:
            return None

        qty = pos.tp1_quantity
        if qty <= 0:
            return None

        try:
            close_side = "SELL" if pos.direction == "LONG" else "BUY"
            order = self.client.place_market_order(symbol, close_side, qty)

            if not order:
                return None

            time.sleep(0.3)
            fill_info = self.client.get_real_fill_price(symbol, order.get("orderId"))
            exit_price = fill_info.get("avg_price", pos.current_price) if fill_info else pos.current_price
            commission = fill_info.get("total_commission", 0) if fill_info else 0

            exec_qty = float(order.get("executedQty", qty))
            if exec_qty > 0:
                qty = exec_qty

            if pos.direction == "LONG":
                pnl = (exit_price - pos.entry_price) * qty
            else:
                pnl = (pos.entry_price - exit_price) * qty
            pnl -= commission

            pos.tp1_filled = True
            pos.current_quantity -= qty
            pos.realized_pnl += pnl
            pos.total_commission += commission
            pos.phase = PositionPhase.TP1_HIT
            self.save_state()

            # Atualizar STOP_MARKET com nova quantidade
            self.place_stop_market_sl(symbol)

            logger.info(
                f"TP1 {symbol}: fechou {qty:.4f} @ {format_price(exit_price)} | "
                f"P&L parcial: {format_pnl(pnl)} USDT | Restante: {pos.current_quantity:.4f}"
            )

            if self.notifier:
                try:
                    self.notifier.notify_close(symbol, "TP1 (50%)", pnl, 0, pos.elapsed_minutes())
                except Exception:
                    pass

            return pnl

        except Exception as e:
            logger.error(f"Erro ao executar TP1 {symbol}: {e}")
            return None

    def execute_tp2(self, symbol: str) -> Optional[float]:
        """Fecha 30% da posicao no TP2."""
        pos = self.positions.get(symbol)
        if not pos or pos.tp2_filled or not pos.tp1_filled:
            return None

        qty = pos.tp2_quantity
        if qty <= 0:
            return None

        try:
            close_side = "SELL" if pos.direction == "LONG" else "BUY"
            order = self.client.place_market_order(symbol, close_side, qty)

            if not order:
                return None

            time.sleep(0.3)
            fill_info = self.client.get_real_fill_price(symbol, order.get("orderId"))
            exit_price = fill_info.get("avg_price", pos.current_price) if fill_info else pos.current_price
            commission = fill_info.get("total_commission", 0) if fill_info else 0

            exec_qty = float(order.get("executedQty", qty))
            if exec_qty > 0:
                qty = exec_qty

            if pos.direction == "LONG":
                pnl = (exit_price - pos.entry_price) * qty
            else:
                pnl = (pos.entry_price - exit_price) * qty
            pnl -= commission

            pos.tp2_filled = True
            pos.current_quantity -= qty
            pos.realized_pnl += pnl
            pos.total_commission += commission
            pos.phase = PositionPhase.TP2_HIT
            self.save_state()

            # Atualizar STOP_MARKET com nova quantidade
            self.place_stop_market_sl(symbol)

            logger.info(
                f"TP2 {symbol}: fechou {qty:.4f} @ {format_price(exit_price)} | "
                f"P&L parcial: {format_pnl(pnl)} USDT | Restante: {pos.current_quantity:.4f}"
            )

            if self.notifier:
                try:
                    self.notifier.notify_close(symbol, "TP2 (30%)", pnl, 0, pos.elapsed_minutes())
                except Exception:
                    pass

            return pnl

        except Exception as e:
            logger.error(f"Erro ao executar TP2 {symbol}: {e}")
            return None

    # --- Fechar Posicao Completa ---

    def close_position(self, symbol: str, reason: str = "manual") -> Optional[float]:
        """Fecha toda a quantidade restante de uma posicao."""
        pos = self.positions.get(symbol)
        if not pos or pos.phase == PositionPhase.CLOSED:
            return None

        try:
            # Cancelar STOP_MARKET se existir
            if pos.sl_order_id > 0:
                try:
                    self.client.cancel_order(symbol, pos.sl_order_id)
                except Exception:
                    pass

            result = self.client.close_position(symbol, pos.direction, pos.current_quantity)

            if result.get("success"):
                time.sleep(0.3)
                fill_info = self.client.get_real_fill_price(symbol, result.get("order_id"))
                exit_price = fill_info.get("avg_price", pos.current_price) if fill_info else pos.current_price
                commission = fill_info.get("total_commission", 0) if fill_info else 0

                if pos.direction == "LONG":
                    pnl = (exit_price - pos.entry_price) * pos.current_quantity
                else:
                    pnl = (pos.entry_price - exit_price) * pos.current_quantity
                pnl -= commission

                total_pnl = pos.realized_pnl + pnl
                pos.phase = PositionPhase.CLOSED

                self.trade_history.append({
                    "symbol": symbol,
                    "direction": pos.direction,
                    "entry_price": pos.entry_price,
                    "exit_price": exit_price,
                    "quantity": pos.initial_quantity,
                    "pnl": total_pnl,
                    "commission": pos.total_commission + commission,
                    "reason": reason,
                    "duration_min": pos.elapsed_minutes(),
                    "tp1_filled": pos.tp1_filled,
                    "tp2_filled": pos.tp2_filled,
                    "trailing_used": pos.trailing_active,
                    "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                })

                logger.info(
                    f"FECHOU {symbol} ({reason}): P&L total = {format_pnl(total_pnl)} USDT | "
                    f"Duracao: {pos.elapsed_minutes():.0f}min | "
                    f"TP1={pos.tp1_filled} TP2={pos.tp2_filled} Trail={pos.trailing_active}"
                )

                if self.notifier:
                    try:
                        self.notifier.notify_close(
                            symbol, reason, total_pnl, 0, pos.elapsed_minutes()
                        )
                    except Exception:
                        pass

                del self.positions[symbol]
                self.save_state()
                return total_pnl
            else:
                logger.error(f"Falha ao fechar {symbol}")
                return None

        except Exception as e:
            logger.error(f"Erro ao fechar {symbol}: {e}")
            return None

    # --- Force Close All ---

    def force_close_all(self, reason: str = "FORCE_CLOSE") -> float:
        """Fecha todas as posicoes com retry."""
        total_pnl = 0.0
        symbols = list(self.positions.keys())

        for symbol in symbols:
            for attempt in range(5):
                try:
                    pnl = self.close_position(symbol, reason)
                    if pnl is not None:
                        total_pnl += pnl
                        break
                except Exception as e:
                    logger.error(f"Force close {symbol} tentativa {attempt+1}: {e}")
                    time.sleep(min(2 ** attempt, 30))
            else:
                logger.critical(f"FORCE CLOSE FALHOU: {symbol}")
                try:
                    self.client.close_all_positions()
                except Exception:
                    pass

        self.clear_state()
        return total_pnl

    # --- Atualizar Precos ---

    def update_all_prices(self):
        for sym, pos in self.positions.items():
            if pos.phase == PositionPhase.CLOSED:
                continue
            try:
                price = self.client.get_mark_price_safe(sym)
                if price > 0:
                    pos.update_pnl(price)
            except Exception:
                pass

    # --- Utilidades ---

    def count_active(self) -> int:
        return sum(1 for p in self.positions.values() if p.phase != PositionPhase.CLOSED)

    def get_total_pnl(self) -> float:
        return sum(
            (p.unrealized_pnl + p.realized_pnl)
            for p in self.positions.values()
        )

    def get_total_exposure(self) -> float:
        return sum(
            p.entry_price * p.current_quantity
            for p in self.positions.values()
            if p.phase != PositionPhase.CLOSED
        )

    def get_all_summaries(self) -> List[Dict]:
        return [p.summary() for p in self.positions.values() if p.phase != PositionPhase.CLOSED]

    def get_positions_summary(self) -> List[Dict]:
        """Alias para get_all_summaries (usado pelo dashboard)."""
        return self.get_all_summaries()

    def get_active_symbols(self) -> List[str]:
        return [s for s, p in self.positions.items() if p.phase != PositionPhase.CLOSED]
