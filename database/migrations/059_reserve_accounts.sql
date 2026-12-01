-- Conta Reserva (dono, 2026-11-30): o dinheiro guardado para emergencia ou para
-- uma compra (o Tesouro Reserva do Banco do Brasil) nao e investimento nem saldo
-- para gastar. Uma conta marcada aqui fica fora do "Saldo em conta" e dos
-- aportes: o Inicio a mostra a parte, e a ida e a volta do banco sao
-- transferencias (services/reserve.py). Uma coluna, e nao um tipo novo: o CHECK
-- de accounts.type (007) so muda reconstruindo a tabela, e as FKs ON DELETE
-- SET NULL das transactions apagariam as contas dos lancamentos.
ALTER TABLE accounts ADD COLUMN is_reserve INTEGER NOT NULL DEFAULT 0 CHECK (is_reserve IN (0, 1));
