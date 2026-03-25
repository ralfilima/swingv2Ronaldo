"""
main.py - Swing Trading Bot v2.1

Menu interativo com:
  [#10] Limite diario de lucro configuravel
  [#12] Alavancagem interativa no menu
  Dashboard melhorado com barra de progresso do target
  Loop com sync forcada cada 30s
  Cooldowns por simbolo visiveis
  FIX: Todos os metodos referenciados existem corretamente
"""

import os
import sys
import time
import signal
from datetime import datetime
from collections import deque
from typing import Optional

from config import (
    BINANCE_API_KEY, BINANCE_API_SECRET,
    BINANCE_TESTNET_API_KEY, BINANCE_TESTNET_API_SECRET,
    MAX_POSITIONS, LEVERAGE,
    TIMEFRAME_TREND, TIMEFRAME_ENTRY,
    ATR_SL_MULT, ATR_TP1_MULT, ATR_TP2_MULT,
    TP1_CLOSE_PCT, TP2_CLOSE_PCT,
    ATR_BREAKEVEN_ACTIVATION, ATR_TRAILING_ACTIVATION, ATR_TRAILING_DISTANCE,
    DAILY_DRAWDOWN_LIMIT, GLOBAL_DRAWDOWN_LIMIT,
    MAX_CONSECUTIVE_LOSSES, PAUSE_AFTER_LOSSES_MIN,
    MAX_EXPOSURE_PCT, RISK_PER_TRADE_PCT,
    PRICE_UPDATE_INTERVAL, POSITION_CHECK_INTERVAL,
    SIGNAL_SCAN_INTERVAL, TRAILING_UPDATE_INTERVAL,
    DASHBOARD_INTERVAL, SYNC_INTERVAL, BALANCE_UPDATE_INTERVAL,
    PENDING_CHECK_INTERVAL,
    TRADING_HOURS_ENABLED, TRADING_HOUR_START, TRADING_HOUR_END,
    USE_LIMIT_ORDERS, LIMIT_ORDER_TIMEOUT,
    USE_STOP_MARKET_SL,
    load_user_config, save_user_config,
)
from binance_client import BinanceClientWrapper
from strategy_engine import scan_for_signals
from position_manager import PositionManager, PositionPhase
from risk_manager import RiskManager
from telegram_notifier import TelegramNotifier
from utils.logger import logger
from utils.helpers import format_price, format_pnl


# ============================================
# CORES ANSI
# ============================================
class C:
    RESET = "\033[0m"
    BOLD = "\033[1m"
    DIM = "\033[2m"
    RED = "\033[91m"
    GREEN = "\033[92m"
    YELLOW = "\033[93m"
    BLUE = "\033[94m"
    MAGENTA = "\033[95m"
    CYAN = "\033[96m"
    WHITE = "\033[97m"
    BG_RED = "\033[41m"
    BG_GREEN = "\033[42m"
    BG_YELLOW = "\033[43m"
    BG_BLUE = "\033[44m"


# ============================================
# CONSTANTES VISUAIS
# ============================================
VERSION = "v2.1"

BANNER = f"""
{C.CYAN}{'='*72}
{C.BOLD}
   ███████╗██╗    ██╗██╗███╗   ██╗ ██████╗     ██████╗  ██████╗ ████████╗
   ██╔════╝██║    ██║██║████╗  ██║██╔════╝     ██╔══██╗██╔═══██╗╚══██╔══╝
   ███████╗██║ █╗ ██║██║██╔██╗ ██║██║  ███╗    ██████╔╝██║   ██║   ██║
   ╚════██║██║███╗██║██║██║╚██╗██║██║   ██║    ██╔══██╗██║   ██║   ██║
   ███████║╚███╔███╔╝██║██║ ╚████║╚██████╔╝    ██████╔╝╚██████╔╝   ██║
   ╚══════╝ ╚══╝╚══╝ ╚═╝╚═╝  ╚═══╝ ╚═════╝     ╚═════╝  ╚═════╝    ╚═╝
{C.RESET}
{C.CYAN}  Swing Trading Bot {VERSION} | Trend 1h + Pullback 15m
{'='*72}{C.RESET}
"""

DISCLAIMER = f"""
{C.YELLOW}  ⚠  AVISO DE RISCO
  {'─'*68}
  Este bot opera com dinheiro real em mercados de alta volatilidade.
  Perdas significativas podem ocorrer. Use por sua conta e risco.
  Recomendado: comece na TESTNET ate validar a estrategia.
  {'─'*68}{C.RESET}
"""

# Log de acoes (deque circular)
action_log = deque(maxlen=20)


def log_action(msg: str, color: str = C.WHITE):
    """Adiciona acao ao log visual."""
    ts = datetime.now().strftime("%H:%M:%S")
    action_log.append(f"{C.DIM}{ts}{C.RESET} {color}{msg}{C.RESET}")
    logger.info(msg)


# ============================================
# SELECAO DE MODO
# ============================================

def select_mode() -> bool:
    """Seleciona Testnet ou Real."""
    print(f"\n{C.BOLD}  SELECIONE O MODO{C.RESET}")
    print(f"  {'─'*50}")
    print(f"  {C.GREEN}[1]{C.RESET} TESTNET (simulacao - sem risco)")
    print(f"  {C.RED}[2]{C.RESET} CONTA REAL (dinheiro real)")
    print()

    while True:
        choice = input(f"  {C.CYAN}Escolha (1/2): {C.RESET}").strip()
        if choice == "1":
            print(f"\n  {C.GREEN}✓ Modo TESTNET selecionado{C.RESET}")
            return True
        elif choice == "2":
            print(f"\n  {C.RED}⚠  ATENCAO: Modo CONTA REAL{C.RESET}")
            confirm = input(f"  {C.RED}Digite CONFIRMO para continuar: {C.RESET}").strip()
            if confirm == "CONFIRMO":
                print(f"\n  {C.RED}✓ Modo CONTA REAL ativado{C.RESET}")
                return False
            print(f"  {C.YELLOW}Cancelado. Voltando...{C.RESET}")
        else:
            print(f"  {C.YELLOW}Opcao invalida{C.RESET}")


