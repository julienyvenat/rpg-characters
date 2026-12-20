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
            if {column['name'] for column in columns} not in (expected, expected - {'archived_at'}, expected - {'continued_from'},
                                                              expected - {'archived_at', 'continued_from'}):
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


def optional_character_continuation(engine):
    """Nullable R-5 link to the continued sheet on preexisting rows (SQLite, PostgreSQL)."""
    if engine.dialect.name == 'postgresql':
        with engine.begin() as connection:
            connection.exec_driver_sql("SET LOCAL lock_timeout = '10s'")
            connection.exec_driver_sql('ALTER TABLE character ADD COLUMN IF NOT EXISTS continued_from VARCHAR')
        return
    if engine.dialect.name != 'sqlite':
        return
    with engine.begin() as connection:
        columns = {column['name'] for column in inspect(connection).get_columns('character')}
        if 'continued_from' not in columns:
            connection.exec_driver_sql('ALTER TABLE character ADD COLUMN continued_from VARCHAR')


def postgres_archive_statement(engine, table):
    """ADD COLUMN statement for the nullable tombstone, typed from the model column."""
    column = table.c.archived_at
    return ('ALTER TABLE ' + engine.dialect.identifier_preparer.format_table(table)
            + ' ADD COLUMN IF NOT EXISTS archived_at ' + column.type.compile(dialect=engine.dialect))


def optional_character_archive(engine):
    """Add the nullable tombstone field to preexisting character rows (SQLite, PostgreSQL)."""
    if engine.dialect.name == 'postgresql':
        from .character import Character
        # Idempotent and metadata-only (nullable, no default): safe if several
        # replicas start together. lock_timeout fails fast instead of queueing
        # behind a long transaction; the app role must own the table (it created
        # it through create_all), otherwise run the statement as the operator.
        with engine.begin() as connection:
            connection.exec_driver_sql("SET LOCAL lock_timeout = '10s'")
            connection.exec_driver_sql(postgres_archive_statement(engine, Character.__table__))
        return
    if engine.dialect.name != 'sqlite':
        return
    with engine.begin() as connection:
        columns = {column['name'] for column in inspect(connection).get_columns('character')}
        if 'archived_at' not in columns:
            connection.exec_driver_sql('ALTER TABLE character ADD COLUMN archived_at DATETIME')


def notebook_pin(engine):
    """Épingle de carte des entrées du carnet (CDC Carte du monde, lot 4) sur une base créée avant elle (SQLite, PostgreSQL) :
    trois colonnes nullables, sans valeur par défaut."""
    if engine.dialect.name not in ('postgresql', 'sqlite'):
        return
    with engine.begin() as connection:
        if engine.dialect.name == 'postgresql':
            connection.exec_driver_sql("SET LOCAL lock_timeout = '10s'")
        columns = {column['name'] for column in inspect(connection).get_columns('notebookentry')}
        for name, kind in (('pin_map', 'VARCHAR'), ('pin_x', 'FLOAT'), ('pin_y', 'FLOAT')):
            if name not in columns:
                connection.exec_driver_sql(f'ALTER TABLE notebookentry ADD COLUMN {name} {kind}')
        if 'pin_map' not in columns:
            connection.exec_driver_sql('CREATE INDEX IF NOT EXISTS ix_notebookentry_pin_map ON notebookentry (pin_map)')
