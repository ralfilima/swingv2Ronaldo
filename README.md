# Swing Trading Bot v2.1 - Binance Futures

Bot automatizado de swing trading para Binance Futures com tendencia em 1h e pullback em 15m.

## Funcionalidades

### Estrategia
- **Tendencia**: EMA 20/50 no grafico de 1h
- **Entrada**: Pullback na EMA 20 do grafico de 15m com confirmacao RSI e Bollinger Bands
- **Take Profit Parcial**: TP1 (50% da posicao) + TP2 (30%) + Trailing (20%)
- **Stop Loss**: Baseado em ATR com STOP_MARKET na exchange
- **Breakeven**: Automatico apos +0.5x ATR de lucro
- **Trailing Stop**: Dinamico baseado em ATR, ativa apos +1.0x ATR

### 12 Melhorias Implementadas
1. **Timeout de ordens limite**: 15 minutos (config: `LIMIT_ORDER_TIMEOUT = 900`)
2. **Filtro de horario UTC**: Configuravel (config: `TRADING_HOURS_ENABLED`, `TRADING_HOUR_START`, `TRADING_HOUR_END`)
3. **Sincronizacao forcada**: A cada 30 segundos com a exchange (config: `SYNC_INTERVAL = 30`)
4. **Drawdown global**: Ajustado para 20% (config: `GLOBAL_DRAWDOWN_LIMIT = 0.20`)
5. **Cooldown por simbolo**: 30 minutos apos perda (config: `SYMBOL_COOLDOWN_MIN`)
6. **ATR maximo**: Reduzido de 2.5% para 2.0% (config: `MAX_ATR_PCT = 0.020`)
7. **STOP_MARKET para SL**: Com fallback para STOP e SL por software (config: `USE_STOP_MARKET_SL`)
8. **Trailing stop dinamico**: Baseado em ATR (config: `ATR_TRAILING_ACTIVATION`, `ATR_TRAILING_DISTANCE`)
9. **Breakeven automatico**: Apos +0.5x ATR (config: `ATR_BREAKEVEN_ACTIVATION`)
10. **Limite diario de lucro**: Configuravel e interativo via menu
11. **Alavancagem interativa**: Configuravel via menu com persistencia
12. **Persistencia de configuracoes**: Salvas em `data/user_config.json`

### Melhorias Adicionais
- **Circuit Breaker**: Protege contra falhas consecutivas da API (10 falhas -> abre, 60s para recovery)
- **Retry com backoff**: Tentativas automaticas em erros temporarios (3 tentativas, backoff exponencial)
- **Logging estruturado**: Logs em arquivo (`logs/swing_bot_YYYYMMDD.log`) + console
- **Estado persistente**: Posicoes salvas em `data/positions_state.json`
- **Notificacoes Telegram**: Entradas, saidas, TP parciais, breakeven, trailing, eventos de risco
- **Dashboard interativo**: Menu completo com barras de progresso, P&L, posicoes, cooldowns

### Sincronizacao Robusta
- Reconciliacao automatica entre posicoes locais e exchange a cada 30s
- Posicoes orfas na exchange sao adicionadas ao controle local (com SL/TP calculados)
- Posicoes locais sem correspondencia na exchange sao removidas
- Quantidades divergentes sao corrigidas automaticamente

## Instalacao

### Pre-requisitos
- Python 3.8+
- Conta Binance com API habilitada para Futures
- (Opcional) Bot Telegram para notificacoes

### Passos

```bash
# 1. Clonar/copiar o projeto
cd binance_swing_bot_v2

# 2. Instalar dependencias
pip install -r requirements.txt

# 3. Configurar credenciais
cp .env.example .env
# Editar .env com suas chaves

# 4. Executar
python main.py
```

## Configuracao

### Arquivo `.env`