# ============================================
# MENU PRINCIPAL
# ============================================

def show_menu(is_testnet: bool, risk_mgr: Optional[RiskManager] = None):
    """Mostra menu principal."""
    mode_str = f"{C.GREEN}TESTNET{C.RESET}" if is_testnet else f"{C.RED}REAL{C.RESET}"

    lev_str = ""
    target_str = ""
    max_pos_str = ""
    if risk_mgr:
        lev_str = f" | Alav: {risk_mgr.active_leverage}x"
        max_pos_str = f" | Max Pos: {risk_mgr.active_max_positions}"
        if risk_mgr.daily_profit_target > 0:
            target_str = f" | Target: ${risk_mgr.daily_profit_target:.2f}"
        else:
            target_str = " | Target: OFF"

    print(f"\n{C.CYAN}{'='*72}{C.RESET}")
    print(f"  {C.BOLD}MENU PRINCIPAL{C.RESET}  [{mode_str}]{lev_str}{max_pos_str}{target_str}")
    print(f"{C.CYAN}{'='*72}{C.RESET}")
    print(f"  {C.GREEN}[1]{C.RESET} Iniciar Bot (modo automatico)")
    print(f"  {C.BLUE}[2]{C.RESET} Ver saldo e posicoes")
    print(f"  {C.BLUE}[3]{C.RESET} Scan de sinais (preview)")
    print(f"  {C.BLUE}[4]{C.RESET} Configuracoes atuais")
    print(f"  {C.YELLOW}[5]{C.RESET} Definir limite de lucro diario")
    print(f"  {C.YELLOW}[6]{C.RESET} Alterar alavancagem")
    print(f"  {C.YELLOW}[7]{C.RESET} Alterar max posicoes")
    print(f"  {C.RED}[8]{C.RESET} Fechar TODAS as posicoes")
    print(f"  {C.MAGENTA}[9]{C.RESET} Trocar modo (Testnet/Real)")
    print(f"  {C.DIM}[0]{C.RESET} Sair")
    print(f"{C.CYAN}{'─'*72}{C.RESET}")


# ============================================
# DASHBOARD
# ============================================

