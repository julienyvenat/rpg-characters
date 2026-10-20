"""Idempotent SQLite migration for optional universe on private draft sheets."""
from sqlalchemy import MetaData, Table, inspect
from sqlalchemy.schema import CreateTable, CreateIndex


def optional_character_universe(engine, table):
    if engine.dialect.name != 'sqlite':
        return
    # BEGIN IMMEDIATE serializes competing startups. FK checks are re-enabled
    # before releasing this dedicated connection; all referencing rows survive.
    with engine.connect() as connection:
        previous_foreign_keys = connection.exec_driver_sql('PRAGMA foreign_keys').scalar()
        connection.exec_driver_sql('PRAGMA foreign_keys=OFF')
        connection.commit()
        try:
            connection.exec_driver_sql('BEGIN IMMEDIATE')
            columns = inspect(connection).get_columns(table.name)
            if next(column for column in columns if column['name'] == 'universe_ref')['nullable']:
                connection.commit()
                return
            expected = {column.name for column in table.columns}
            if {column['name'] for column in columns} not in (expected, expected - {'archived_at'}):
                raise ValueError('Unsupported character schema')
            original = Table(table.name, MetaData(), autoload_with=connection)
            original.c.universe_ref.nullable = True
            # Preserve existing constraints, operator-created indexes and triggers.
            extras = connection.exec_driver_sql("SELECT name, sql FROM sqlite_master WHERE tbl_name='character' AND type IN ('index','trigger') AND sql IS NOT NULL").all()
            temporary = original.to_metadata(MetaData(), name='character_optional_universe')
            connection.execute(CreateTable(temporary))
            names = ', '.join('"' + column['name'] + '"' for column in columns)
            connection.exec_driver_sql(f'INSERT INTO "{temporary.name}" ({names}) SELECT {names} FROM "{table.name}"')
            connection.exec_driver_sql(f'DROP TABLE "{table.name}"')
            connection.exec_driver_sql(f'ALTER TABLE "{temporary.name}" RENAME TO "{table.name}"')
            for _, statement in extras:
                connection.exec_driver_sql(statement)
            names_present = {name for name, _ in extras}
            for index in table.indexes:
                if index.name not in names_present:
                    connection.execute(CreateIndex(index))
            if connection.exec_driver_sql('PRAGMA foreign_key_check').fetchone() is not None:
                raise ValueError('Invalid migrated character references')
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.exec_driver_sql('PRAGMA foreign_keys=' + ('ON' if previous_foreign_keys else 'OFF'))
            connection.commit()


def optional_character_archive(engine):
    """Add the nullable tombstone field to preexisting SQLite character rows."""
    if engine.dialect.name != 'sqlite':
        return
    with engine.begin() as connection:
        columns = {column['name'] for column in inspect(connection).get_columns('character')}
        if 'archived_at' not in columns:
            connection.exec_driver_sql('ALTER TABLE character ADD COLUMN archived_at DATETIME')
