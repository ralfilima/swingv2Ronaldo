"""
risk_manager.py - Gestao de Risco Swing v2.1

Melhorias:
  [#4]  Drawdown global 20%
  [#5]  Cooldown por simbolo apos perda
  [#10] Limite diario de lucro configuravel e interativo
  [#12] Alavancagem interativa (via user_config)
"""

import time
import json
import os
from datetime import datetime, date
from typing import Dict, List, Optional, Tuple

from config import (
    RISK_PER_TRADE_PCT, MAX_POSITIONS, LEVERAGE,
    MAX_EXPOSURE_PCT,
    ATR_SL_MULT,
    DAILY_DRAWDOWN_LIMIT, GLOBAL_DRAWDOWN_LIMIT,
    MAX_CONSECUTIVE_LOSSES, PAUSE_AFTER_LOSSES_MIN, PAUSE_AFTER_DRAWDOWN_MIN,
    SYMBOL_COOLDOWN_MIN,
    DATA_DIR, DAILY_FILE,
    load_user_config, save_user_config,
)
from utils.logger import logger


class RiskManager:
    """Gestao de risco centralizada."""

    def __init__(self):
        self.initial_balance = 0.0
        self.current_balance = 0.0
        self.daily_start_balance = 0.0
        self.daily_pnl = 0.0
        self.total_pnl = 0.0
        self.consecutive_losses = 0
        self.total_trades = 0
        self.winning_trades = 0
        self.losing_trades = 0
        self.best_trade = 0.0
        self.worst_trade = 0.0
        self.today_str = date.today().isoformat()
        self.pause_until = 0.0
        self.shutdown_requested = False
        self.symbol_cooldowns: Dict[str, float] = {}  # symbol -> timestamp ate quando bloqueado

        # [MELHORIA #10] Limite diario de lucro
        self.daily_profit_target = 0.0

        # [MELHORIA #12] Alavancagem interativa
        self.active_leverage = LEVERAGE
        self.active_max_positions = MAX_POSITIONS

        # Carregar user config
        self._load_user_config()
        self._load_daily()

    def _load_user_config(self):
        """Carrega configuracoes interativas do usuario."""
        try:
            uc = load_user_config()
            self.daily_profit_target = uc.get("daily_profit_target", 0.0)
            self.active_leverage = uc.get("leverage", LEVERAGE)
            self.active_max_positions = uc.get("max_positions", MAX_POSITIONS)
        except Exception:
            pass

    def _save_user_config(self):
        """Salva configuracoes interativas."""
        save_user_config({
            "daily_profit_target": self.daily_profit_target,
            "leverage": self.active_leverage,
            "max_positions": self.active_max_positions,
        })

    def set_daily_profit_target(self, target: float):
        """Define limite diario de lucro (0 = desabilitado)."""
        self.daily_profit_target = max(0, target)
        self._save_user_config()
        if target > 0:
            logger.info(f"Limite diario de lucro definido: ${target:.2f}")
        else:
            logger.info("Limite diario de lucro DESABILITADO")

    def set_leverage(self, leverage: int):
        """Define alavancagem interativa."""
        self.active_leverage = max(1, min(leverage, 125))
        self._save_user_config()
        logger.info(f"Alavancagem definida: {self.active_leverage}x")

    def set_max_positions(self, max_pos: int):
        """Define max posicoes interativo."""
        self.active_max_positions = max(1, min(max_pos, 20))
        self._save_user_config()
        logger.info(f"Max posicoes definido: {self.active_max_positions}")

    # ============================================
    # COOLDOWN POR SIMBOLO [MELHORIA #5]
    # ============================================

    def add_symbol_cooldown(self, symbol: str):
        """Adiciona cooldown para um simbolo apos perda."""
        self.symbol_cooldowns[symbol] = time.time() + (SYMBOL_COOLDOWN_MIN * 60)
        logger.info(f"Cooldown {symbol}: bloqueado por {SYMBOL_COOLDOWN_MIN}min")

    def is_symbol_on_cooldown(self, symbol: str) -> bool:
        """Verifica se simbolo esta em cooldown."""
        if symbol not in self.symbol_cooldowns:
            return False
        if time.time() >= self.symbol_cooldowns[symbol]:
            del self.symbol_cooldowns[symbol]
            return False
        return True

    def get_symbol_cooldown_remaining(self, symbol: str) -> float:
        """Retorna minutos restantes de cooldown."""
        if symbol not in self.symbol_cooldowns:
            return 0
        remaining = (self.symbol_cooldowns[symbol] - time.time()) / 60
        return max(0, remaining)

    def get_active_cooldowns(self) -> Dict[str, float]:
        """Retorna todos os cooldowns ativos com minutos restantes."""
        now = time.time()
        active = {}
        expired = []
        for sym, until in self.symbol_cooldowns.items():
            if now >= until:
                expired.append(sym)
            else:
                active[sym] = (until - now) / 60
        for sym in expired:
            del self.symbol_cooldowns[sym]
        return active

    # ============================================
    # PERSISTENCIA DIARIA
    # ============================================

    def _load_daily(self):
        """Carrega stats do dia."""
        try:
            if os.path.exists(DAILY_FILE):
                with open(DAILY_FILE, "r") as f:
                    data = json.load(f)
                saved_date = data.get("date", "")
                if saved_date == date.today().isoformat():
                    self.daily_pnl = data.get("daily_pnl", 0)
                    self.daily_start_balance = data.get("daily_start_balance", 0)
                    self.consecutive_losses = data.get("consecutive_losses", 0)
                    self.total_trades = data.get("total_trades", 0)
                    self.winning_trades = data.get("winning_trades", 0)
                    self.losing_trades = data.get("losing_trades", 0)
                    self.best_trade = data.get("best_trade", 0)
                    self.worst_trade = data.get("worst_trade", 0)
                    self.total_pnl = data.get("total_pnl", 0)
                    logger.info(f"Stats do dia carregadas: P&L={self.daily_pnl:.2f}")
        except Exception as e:
            logger.warning(f"Erro ao carregar stats diarias: {e}")

    def _save_daily(self):
        """Salva stats do dia."""
        try:
            data = {
                "date": date.today().isoformat(),
                "daily_pnl": self.daily_pnl,
                "daily_start_balance": self.daily_start_balance,
                "consecutive_losses": self.consecutive_losses,
                "total_trades": self.total_trades,
                "winning_trades": self.winning_trades,
                "losing_trades": self.losing_trades,
                "best_trade": self.best_trade,
                "worst_trade": self.worst_trade,
                "total_pnl": self.total_pnl,
            }
            with open(DAILY_FILE, "w") as f:
                json.dump(data, f, indent=2)
        except Exception:
            pass

    def initialize(self, balance: float):
        """Inicializa com saldo atual."""
        self.current_balance = balance
        if self.initial_balance <= 0:
            self.initial_balance = balance
        today = date.today().isoformat()
        if self.today_str != today:
            self.today_str = today
            if self.daily_start_balance <= 0:
                self.daily_start_balance = balance
                self.daily_pnl = 0.0
        if self.daily_start_balance <= 0:
            self.daily_start_balance = balance
        logger.info(
            f"Risk Manager: saldo={balance:.2f} | "
            f"P&L dia={self.daily_pnl:.2f} | "
            f"Perdas consec={self.consecutive_losses} | "
            f"Alavancagem={self.active_leverage}x | "
            f"Limite lucro={'$'+f'{self.daily_profit_target:.2f}' if self.daily_profit_target > 0 else 'OFF'}"
        )

    def update_balance(self, balance: float):
        """Atualiza saldo atual."""
        self.current_balance = balance

    # ============================================
    # POSITION SIZING
    # ============================================

    def calculate_position_size(self, balance: float, atr: float, price: float) -> Dict:
        """
        Calcula tamanho da posicao baseado em risco fixo por ATR.
        Usa alavancagem interativa.
        """
        result = {
            "quantity": 0,
            "risk_amount": 0,
            "notional": 0,
            "sl_distance": 0,
            "valid": False,
            "reason": "",
        }

        if balance <= 0 or atr <= 0 or price <= 0:
            result["reason"] = "Dados invalidos"
            return result

        risk_amount = balance * RISK_PER_TRADE_PCT
        sl_distance = atr * ATR_SL_MULT

        if sl_distance <= 0:
            result["reason"] = "SL distance zero"
            return result

        quantity = risk_amount / sl_distance
        notional = quantity * price

        # Cap: nocional maximo por posicao (usa alavancagem interativa)
        max_notional_per_pos = (balance * MAX_EXPOSURE_PCT * self.active_leverage) / self.active_max_positions
        if notional > max_notional_per_pos:
            quantity = max_notional_per_pos / price
            notional = quantity * price

        result["quantity"] = quantity
        result["risk_amount"] = risk_amount
        result["notional"] = notional
        result["sl_distance"] = sl_distance
        result["valid"] = True
        return result

    # ============================================
    # VALIDACAO PRE-TRADE
    # ============================================

    def can_open_position(
        self, active_positions: int, total_exposure: float
    ) -> Tuple[bool, str]:
        """Verifica se e seguro abrir nova posicao."""

        # 1. Shutdown
        if self.shutdown_requested:
            return False, "Bot em shutdown por drawdown global"

        # 2. Pausa ativa
        if time.time() < self.pause_until:
            remaining = (self.pause_until - time.time()) / 60
            return False, f"Pausa ativa ({remaining:.0f}min restantes)"

        # 3. Max posicoes (interativo)
        if active_positions >= self.active_max_positions:
            return False, f"Max posicoes ({active_positions}/{self.active_max_positions})"

        # 4. Exposicao maxima (usa alavancagem interativa)
        if self.current_balance > 0:
            exposure_pct = total_exposure / (self.current_balance * self.active_leverage)
            if exposure_pct >= MAX_EXPOSURE_PCT:
                return False, f"Exposicao max ({exposure_pct*100:.1f}%)"

        # 5. [MELHORIA #10] Limite diario de lucro
        if self.daily_profit_target > 0 and self.daily_pnl >= self.daily_profit_target:
            return False, f"Limite lucro diario atingido (${self.daily_pnl:.2f} >= ${self.daily_profit_target:.2f})"

        # 6. Drawdown diario
        if self.daily_start_balance > 0 and self.daily_pnl < 0:
            daily_dd = -self.daily_pnl / self.daily_start_balance
            if daily_dd >= DAILY_DRAWDOWN_LIMIT:
                self.pause_until = time.time() + (PAUSE_AFTER_DRAWDOWN_MIN * 60)
                return False, f"DD diario {daily_dd*100:.1f}% -> pausa {PAUSE_AFTER_DRAWDOWN_MIN}min"

        # 7. Drawdown global
        if self.initial_balance > 0:
            global_dd = (self.initial_balance - self.current_balance) / self.initial_balance
            if global_dd >= GLOBAL_DRAWDOWN_LIMIT:
                self.shutdown_requested = True
                return False, f"DRAWDOWN GLOBAL {global_dd*100:.1f}% -> SHUTDOWN"

        # 8. Perdas consecutivas
        if self.consecutive_losses >= MAX_CONSECUTIVE_LOSSES:
            if time.time() < self.pause_until:
                remaining = (self.pause_until - time.time()) / 60
                return False, f"Pausa por {self.consecutive_losses} perdas ({remaining:.0f}min)"
            else:
                self.consecutive_losses = 0

        return True, "OK"

    def can_open_symbol(self, symbol: str) -> Tuple[bool, str]:
        """[MELHORIA #5] Verifica se simbolo especifico pode ser operado."""
        if self.is_symbol_on_cooldown(symbol):
            remaining = self.get_symbol_cooldown_remaining(symbol)
            return False, f"Cooldown {symbol} ({remaining:.0f}min)"
        return True, "OK"

    # ============================================
    # REGISTRO DE TRADE
    # ============================================

    def record_trade(self, pnl: float, symbol: str = ""):
        """Registra resultado de um trade."""
        self.total_trades += 1
        self.daily_pnl += pnl
        self.total_pnl += pnl

        if pnl >= 0:
            self.winning_trades += 1
            self.consecutive_losses = 0
            if pnl > self.best_trade:
                self.best_trade = pnl
        else:
            self.losing_trades += 1
            self.consecutive_losses += 1
            if pnl < self.worst_trade:
                self.worst_trade = pnl
            # [MELHORIA #5] Cooldown no simbolo que deu perda
            if symbol:
                self.add_symbol_cooldown(symbol)
            # Verificar pausa por perdas consecutivas
            if self.consecutive_losses >= MAX_CONSECUTIVE_LOSSES:
                self.pause_until = time.time() + (PAUSE_AFTER_LOSSES_MIN * 60)
                logger.warning(
                    f"PAUSA: {self.consecutive_losses} perdas consecutivas -> "
                    f"pausa de {PAUSE_AFTER_LOSSES_MIN}min"
                )

        self._save_daily()

    # ============================================
    # METRICAS
    # ============================================

    def get_stats(self) -> Dict:
        """Retorna estatisticas completas."""
        win_rate = (self.winning_trades / self.total_trades * 100) if self.total_trades > 0 else 0
        daily_dd_pct = 0
        if self.daily_start_balance > 0 and self.daily_pnl < 0:
            daily_dd_pct = -self.daily_pnl / self.daily_start_balance * 100
        global_dd_pct = 0
        if self.initial_balance > 0:
            global_dd_pct = max(0, (self.initial_balance - self.current_balance) / self.initial_balance * 100)

        is_paused = time.time() < self.pause_until
        pause_remaining = max(0, (self.pause_until - time.time()) / 60) if is_paused else 0

        # Progresso do limite diario
        profit_target_pct = 0
        if self.daily_profit_target > 0:
            profit_target_pct = min(100, max(0, self.daily_pnl / self.daily_profit_target * 100))

        return {
            "total_trades": self.total_trades,
            "winning": self.winning_trades,
            "losing": self.losing_trades,
            "win_rate": win_rate,
            "daily_pnl": self.daily_pnl,
            "total_pnl": self.total_pnl,
            "best_trade": self.best_trade,
            "worst_trade": self.worst_trade,
            "consecutive_losses": self.consecutive_losses,
            "daily_dd_pct": daily_dd_pct,
            "global_dd_pct": global_dd_pct,
            "is_paused": is_paused,
            "pause_remaining_min": pause_remaining,
            "shutdown": self.shutdown_requested,
            "balance": self.current_balance,
            "initial_balance": self.initial_balance,
            # Novos campos
            "daily_profit_target": self.daily_profit_target,
            "profit_target_pct": profit_target_pct,
            "active_leverage": self.active_leverage,
            "active_max_positions": self.active_max_positions,
            "active_cooldowns": len(self.get_active_cooldowns()),
        }