def render_dashboard(
    pos_manager: PositionManager,
    risk_mgr: RiskManager,
    is_testnet: bool,
    status: str,
    last_scan: str,
):
    """Renderiza dashboard completo no terminal."""
    try:
        os.system('cls' if os.name == 'nt' else 'clear')
    except Exception:
        print("\n" * 50)

    mode_str = f"{C.GREEN}TESTNET{C.RESET}" if is_testnet else f"{C.RED}REAL{C.RESET}"
    now_str = datetime.now().strftime("%d/%m/%Y %H:%M:%S")

    stats = risk_mgr.get_stats()

    # === HEADER ===
    print(f"{C.CYAN}{'='*72}{C.RESET}")
    print(f"  {C.BOLD}SWING BOT {VERSION}{C.RESET}  [{mode_str}]  "
          f"{C.DIM}{now_str}{C.RESET}  "
          f"Status: {C.BOLD}{status}{C.RESET}")
    print(f"{C.CYAN}{'='*72}{C.RESET}")

    # === CAPITAL ===
    try:
        bal = stats.get("balance", 0)
        initial = stats.get("initial_balance", 0)
        daily_pnl = stats.get("daily_pnl", 0)
        total_pnl = stats.get("total_pnl", 0)
        lev = stats.get("active_leverage", LEVERAGE)
        max_pos = stats.get("active_max_positions", MAX_POSITIONS)

        print(f"\n  {C.BOLD}CAPITAL{C.RESET}  Alav: {C.CYAN}{lev}x{C.RESET}  Max Pos: {C.CYAN}{max_pos}{C.RESET}")
        print(f"  {'─'*68}")
        print(f"  Saldo: {C.BOLD}{bal:>10.2f}{C.RESET} USDT  |  "
              f"Inicial: {initial:>10.2f} USDT")
        print(f"  P&L Dia: {_color_pnl(daily_pnl):>20}  |  "
              f"P&L Total: {_color_pnl(total_pnl)}")
    except Exception:
        print(f"  {C.DIM}Erro ao carregar capital{C.RESET}")

    # === LIMITE DE LUCRO DIARIO ===
    try:
        target = stats.get("daily_profit_target", 0)
        if target > 0:
            target_pct = stats.get("profit_target_pct", 0)
            daily_pnl = stats.get("daily_pnl", 0)
            bar = _progress_bar(max(0, target_pct), 100, 30, C.GREEN, C.YELLOW)
            reached = " ✓ ATINGIDO!" if daily_pnl >= target else ""
            print(f"\n  {C.BOLD}META DIARIA{C.RESET}  ${target:.2f}")
            print(f"  {'─'*68}")
            print(f"  [{bar}] {target_pct:>5.1f}%  "
                  f"({_color_pnl(daily_pnl)} / ${target:.2f})"
                  f"{C.GREEN}{reached}{C.RESET}")
    except Exception:
        pass

    # === RISCO ===
    try:
        daily_dd = stats.get("daily_dd_pct", 0)
        global_dd = stats.get("global_dd_pct", 0)
        consec = stats.get("consecutive_losses", 0)
        is_paused = stats.get("is_paused", False)
        pause_min = stats.get("pause_remaining_min", 0)
        cooldowns = stats.get("active_cooldowns", 0)

        print(f"\n  {C.BOLD}RISCO{C.RESET}")
        print(f"  {'─'*68}")

        dd_bar_d = _progress_bar(daily_dd, DAILY_DRAWDOWN_LIMIT * 100, 20, C.GREEN, C.RED)
        dd_bar_g = _progress_bar(global_dd, GLOBAL_DRAWDOWN_LIMIT * 100, 20, C.GREEN, C.RED)

        print(f"  DD Dia:    [{dd_bar_d}] {daily_dd:>5.1f}% / {DAILY_DRAWDOWN_LIMIT*100:.0f}%  |  "
              f"DD Global: [{dd_bar_g}] {global_dd:>5.1f}% / {GLOBAL_DRAWDOWN_LIMIT*100:.0f}%")
        print(f"  Perdas Consec: {consec}/{MAX_CONSECUTIVE_LOSSES}", end="")
        if is_paused:
            print(f"  |  {C.YELLOW}PAUSA: {pause_min:.0f}min restantes{C.RESET}", end="")
        if cooldowns > 0:
            print(f"  |  {C.MAGENTA}Cooldowns: {cooldowns} simbolos{C.RESET}", end="")
        print()
    except Exception:
        pass

    # === ESTATISTICAS ===
    try:
        total_t = stats.get("total_trades", 0)
        win = stats.get("winning", 0)
        lose = stats.get("losing", 0)
        wr = stats.get("win_rate", 0)
        best = stats.get("best_trade", 0)
        worst = stats.get("worst_trade", 0)

        print(f"\n  {C.BOLD}ESTATISTICAS{C.RESET}  Ultimo scan: {last_scan}")
        print(f"  {'─'*68}")
        print(f"  Trades: {total_t}  |  "
              f"Win: {C.GREEN}{win}{C.RESET}  Lose: {C.RED}{lose}{C.RESET}  |  "
              f"Win Rate: {C.BOLD}{wr:.1f}%{C.RESET}  |  "
              f"Melhor: {_color_pnl(best)}  Pior: {_color_pnl(worst)}")
    except Exception:
        pass

    # === POSICOES ===
    try:
        positions = pos_manager.get_positions_summary()
        active = [p for p in positions if p.get("phase") != "CLOSED"]

        print(f"\n  {C.BOLD}POSICOES ({len(active)}/{stats.get('active_max_positions', MAX_POSITIONS)}){C.RESET}")
        print(f"  {'─'*68}")

        if active:
            print(f"  {'Simbolo':<12} {'Dir':>5} {'Fase':>8} {'Entry':>10} "
                  f"{'Atual':>10} {'P&L':>10} {'P&L%':>7} {'SL':>10}")
            print(f"  {'─'*12} {'─'*5} {'─'*8} {'─'*10} {'─'*10} {'─'*10} {'─'*7} {'─'*10}")

            for p in active:
                sym = p.get("symbol", "???")[:12]
                direction = p.get("direction", "?")
                phase = p.get("phase", "?")
                entry = p.get("entry_price", 0)
                current = p.get("current_price", 0)
                pnl = p.get("unrealized_pnl", 0)
                pnl_pct = p.get("pnl_pct", 0)
                sl = p.get("sl_price", 0)

                dir_color = C.GREEN if direction == "LONG" else C.RED
                phase_color = C.CYAN
                if phase in ("TP1_HIT", "TP2_HIT"):
                    phase_color = C.GREEN
                elif phase == "TRAILING":
                    phase_color = C.MAGENTA
                elif phase == "BREAKEVEN":
                    phase_color = C.YELLOW

                pnl_bar = _pnl_bar(pnl_pct, 16)

                print(f"  {sym:<12} {dir_color}{direction:>5}{C.RESET} "
                      f"{phase_color}{phase:>8}{C.RESET} "
                      f"{entry:>10.4f} {current:>10.4f} "
                      f"{_color_pnl(pnl):>20} {pnl_pct:>+6.2f}% "
                      f"{sl:>10.4f}")
                print(f"  {'':>12} {pnl_bar}")
        else:
            print(f"  {C.DIM}  Nenhuma posicao aberta. Aguardando sinais...{C.RESET}")
    except Exception as e:
        print(f"  {C.DIM}  Erro ao carregar posicoes: {e}{C.RESET}")

    # === COOLDOWNS ATIVOS ===
    try:
        cooldown_dict = risk_mgr.get_active_cooldowns()
        if cooldown_dict:
            print(f"\n  {C.BOLD}COOLDOWNS{C.RESET}")
            print(f"  {'─'*68}")
            for sym, mins in sorted(cooldown_dict.items()):
                print(f"  {C.MAGENTA}{sym:<14}{C.RESET} bloqueado por {mins:.0f}min")
    except Exception:
        pass

    # === LOG DE ACOES ===
    try:
        print(f"\n  {C.BOLD}ULTIMAS ACOES{C.RESET}")
        print(f"  {'─'*68}")
        if action_log:
            for entry in list(action_log)[-8:]:
                print(f"  {entry}")
        else:
            print(f"  {C.DIM}  Nenhuma acao registrada{C.RESET}")
    except Exception:
        pass

    # === CIRCUIT BREAKER STATUS ===
    try:
        cb = pos_manager.client.get_circuit_status()
        cb_state = cb.get("estado", "?")
        cb_fails = cb.get("falhas", 0)
        if cb_state != "FECHADO" or cb_fails > 0:
            print(f"\n  {C.BOLD}CIRCUIT BREAKER{C.RESET}")
            print(f"  {'─'*68}")
            cb_color = C.GREEN if cb_state == "FECHADO" else C.RED
            print(f"  Estado: {cb_color}{cb_state}{C.RESET}  |  Falhas: {cb_fails}")
    except Exception:
        pass

    # === HORARIO DE TRADING ===
    try:
        if TRADING_HOURS_ENABLED:
            from datetime import timezone
            utc_now = datetime.now(timezone.utc).hour
            in_hours = TRADING_HOUR_START <= utc_now < TRADING_HOUR_END
            hours_str = f"{TRADING_HOUR_START:02d}:00-{TRADING_HOUR_END:02d}:00 UTC"
            status_h = f"{C.GREEN}ATIVO{C.RESET}" if in_hours else f"{C.RED}FORA DO HORARIO{C.RESET}"
            print(f"\n  {C.DIM}Horario de trading: {hours_str} [{status_h}{C.DIM}]{C.RESET}")
    except Exception:
        pass

    print(f"\n  {C.DIM}Ctrl+C para voltar ao menu  |  "
          f"Trend {TIMEFRAME_TREND} + Entry {TIMEFRAME_ENTRY}  |  "
          f"SL {ATR_SL_MULT}x ATR  TP1 {ATR_TP1_MULT}x  TP2 {ATR_TP2_MULT}x{C.RESET}")
    print(f"{C.CYAN}{'='*72}{C.RESET}")


