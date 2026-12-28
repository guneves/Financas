"""Banco SQLite: conexao, migrations versionadas e backups.

`init_db()` aplica, em ordem, os arquivos de `database/migrations` que ainda
nao constam em `schema_migrations`. Os backups automaticos seguem
`finance-AAAAMMDD-HHMMSS.*` e so esses entram na retencao.
"""

import json
import os
import re
import shutil
import sqlite3
import time
import uuid
import zipfile
from datetime import datetime, timezone

from config import (
    ATTACHMENTS_DIR,
    AUTO_BACKUP_MIN_INTERVAL_HOURS,
    AUTO_BACKUP_ON_BOOT,
    BACKUP_RETENTION_DAYS,
    DATABASE_BACKUP_DIR,
    DATABASE_PATH,
    MIGRATIONS_DIR,
    SQLITE_BUSY_TIMEOUT_MS,
)
from applog import get_logger
from dates import local_now

logger = get_logger(__name__)


# So os arquivos gerados automaticamente entram na rotacao. Backups com nome
# proprio (ex.: "finance-before-normalized-investments-*.db") sao marcos feitos
# a mao e nunca sao apagados pela retencao.
BACKUP_FILE_PATTERN = re.compile(r"^finance-\d{8}-\d{6}\.(db|sql|zip)$")

# Comprovantes nao entram no zip (um ano de fotos x 7 zips diarios): o backup
# mantem um espelho, uma copia so de cada arquivo. Um comprovante apagado sai
# do espelho para uma pasta datada e fica la pela mesma retencao dos zips.
ATTACHMENTS_MIRROR_NAME = "attachments"
ATTACHMENTS_REMOVED_NAME = "attachments-removed"
REMOVED_DAY_PATTERN = re.compile(r"^\d{8}$")


def get_db():
    database_dir = os.path.dirname(os.path.abspath(DATABASE_PATH))
    if database_dir:
        os.makedirs(database_dir, exist_ok=True)
    conn = sqlite3.connect(DATABASE_PATH, timeout=SQLITE_BUSY_TIMEOUT_MS / 1000)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute(f"PRAGMA busy_timeout = {SQLITE_BUSY_TIMEOUT_MS}")
    # Vale por conexao, nao fica no arquivo: sem isto cada gravacao espera um
    # fsync (FULL). Em WAL, NORMAL nao corrompe o banco.
    conn.execute("PRAGMA synchronous = NORMAL")
    # O LIKE do SQLite so ignora caixa em ASCII: "ÁGUA" nao casava com "água".
    conn.create_function("casefold", 1, _casefold, deterministic=True)
    return conn


def _casefold(value):
    return None if value is None else str(value).casefold()


def begin_write(conn):
    """Abre ja a transacao de escrita desta conexao (BEGIN IMMEDIATE).

    O sqlite3 do Python so abre a transacao no primeiro INSERT/UPDATE/DELETE: o
    que uma rota le antes disso nao esta protegido, e dois pedidos simultaneos
    leem o mesmo estado e gravam os dois (a fatura paga duas vezes). Quem
    confere e depois grava chama isto antes de conferir: o segundo pedido espera
    o commit do primeiro (ate o busy_timeout) e le o que ele deixou. Com a
    transacao ja aberta, nao faz nada. O `with get_db()` fecha como sempre.
    """
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")


def configure_sqlite_database(conn):
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute(f"PRAGMA busy_timeout = {SQLITE_BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA synchronous = NORMAL")
    try:
        conn.execute("PRAGMA journal_mode = WAL")
    except sqlite3.DatabaseError as exc:
        logger.warning(f"Nao foi possivel ativar WAL no SQLite: {exc}")


def migration_version(filename):
    stem = filename.rsplit(".", 1)[0]
    return stem.split("_", 1)[0]


def sql_literal(value):
    return "'" + str(value).replace("'", "''") + "'"


def migration_files():
    if not os.path.isdir(MIGRATIONS_DIR):
        raise RuntimeError(f"Diretorio de migrations nao encontrado: {MIGRATIONS_DIR}")

    files = [
        filename
        for filename in os.listdir(MIGRATIONS_DIR)
        if filename.lower().endswith(".sql")
    ]
    return sorted(files)


