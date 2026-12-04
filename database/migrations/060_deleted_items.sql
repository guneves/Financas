-- Desfazer a exclusao (dono, 2026-12-04): o lancamento ou a compra no cartao
-- excluido fica aqui por alguns minutos, com as linhas dele e as dos
-- comprovantes (`payload`, JSON: {tabela: [linhas]}), para voltar com os
-- mesmos ids. Os arquivos dos comprovantes ficam no disco ate a entrada
-- expirar (services/trash.py).
CREATE TABLE IF NOT EXISTS deleted_items (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL,
    deleted_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_deleted_items_user ON deleted_items (user_id, deleted_at);