def _color_pnl(pnl: float) -> str:
    if pnl >= 0:
        return f"{C.GREEN}{pnl:>+.2f}{C.RESET}"
    return f"{C.RED}{pnl:>+.2f}{C.RESET}"


def _progress_bar(value: float, max_val: float, width: int, color_ok: str, color_danger: str) -> str:
    if max_val <= 0:
        return " " * width
    ratio = min(abs(value) / max_val, 1.0)
    filled = int(ratio * width)
    color = color_danger if ratio >= 0.7 else color_ok
    bar = f"{color}{'█' * filled}{C.DIM}{'░' * (width - filled)}{C.RESET}"
    return bar


def _pnl_bar(pnl_pct: float, width: int) -> str:
    half = width // 2
    if pnl_pct >= 0:
        filled = min(int(pnl_pct / 5 * half), half)
        return f"{C.DIM}{'░' * half}{C.RESET}{C.GREEN}{'█' * filled}{C.DIM}{'░' * (half - filled)}{C.RESET}"
    else:
        filled = min(int(abs(pnl_pct) / 5 * half), half)
        return f"{C.DIM}{'░' * (half - filled)}{C.RED}{'█' * filled}{C.RESET}{C.DIM}{'░' * half}{C.RESET}"


# ============================================
# FUNCOES DO MENU
# ============================================

def show_balance(client):
    """Mostra saldo e posicoes."""
    try:
        balance = client.get_balance()
        positions = client.get_open_positions()
        print(f"\n{C.BOLD}  SALDO E POSICOES{C.RESET}")
        print(f"  {'─'*50}")
        print(f"  Saldo USDT: {C.GREEN}{balance:.2f}{C.RESET}")
        print(f"  Posicoes abertas: {len(positions)}")
        for p in positions:
            pnl = p.get("unrealized_pnl", 0)
            pnl_str = _color_pnl(pnl)
            print(f"    {p['symbol']:>12} {p['side']:>5} | "
                  f"Qty: {p['quantity']:.4f} | Entry: {p['entry_price']:.4f} | "
                  f"P&L: {pnl_str}")
        if not positions:
            print(f"  {C.DIM}Nenhuma posicao aberta{C.RESET}")
    except Exception as e:
        print(f"  {C.RED}Erro: {e}{C.RESET}")
    input(f"\n  {C.DIM}Pressione Enter para voltar...{C.RESET}")


def show_scan_preview(client):
    """Preview de sinais sem executar."""
    print(f"\n{C.BOLD}  SCAN DE SINAIS (Preview){C.RESET}")
    print(f"  {'─'*50}")
    print(f"  {C.DIM}Escaneando mercado...{C.RESET}")
    try:
        signals = scan_for_signals(client, [])
        if signals:
            for i, s in enumerate(signals[:10], 1):
                dir_color = C.GREEN if s["direction"] == "LONG" else C.RED
                print(f"  {i}. {dir_color}{s['direction']:>5}{C.RESET} {s['symbol']:<14} | "
                      f"RSI={s['rsi']:.1f} ATR%={s['atr_pct']*100:.2f}% "
                      f"Vol={s['volume_ratio']:.1f}x | "
                      f"SL={s['sl_price']:.4f} TP1={s['tp1_price']:.4f} TP2={s['tp2_price']:.4f}")
        else:
            print(f"  {C.YELLOW}Nenhum sinal encontrado no momento{C.RESET}")
    except Exception as e:
        print(f"  {C.RED}Erro: {e}{C.RESET}")
    input(f"\n  {C.DIM}Pressione Enter para voltar...{C.RESET}")


