"""
telegram_notifier.py - Notificacoes Telegram Swing v2.0

Suporta:
  - Notificacoes de entrada, saida, TP parcial, breakeven, trailing
  - Eventos de risco
  - Resumo diario
  - Metodo send_message como alias para send
"""

import requests
from config import TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
from utils.logger import logger


class TelegramNotifier:
    def __init__(self):
        self.enabled = bool(TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID)
        if self.enabled:
            logger.info("Telegram habilitado")
        else:
            logger.info("Telegram desabilitado (sem token/chat_id)")

    def send(self, text: str):
        if not self.enabled:
            return
        try:
            url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
            requests.post(url, json={
                "chat_id": TELEGRAM_CHAT_ID,
                "text": text,
                "parse_mode": "HTML",
            }, timeout=10)
        except Exception as e:
            logger.debug(f"Telegram erro: {e}")

    def send_message(self, text: str):
        """Alias para send() - usado pelo main.py."""
        self.send(text)

    def notify_entry(self, symbol, direction, price, qty, risk, leverage):
        self.send(
            f"<b>ENTRADA {direction}</b>\n"
            f"Simbolo: {symbol}\n"
            f"Preco: {price:.4f}\n"
            f"Quantidade: {qty:.4f}\n"
            f"Risco: {risk:.2f} USDT\n"
            f"Alavancagem: {leverage}x"
        )

    def notify_close(self, symbol, reason, pnl, balance, duration):
        emoji = "+" if pnl >= 0 else ""
        self.send(
            f"<b>SAIDA - {reason}</b>\n"
            f"Simbolo: {symbol}\n"
            f"P&L: {emoji}{pnl:.2f} USDT\n"
            f"Duracao: {duration:.0f}min"
        )

    def notify_tp_partial(self, symbol, tp_level, pnl, remaining_pct):
        self.send(
            f"<b>TP{tp_level} PARCIAL</b>\n"
            f"Simbolo: {symbol}\n"
            f"P&L parcial: +{pnl:.2f} USDT\n"
            f"Restante: {remaining_pct:.0f}%"
        )

    def notify_breakeven(self, symbol, new_sl):
        self.send(
            f"<b>BREAKEVEN ATIVADO</b>\n"
            f"Simbolo: {symbol}\n"
            f"Novo SL: {new_sl:.4f}"
        )

    def notify_trailing(self, symbol, stop_price):
        self.send(
            f"<b>TRAILING ATIVO</b>\n"
            f"Simbolo: {symbol}\n"
            f"Stop: {stop_price:.4f}"
        )

    def notify_risk_event(self, event, details):
        self.send(f"<b>RISCO: {event}</b>\n{details}")

    def notify_daily_summary(self, stats):
        self.send(
            f"<b>RESUMO DIARIO</b>\n"
            f"Trades: {stats.get('total_trades', 0)}\n"
            f"Win Rate: {stats.get('win_rate', 0):.1f}%\n"
            f"P&L Dia: {stats.get('daily_pnl', 0):.2f} USDT\n"
            f"Saldo: {stats.get('balance', 0):.2f} USDT"
        )

    def test(self):
        self.send("Swing Bot: Teste de conexao OK")