def ensure_migrations_table(conn):
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        )
        """
    )


def applied_migration_versions(conn):
    rows = conn.execute("SELECT version FROM schema_migrations").fetchall()
    return {row["version"] for row in rows}


def init_db():
    with get_db() as conn:
        configure_sqlite_database(conn)
        ensure_migrations_table(conn)
        applied_versions = applied_migration_versions(conn)

        for filename in migration_files():
            version = migration_version(filename)
            if version in applied_versions:
                continue

            migration_path = os.path.join(MIGRATIONS_DIR, filename)
            with open(migration_path, "r", encoding="utf-8") as file:
                sql = file.read()

            migration_script = (
                "BEGIN IMMEDIATE;\n"
                f"{sql}\n"
                "INSERT OR IGNORE INTO schema_migrations (version, name) VALUES "
                f"({sql_literal(version)}, {sql_literal(filename)});\n"
                "COMMIT;"
            )
            try:
                conn.executescript(migration_script)
            except sqlite3.DatabaseError:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.DatabaseError:
                    pass
                raise
            applied_versions.add(version)


def database_status():
    with get_db() as conn:
        configure_sqlite_database(conn)
        ensure_migrations_table(conn)
        migration_rows = conn.execute(
            "SELECT version, name, applied_at FROM schema_migrations ORDER BY version"
        ).fetchall()
        page_size = conn.execute("PRAGMA page_size").fetchone()[0]
        page_count = conn.execute("PRAGMA page_count").fetchone()[0]
        journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        foreign_keys = conn.execute("PRAGMA foreign_keys").fetchone()[0]
        wal_checkpoint = conn.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()

    return {
        "path": DATABASE_PATH,
        "journal_mode": journal_mode,
        "foreign_keys": bool(foreign_keys),
        "busy_timeout_ms": SQLITE_BUSY_TIMEOUT_MS,
        "size_bytes": page_size * page_count,
        "wal_log_pages": wal_checkpoint[1] if wal_checkpoint else 0,
        "wal_checkpointed_pages": wal_checkpoint[2] if wal_checkpoint else 0,
        "migrations": [row_to_dict(row) for row in migration_rows],
    }


def create_database_backup():
    os.makedirs(DATABASE_BACKUP_DIR, exist_ok=True)
    timestamp = local_now().strftime("%Y%m%d-%H%M%S")
    backup_path = os.path.join(DATABASE_BACKUP_DIR, f"finance-{timestamp}.db")

    with sqlite3.connect(DATABASE_PATH, timeout=SQLITE_BUSY_TIMEOUT_MS / 1000) as source:
        with sqlite3.connect(backup_path) as target:
            source.backup(target)

    dump_path = os.path.join(DATABASE_BACKUP_DIR, f"finance-{timestamp}.sql")
    with sqlite3.connect(DATABASE_PATH, timeout=SQLITE_BUSY_TIMEOUT_MS / 1000) as source:
        with open(dump_path, "w", encoding="utf-8") as dump_file:
            for line in source.iterdump():
                dump_file.write(f"{line}\n")

    zip_path = os.path.join(DATABASE_BACKUP_DIR, f"finance-{timestamp}.zip")
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.write(backup_path, arcname=os.path.basename(backup_path))
        archive.write(dump_path, arcname=os.path.basename(dump_path))

    return {
        "database_path": backup_path,
        "dump_path": dump_path,
        "zip_path": zip_path,
        "attachments": mirror_attachments(),
        "created_at": local_now().isoformat(timespec="seconds"),
    }


def relative_files(root):
    """Caminhos relativos (usuario/arquivo) de todo arquivo abaixo de `root`."""
    found = set()
    if not os.path.isdir(root):
        return found
    for directory, _dirs, files in os.walk(root):
        for filename in files:
            found.add(os.path.relpath(os.path.join(directory, filename), root))
    return found


def mirror_attachments(retention_days=None):
    """Sincroniza ATTACHMENTS_DIR com backups/attachments.

    Copia o que e novo ou mudou de tamanho (o nome guardado e gerado e o
    arquivo nunca e reescrito, entao tamanho basta). O que sumiu da origem vai
    para backups/attachments-removed/AAAAMMDD/, e pastas datadas alem da
    retencao sao apagadas. Restaurar: copiar backups/attachments de volta.
    """
    retention_days = BACKUP_RETENTION_DAYS if retention_days is None else retention_days
    mirror_dir = os.path.join(DATABASE_BACKUP_DIR, ATTACHMENTS_MIRROR_NAME)
    removed_root = os.path.join(DATABASE_BACKUP_DIR, ATTACHMENTS_REMOVED_NAME)
    source_files = relative_files(ATTACHMENTS_DIR)
    mirror_files = relative_files(mirror_dir)

    copied = 0
    for relative in sorted(source_files):
        source = os.path.join(ATTACHMENTS_DIR, relative)
        target = os.path.join(mirror_dir, relative)
        try:
            if relative in mirror_files and os.path.getsize(source) == os.path.getsize(target):
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.copy2(source, target)
            copied += 1
        except OSError as exc:
            logger.warning(f"Nao foi possivel copiar o comprovante {relative} para o backup: {exc}")

    moved = 0
    today_dir = os.path.join(removed_root, local_now().strftime("%Y%m%d"))
    for relative in sorted(mirror_files - source_files):
        target = os.path.join(today_dir, relative)
        try:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.move(os.path.join(mirror_dir, relative), target)
            moved += 1
        except OSError as exc:
            logger.warning(f"Nao foi possivel mover o comprovante removido {relative}: {exc}")

    expired = []
    if os.path.isdir(removed_root):
        cutoff = local_now().date().toordinal() - retention_days
        for name in os.listdir(removed_root):
            if not REMOVED_DAY_PATTERN.match(name):
                continue
            try:
                day = datetime.strptime(name, "%Y%m%d").date().toordinal()
            except ValueError:
                continue
            if day < cutoff:
                shutil.rmtree(os.path.join(removed_root, name), ignore_errors=True)
                expired.append(name)

    return {
        "mirror_dir": mirror_dir,
        "files": len(source_files),
        "copied": copied,
        "removed": moved,
        "expired_days": expired,
    }


def backup_files():
    """Backups automaticos (finance-AAAAMMDD-HHMMSS.*), do mais novo ao mais antigo."""
    if not os.path.isdir(DATABASE_BACKUP_DIR):
        return []

    entries = []
    for filename in os.listdir(DATABASE_BACKUP_DIR):
        if not BACKUP_FILE_PATTERN.match(filename):
            continue
        path = os.path.join(DATABASE_BACKUP_DIR, filename)
        if not os.path.isfile(path):
            continue
        try:
            entries.append((path, os.path.getmtime(path)))
        except OSError:
            continue

    entries.sort(key=lambda entry: entry[1], reverse=True)
    return entries


def last_backup_age_hours():
    """Hours since the most recent backup, or None when there is none."""
    entries = backup_files()
    if not entries:
        return None
    return max(0.0, (time.time() - entries[0][1]) / 3600)


def prune_database_backups(retention_days=None):
    """Delete backup artifacts older than the retention window."""
    retention_days = BACKUP_RETENTION_DAYS if retention_days is None else retention_days
    cutoff = time.time() - retention_days * 86400

    removed = []
    for path, modified_at in backup_files():
        if modified_at >= cutoff:
            continue
        try:
            os.remove(path)
            removed.append(os.path.basename(path))
        except OSError as exc:
            logger.warning(f"Nao foi possivel remover o backup antigo {path}: {exc}")

    return removed


def run_startup_backup():
    """Back up the database on boot, then prune anything past retention.

    Skipped when AUTO_BACKUP_ON_BOOT is off, when there is no database file yet,
    or when a backup already ran inside AUTO_BACKUP_MIN_INTERVAL_HOURS - restarting
    the app repeatedly should not fill the backup directory.
    """
    if not AUTO_BACKUP_ON_BOOT:
        return None

    if not os.path.isfile(DATABASE_PATH) or os.path.getsize(DATABASE_PATH) == 0:
        return None

    age_hours = last_backup_age_hours()
    if age_hours is not None and age_hours < AUTO_BACKUP_MIN_INTERVAL_HOURS:
        prune_database_backups()
        return None

    try:
        backup = create_database_backup()
    except Exception as exc:
        logger.warning(f"Backup automatico de boot falhou: {exc}")
        return None

    removed = prune_database_backups()
    logger.info(
        f"Backup automatico criado em {backup['zip_path']}"
        + (f" ({len(removed)} arquivo(s) antigo(s) removido(s))" if removed else "")
    )
    backup["pruned"] = removed
    return backup


def new_id():
    return str(uuid.uuid4())


def row_to_dict(row):
    return dict(row) if row else None


def parse_metadata_value(value):
    if not value:
        return {}
    if isinstance(value, dict):
        return value
    try:
        parsed = json.loads(value)
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, json.JSONDecodeError):
        return {}


def encode_metadata(value):
    if value in (None, ""):
        return None
    return json.dumps(value) if isinstance(value, dict) else value


def serialize_metadata_row(row):
    item = row_to_dict(row)
    if item and "metadata" in item:
        item["metadata"] = parse_metadata_value(item.get("metadata"))
    return item


def serialize_transaction(row):
    return serialize_metadata_row(row)


def utc_timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