```env
# Binance Real
BINANCE_API_KEY=sua_api_key
BINANCE_API_SECRET=sua_api_secret

# Binance Testnet (recomendado para testes)
BINANCE_TESTNET_API_KEY=sua_testnet_key
BINANCE_TESTNET_API_SECRET=sua_testnet_secret

# Modo (true = testnet)
USE_TESTNET=true

# Telegram (opcional)
TELEGRAM_BOT_TOKEN=seu_bot_token
TELEGRAM_CHAT_ID=seu_chat_id

# Risco
RISK_PER_TRADE_PCT=0.005
MAX_POSITIONS=3
LEVERAGE=2
```

### Configuracoes Interativas (via Menu)
- **Opcao 5**: Definir limite de lucro diario (para de abrir posicoes ao atingir)
- **Opcao 6**: Alterar alavancagem (aplicada nas proximas entradas)
- **Opcao 7**: Alterar max posicoes simultaneas

Estas configuracoes sao persistidas em `data/user_config.json`.

## Estrutura do Projeto

```
binance_swing_bot_v2/
├── main.py                 # Entry point + menu interativo + dashboard
├── config.py               # Todas as configuracoes + user_config
├── binance_client.py       # Wrapper Binance com Circuit Breaker + Retry
├── strategy_engine.py      # Estrategia: tendencia 1h + pullback 15m
├── position_manager.py     # Gestao de posicoes + SL/TP/BE/Trailing
├── risk_manager.py         # Gestao de risco + cooldowns + sizing
├── telegram_notifier.py    # Notificacoes Telegram
├── utils/
│   ├── logger.py           # Logging estruturado
│   └── helpers.py          # Funcoes utilitarias
├── data/                   # Dados persistentes (criado automaticamente)
│   ├── positions_state.json
│   ├── daily_stats.json
│   └── user_config.json
├── logs/                   # Logs diarios
├── requirements.txt
├── .env.example
└── README.md
```

## Gestao de Risco

| Parametro | Valor Padrao | Descricao |
|---|---|---|
| Risco por Trade | 0.5% do saldo | Perda maxima por operacao |
| Max Posicoes | 3 (interativo) | Posicoes simultaneas |
| Exposicao Maxima | 60% | Do saldo * alavancagem |
| DD Diario | 5% | Pausa de 1h se atingido |
| DD Global | 20% | Shutdown automatico |
| Max Perdas Consec | 3 | Pausa de 30min |
| Cooldown/Simbolo | 30min | Apos perda no simbolo |

## Stop Loss e Take Profit (ATR)

| Nivel | Multiplicador ATR | Acao |
|---|---|---|
| Stop Loss | 1.5x | Fecha 100% |
| Breakeven | +0.5x | Move SL para entrada |
| TP1 | 1.5x | Fecha 50% |
| Trailing | +1.0x (ativacao) | Ativa trailing stop |
| TP2 | 3.0x | Fecha 30% |
| Trailing | 1.0x (distancia) | 20% restante |

## Correcoes de Bugs (v2.1)

- **FIX**: Metodos `check_sl()`, `check_tp1()`, `check_tp2()`, `check_breakeven()`, `update_trailing()` adicionados a `SwingPosition`
- **FIX**: Metodo `check_pending_orders()` adicionado a `PositionManager`
- **FIX**: Metodo `get_positions_summary()` adicionado a `PositionManager`
- **FIX**: Metodo `send_message()` adicionado a `TelegramNotifier`
- **FIX**: Atributos `today_str`, `shutdown_requested`, `pause_until` inicializados no `RiskManager`
- **FIX**: Erro APIError -4120 corrigido com validacao de `stop_price > 0` e fallback STOP/software
- **FIX**: Sincronizacao robusta - posicoes orfas sao adicionadas ao controle local em vez de fechadas
- **FIX**: Cache de suporte a STOP_MARKET por simbolo para evitar chamadas repetidas

## Avisos

⚠ **RISCO**: Este bot opera em mercados de alta volatilidade. Perdas significativas podem ocorrer.

⚠ **TESTNET**: Sempre teste extensivamente na testnet antes de usar com dinheiro real.

⚠ **MONITORAMENTO**: Mesmo em modo automatico, monitore regularmente o bot e as posicoes.