def show_config(risk_mgr: RiskManager):
    """Mostra configuracoes atuais."""
    print(f"\n{C.BOLD}  CONFIGURACOES ATUAIS{C.RESET}")
    print(f"  {'─'*50}")
    print(f"  {'Parametro':<35} {'Valor':>15}")
    print(f"  {'─'*35} {'─'*15}")

    lev = risk_mgr.active_leverage
    max_pos = risk_mgr.active_max_positions
    target = risk_mgr.daily_profit_target

    configs = [
        ("Max Posicoes", f"{max_pos} (interativo)"),
        ("Alavancagem", f"{lev}x (interativo)"),
        ("Limite Lucro Diario", f"${target:.2f}" if target > 0 else "OFF"),
        ("Risco por Trade", f"{RISK_PER_TRADE_PCT*100:.1f}%"),
        ("Exposicao Max", f"{MAX_EXPOSURE_PCT*100:.0f}%"),
        ("Timeframe Tendencia", TIMEFRAME_TREND),
        ("Timeframe Entrada", TIMEFRAME_ENTRY),
        ("SL (ATR mult)", f"{ATR_SL_MULT}x"),
        ("TP1 (ATR mult)", f"{ATR_TP1_MULT}x ({TP1_CLOSE_PCT*100:.0f}%)"),
        ("TP2 (ATR mult)", f"{ATR_TP2_MULT}x ({TP2_CLOSE_PCT*100:.0f}%)"),
        ("Breakeven", f"+{ATR_BREAKEVEN_ACTIVATION}x ATR"),
        ("Trailing Ativacao", f"+{ATR_TRAILING_ACTIVATION}x ATR"),
        ("Trailing Distancia", f"{ATR_TRAILING_DISTANCE}x ATR"),
        ("DD Diario Limite", f"{DAILY_DRAWDOWN_LIMIT*100:.0f}%"),
        ("DD Global Limite", f"{GLOBAL_DRAWDOWN_LIMIT*100:.0f}%"),
        ("Max Perdas Consec", str(MAX_CONSECUTIVE_LOSSES)),
        ("Pausa apos Perdas", f"{PAUSE_AFTER_LOSSES_MIN}min"),
        ("Ordens Limitadas", "SIM" if USE_LIMIT_ORDERS else "NAO"),
        ("Timeout Limite", f"{LIMIT_ORDER_TIMEOUT}s"),
        ("SL via STOP_MARKET", "SIM" if USE_STOP_MARKET_SL else "NAO"),
        ("Horario Trading", f"{TRADING_HOUR_START:02d}-{TRADING_HOUR_END:02d} UTC" if TRADING_HOURS_ENABLED else "24h"),
    ]
    for name, val in configs:
        print(f"  {name:<35} {str(val):>15}")
    input(f"\n  {C.DIM}Pressione Enter para voltar...{C.RESET}")


def set_daily_profit_target(risk_mgr: RiskManager):
    """[MELHORIA #10] Menu para definir limite de lucro diario."""
    print(f"\n{C.BOLD}  DEFINIR LIMITE DE LUCRO DIARIO{C.RESET}")
    print(f"  {'─'*50}")

    current = risk_mgr.daily_profit_target
    if current > 0:
        print(f"  Limite atual: {C.GREEN}${current:.2f}{C.RESET}")
    else:
        print(f"  Limite atual: {C.DIM}DESABILITADO{C.RESET}")

    print(f"\n  Quando o P&L diario atingir este valor,")
    print(f"  o bot para de abrir novas posicoes.")
    print(f"\n  Exemplos: 50 = $50/dia, 100 = $100/dia, 0 = desabilitar")

    try:
        value = input(f"\n  {C.CYAN}Valor em USDT (0=desabilitar): {C.RESET}").strip()
        target = float(value)
        risk_mgr.set_daily_profit_target(target)
        if target > 0:
            print(f"\n  {C.GREEN}✓ Limite definido: ${target:.2f}/dia{C.RESET}")
            print(f"  {C.DIM}O bot parara de abrir posicoes ao atingir este lucro.{C.RESET}")
        else:
            print(f"\n  {C.YELLOW}✓ Limite de lucro desabilitado{C.RESET}")
    except ValueError:
        print(f"  {C.RED}Valor invalido{C.RESET}")
    input(f"\n  {C.DIM}Pressione Enter para voltar...{C.RESET}")


def set_leverage_interactive(risk_mgr: RiskManager, client: Optional[BinanceClientWrapper] = None):
    """[MELHORIA #12] Menu para alterar alavancagem."""
    print(f"\n{C.BOLD}  ALTERAR ALAVANCAGEM{C.RESET}")
    print(f"  {'─'*50}")
    print(f"  Alavancagem atual: {C.CYAN}{risk_mgr.active_leverage}x{C.RESET}")
    print(f"\n  {C.YELLOW}⚠  Maior alavancagem = maior risco e maior retorno{C.RESET}")
    print(f"  {C.DIM}Recomendado: 2x-5x para swing trading{C.RESET}")
    print(f"\n  Opcoes rapidas: [1] 2x  [2] 3x  [3] 5x  [4] 10x  [5] Personalizado")

    try:
        choice = input(f"\n  {C.CYAN}Escolha: {C.RESET}").strip()
        lev_map = {"1": 2, "2": 3, "3": 5, "4": 10}
        if choice in lev_map:
            new_lev = lev_map[choice]
        elif choice == "5":
            val = input(f"  {C.CYAN}Alavancagem (1-125): {C.RESET}").strip()
            new_lev = int(val)
        else:
            print(f"  {C.YELLOW}Opcao invalida{C.RESET}")
            input(f"\n  {C.DIM}Pressione Enter para voltar...{C.RESET}")
            return

        risk_mgr.set_leverage(new_lev)
        print(f"\n  {C.GREEN}✓ Alavancagem definida: {new_lev}x{C.RESET}")
        print(f"  {C.DIM}Sera aplicada nas proximas posicoes abertas.{C.RESET}")
    except (ValueError, TypeError):
        print(f"  {C.RED}Valor invalido{C.RESET}")
    input(f"\n  {C.DIM}Pressione Enter para voltar...{C.RESET}")


def set_max_positions_interactive(risk_mgr: RiskManager):
    """Menu para alterar max posicoes."""
    print(f"\n{C.BOLD}  ALTERAR MAX POSICOES{C.RESET}")
    print(f"  {'─'*50}")
    print(f"  Max posicoes atual: {C.CYAN}{risk_mgr.active_max_positions}{C.RESET}")
    print(f"\n  {C.DIM}Recomendado: 2-5 para swing trading{C.RESET}")

    try:
        val = input(f"\n  {C.CYAN}Novo max posicoes (1-20): {C.RESET}").strip()
        new_max = int(val)
        risk_mgr.set_max_positions(new_max)
        print(f"\n  {C.GREEN}✓ Max posicoes definido: {risk_mgr.active_max_positions}{C.RESET}")
    except (ValueError, TypeError):
        print(f"  {C.RED}Valor invalido{C.RESET}")
    input(f"\n  {C.DIM}Pressione Enter para voltar...{C.RESET}")


# ============================================
# LOOP PRINCIPAL DO BOT
# ============================================

def run_bot(client: BinanceClientWrapper, risk_mgr: RiskManager, is_testnet: bool):
    """Loop principal do bot com todas as melhorias."""
    notifier = TelegramNotifier()
    pos_manager = PositionManager(client, notifier)

    # Inicializar
    try:
        balance = client.get_balance()
        risk_mgr.initialize(balance)
        log_action(f"Saldo inicial: {balance:.2f} USDT", C.CYAN)
        log_action(f"Alavancagem: {risk_mgr.active_leverage}x | Max Pos: {risk_mgr.active_max_positions}", C.CYAN)
        if risk_mgr.daily_profit_target > 0:
            log_action(f"Meta diaria: ${risk_mgr.daily_profit_target:.2f}", C.GREEN)
    except Exception as e:
        print(f"  {C.RED}Erro ao conectar: {e}{C.RESET}")
        input(f"  {C.DIM}Pressione Enter para voltar...{C.RESET}")
        return

    # Carregar estado e sincronizar
    pos_manager.load_state()
    try:
        pos_manager.sync_with_exchange(force=True)
        log_action("Sincronizado com exchange", C.CYAN)
    except Exception as e:
        log_action(f"Sync falhou: {e}", C.YELLOW)

    # Notificar inicio
    try:
        mode = "TESTNET" if is_testnet else "REAL"
        notifier.send_message(
            f"🤖 Swing Bot {VERSION} iniciado\n"
            f"Modo: {mode}\n"
            f"Saldo: {balance:.2f} USDT\n"
            f"Alavancagem: {risk_mgr.active_leverage}x\n"
            f"Meta: {'$'+f'{risk_mgr.daily_profit_target:.2f}' if risk_mgr.daily_profit_target > 0 else 'OFF'}"
        )
    except Exception:
        pass

    # Timers
    last_price_update = 0
    last_position_check = 0
    last_signal_scan = 0
    last_trailing_update = 0
    last_dashboard = 0
    last_balance_update = 0
    last_sync = 0
    last_pending_check = 0
    last_scan_str = "---"
    status = "Operando"
    running = True

    def handle_interrupt(sig, frame):
        nonlocal running
        running = False

    old_handler = signal.signal(signal.SIGINT, handle_interrupt)

    try:
        while running:
            now = time.time()

            # === 1. ATUALIZAR PRECOS ===
            if now - last_price_update >= PRICE_UPDATE_INTERVAL:
                last_price_update = now
                try:
                    pos_manager.update_all_prices()
                except Exception as e:
                    logger.debug(f"Erro update precos: {e}")

            # === 2. VERIFICAR SL / TP / BREAKEVEN ===
            if now - last_position_check >= POSITION_CHECK_INTERVAL:
                last_position_check = now
                try:
                    for sym in list(pos_manager.positions.keys()):
                        pos = pos_manager.positions.get(sym)
                        if not pos or pos.phase == PositionPhase.CLOSED:
                            continue
                        if pos.pending_order:
                            continue

                        price = pos.current_price
                        if price <= 0:
                            continue

                        # Stop Loss
                        if pos.check_sl(price):
                            log_action(f"STOP LOSS {sym} @ {format_price(price)}", C.RED)
                            pnl = pos_manager.close_position(sym, "STOP_LOSS")
                            if pnl is not None:
                                risk_mgr.record_trade(pnl, sym)
                                log_action(f"SL {sym}: {format_pnl(pnl)} USDT", C.RED)
                                try:
                                    notifier.send_message(
                                        f"🔴 STOP LOSS {sym}\n"
                                        f"P&L: {pnl:+.2f} USDT"
                                    )
                                except Exception:
                                    pass
                            continue

                        # TP1 (50%)
                        if pos.check_tp1(price):
                            log_action(f"TP1 {sym} @ {format_price(price)}", C.GREEN)
                            pnl = pos_manager.execute_tp1(sym)
                            if pnl is not None:
                                log_action(f"TP1 {sym}: +{pnl:.2f} USDT ({TP1_CLOSE_PCT*100:.0f}% fechado)", C.GREEN)
                                try:
                                    notifier.send_message(
                                        f"🟢 TP1 {sym}\n"
                                        f"P&L parcial: +{pnl:.2f} USDT\n"
                                        f"Fechado: {TP1_CLOSE_PCT*100:.0f}%"
                                    )
                                except Exception:
                                    pass

                        # TP2 (30%)
                        if sym in pos_manager.positions:
                            pos = pos_manager.positions[sym]
                            if pos.check_tp2(price):
                                log_action(f"TP2 {sym} @ {format_price(price)}", C.GREEN)
                                pnl = pos_manager.execute_tp2(sym)
                                if pnl is not None:
                                    remaining_pct = (1 - TP1_CLOSE_PCT - TP2_CLOSE_PCT) * 100
                                    log_action(f"TP2 {sym}: +{pnl:.2f} USDT ({remaining_pct:.0f}% restante trailing)", C.GREEN)
                                    try:
                                        notifier.send_message(
                                            f"🟢 TP2 {sym}\n"
                                            f"P&L parcial: +{pnl:.2f} USDT\n"
                                            f"Restante: {remaining_pct:.0f}% em trailing"
                                        )
                                    except Exception:
                                        pass

                        # Breakeven
                        if sym in pos_manager.positions:
                            pos = pos_manager.positions[sym]
                            if pos.check_breakeven(price):
                                log_action(f"BREAKEVEN {sym}: SL -> {format_price(pos.sl_price)}", C.CYAN)
                                # Atualizar STOP_MARKET na exchange
                                pos_manager.update_stop_market_sl(sym, pos.sl_price)
                                try:
                                    notifier.send_message(
                                        f"🔵 BREAKEVEN {sym}\n"
                                        f"SL movido para: {pos.sl_price:.4f}"
                                    )
                                except Exception:
                                    pass

                except Exception as e:
                    logger.error(f"Erro check posicoes: {e}")

            # === 3. TRAILING STOP UPDATE ===
            if now - last_trailing_update >= TRAILING_UPDATE_INTERVAL:
                last_trailing_update = now
                try:
                    for sym in list(pos_manager.positions.keys()):
                        pos = pos_manager.positions.get(sym)
                        if not pos or pos.phase == PositionPhase.CLOSED:
                            continue
                        if pos.pending_order:
                            continue
                        price = pos.current_price
                        if price <= 0:
                            continue

                        old_trailing_stop = pos.trailing_stop_price
                        hit = pos.update_trailing(price)

                        if hit:
                            log_action(f"TRAILING HIT {sym} @ {format_price(price)}", C.MAGENTA)
                            pnl = pos_manager.close_position(sym, "TRAILING_STOP")
                            if pnl is not None:
                                risk_mgr.record_trade(pnl, sym)
                                log_action(f"Trail {sym}: {format_pnl(pnl)} USDT", C.MAGENTA)
                                try:
                                    notifier.send_message(
                                        f"🟣 TRAILING STOP {sym}\n"
                                        f"P&L: {pnl:+.2f} USDT"
                                    )
                                except Exception:
                                    pass
                        elif pos.trailing_active and pos.trailing_stop_price != old_trailing_stop:
                            # Trailing stop moved - update exchange order
                            pos_manager.update_stop_market_sl(sym, pos.trailing_stop_price)

                except Exception as e:
                    logger.error(f"Erro trailing: {e}")

            # === 4. VERIFICAR ORDENS PENDENTES ===
            if now - last_pending_check >= PENDING_CHECK_INTERVAL:
                last_pending_check = now
                try:
                    pos_manager.check_pending_orders()
                except Exception as e:
                    logger.debug(f"Erro check pending: {e}")

            # === 5. SYNC FORCADA COM EXCHANGE [MELHORIA #11] ===
            if now - last_sync >= SYNC_INTERVAL:
                last_sync = now
                try:
                    pos_manager.sync_with_exchange()
                except Exception as e:
                    logger.debug(f"Erro sync: {e}")

            # === 6. SCAN DE SINAIS E ENTRADAS ===
            if now - last_signal_scan >= SIGNAL_SCAN_INTERVAL:
                last_signal_scan = now
                last_scan_str = datetime.now().strftime("%H:%M:%S")
                try:
                    active = pos_manager.count_active()
                    exposure = pos_manager.get_total_exposure()
                    can_open, reason = risk_mgr.can_open_position(active, exposure)

                    if can_open:
                        existing = pos_manager.get_active_symbols()
                        signals = scan_for_signals(client, existing, risk_mgr)

                        if signals:
                            slots = risk_mgr.active_max_positions - active
                            opened = 0
                            for sig in signals:
                                if opened >= slots:
                                    break

                                # [MELHORIA #5] Verificar cooldown do simbolo
                                can_sym, sym_reason = risk_mgr.can_open_symbol(sig["symbol"])
                                if not can_sym:
                                    log_action(f"Skip {sig['symbol']}: {sym_reason}", C.DIM)
                                    continue

                                # Calcular position size com alavancagem interativa
                                balance = risk_mgr.current_balance
                                sizing = risk_mgr.calculate_position_size(
                                    balance, sig["atr"], sig["entry_price"]
                                )
                                if sizing["valid"]:
                                    # Configurar alavancagem no simbolo
                                    try:
                                        client.set_leverage(sig["symbol"], risk_mgr.active_leverage)
                                    except Exception:
                                        pass

                                    pos = pos_manager.open_position(sig, sizing["risk_amount"])
                                    if pos:
                                        opened += 1
                                        dir_color = C.GREEN if pos.direction == "LONG" else C.RED
                                        log_action(
                                            f"ENTRADA {pos.direction} {pos.symbol} @ {format_price(pos.entry_price)} "
                                            f"SL={format_price(pos.sl_price)} TP1={format_price(pos.tp1_price)}",
                                            dir_color
                                        )
                                        try:
                                            notifier.send_message(
                                                f"{'🟢' if pos.direction == 'LONG' else '🔴'} "
                                                f"ENTRADA {pos.direction} {pos.symbol}\n"
                                                f"Preco: {pos.entry_price:.4f}\n"
                                                f"SL: {pos.sl_price:.4f}\n"
                                                f"TP1: {pos.tp1_price:.4f} | TP2: {pos.tp2_price:.4f}"
                                            )
                                        except Exception:
                                            pass
                                        time.sleep(0.5)
                            if opened == 0:
                                log_action("Scan: sinais filtrados por cooldown/sizing", C.DIM)
                        else:
                            log_action("Scan: nenhum sinal", C.DIM)
                    else:
                        if "Pausa" in reason or "SHUTDOWN" in reason:
                            status = reason[:30]
                        elif "Limite lucro" in reason:
                            status = f"{C.GREEN}Meta atingida!{C.RESET}"
                        log_action(f"Bloqueado: {reason[:60]}", C.YELLOW)

                except Exception as e:
                    logger.error(f"Erro scan: {e}")
                    log_action(f"Erro scan: {str(e)[:40]}", C.RED)

            # === 7. ATUALIZAR SALDO ===
            if now - last_balance_update >= BALANCE_UPDATE_INTERVAL:
                last_balance_update = now
                try:
                    bal = client.get_balance_safe()
                    if bal > 0:
                        risk_mgr.update_balance(bal)
                except Exception:
                    pass

            # === 8. DASHBOARD ===
            if now - last_dashboard >= DASHBOARD_INTERVAL:
                last_dashboard = now
                try:
                    active = pos_manager.count_active()
                    if risk_mgr.shutdown_requested:
                        status = f"{C.RED}SHUTDOWN{C.RESET}"
                    elif time.time() < risk_mgr.pause_until:
                        remaining = (risk_mgr.pause_until - time.time()) / 60
                        status = f"{C.YELLOW}Pausa ({remaining:.0f}min){C.RESET}"
                    elif risk_mgr.daily_profit_target > 0 and risk_mgr.daily_pnl >= risk_mgr.daily_profit_target:
                        status = f"{C.GREEN}Meta diaria atingida! Aguardando...{C.RESET}"
                    elif active > 0:
                        status = f"Operando ({active} pos)"
                    else:
                        status = "Aguardando sinais"

                    render_dashboard(pos_manager, risk_mgr, is_testnet, status, last_scan_str)
                except Exception as e:
                    logger.debug(f"Erro dashboard: {e}")

            # === 9. SHUTDOWN CHECK ===
            if risk_mgr.shutdown_requested:
                log_action("SHUTDOWN: Drawdown global atingido!", C.RED)
                logger.critical("SHUTDOWN: Drawdown global atingido!")
                try:
                    pos_manager.force_close_all("GLOBAL_DRAWDOWN")
                except Exception:
                    pass
                try:
                    notifier.send_message(
                        f"🚨 SHUTDOWN AUTOMATICO\n"
                        f"Drawdown global atingido!\n"
                        f"Todas as posicoes foram fechadas."
                    )
                except Exception:
                    pass
                break

            time.sleep(1)

    except KeyboardInterrupt:
        pass
    finally:
        signal.signal(signal.SIGINT, old_handler)
        pos_manager.save_state()
        print(f"\n  {C.YELLOW}Bot pausado. Posicoes mantidas.{C.RESET}")
        input(f"  {C.DIM}Pressione Enter para voltar ao menu...{C.RESET}")


# ============================================
# MAIN
# ============================================

def main():
    os.system('cls' if os.name == 'nt' else 'clear')
    print(BANNER)
    print(DISCLAIMER)

    is_testnet = select_mode()
    client = None
    risk_mgr = RiskManager()

    while True:
        # Conectar se necessario
        if client is None:
            try:
                if is_testnet:
                    key = BINANCE_TESTNET_API_KEY
                    secret = BINANCE_TESTNET_API_SECRET
                else:
                    key = BINANCE_API_KEY
                    secret = BINANCE_API_SECRET

                if not key or not secret:
                    print(f"  {C.RED}Chaves API nao configuradas no .env{C.RESET}")
                    print(f"  {C.YELLOW}Configure {'BINANCE_TESTNET_' if is_testnet else 'BINANCE_'}API_KEY e API_SECRET{C.RESET}")
                    input(f"  {C.DIM}Pressione Enter...{C.RESET}")
                    continue

                client = BinanceClientWrapper(key, secret, is_testnet)
                balance = client.get_balance()
                risk_mgr.initialize(balance)
                print(f"  {C.GREEN}Conectado! Saldo: {balance:.2f} USDT{C.RESET}")
                print(f"  {C.CYAN}Alavancagem: {risk_mgr.active_leverage}x | "
                      f"Max Pos: {risk_mgr.active_max_positions} | "
                      f"Meta: {'$'+f'{risk_mgr.daily_profit_target:.2f}' if risk_mgr.daily_profit_target > 0 else 'OFF'}{C.RESET}")
            except Exception as e:
                print(f"  {C.RED}Erro de conexao: {e}{C.RESET}")
                client = None
                input(f"  {C.DIM}Pressione Enter...{C.RESET}")
                continue

        show_menu(is_testnet, risk_mgr)
        choice = input(f"  {C.CYAN}Escolha: {C.RESET}").strip()

        if choice == "1":
            run_bot(client, risk_mgr, is_testnet)
        elif choice == "2":
            show_balance(client)
        elif choice == "3":
            show_scan_preview(client)
        elif choice == "4":
            show_config(risk_mgr)
        elif choice == "5":
            set_daily_profit_target(risk_mgr)
        elif choice == "6":
            set_leverage_interactive(risk_mgr, client)
        elif choice == "7":
            set_max_positions_interactive(risk_mgr)
        elif choice == "8":
            confirm = input(f"  {C.RED}Fechar TODAS as posicoes? (s/n): {C.RESET}").strip().lower()
            if confirm == "s":
                closed = client.close_all_positions()
                print(f"  {C.GREEN}{closed} posicoes fechadas{C.RESET}")
            input(f"  {C.DIM}Pressione Enter...{C.RESET}")
        elif choice == "9":
            is_testnet = select_mode()
            client = None
        elif choice == "0":
            print(f"\n  {C.YELLOW}Encerrando...{C.RESET}")
            sys.exit(0)
        else:
            print(f"  {C.YELLOW}Opcao invalida{C.RESET}")
            time.sleep(1)


if __name__ == "__main__":
    main()
