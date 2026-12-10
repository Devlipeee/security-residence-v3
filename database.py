
"""SQLite, catálogo e migração conservadora da entrega anterior."""

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
from contextlib import closing

from flask import current_app, g


def get_db():
    if 'db' not in g:
        g.db = sqlite3.connect(
            current_app.config['DATABASE'],
            timeout=15
        )
        g.db.row_factory = sqlite3.Row
        g.db.execute('PRAGMA foreign_keys=ON')

    return g.db


def close_db(_error=None):
    db = g.pop('db', None)

    if db is not None:
        db.close()


def read_catalog(path):
    data = json.loads(
        Path(path).read_text(encoding='utf-8')
    )

    units = data.get('unidades', [])
    areas = data.get('areas', [])

    if (
        not units
        or len(units) > 1000
        or len(set(n.casefold() for n in units)) != len(units)
    ):
        raise ValueError(
            'O catálogo deve conter unidades distintas (até 1000).'
        )

    if any(
        not isinstance(n, str)
        or not n.strip()
        or len(n) > 80
        for n in units
    ):
        raise ValueError(
            'Nome de unidade inválido no catálogo.'
        )

    codes = [a['codigo'] for a in areas]
    names = [a['nome'].casefold() for a in areas]

    if (
        not areas
        or len(set(codes)) != len(codes)
        or len(set(names)) != len(names)
    ):
        raise ValueError(
            'As áreas do catálogo devem ser distintas.'
        )

    for area in areas:
        if (
            not re.fullmatch(
                '[a-z0-9_-]{1,40}',
                area['codigo']
            )
            or not 1 <= len(area['nome']) <= 80
        ):
            raise ValueError(
                'Código ou nome de área inválido.'
            )

        if not set(area['perfis']).issubset(
            {'morador', 'visitante', 'prestador'}
        ):
            raise ValueError(
                'Perfil desconhecido no catálogo.'
            )

    return data


def init_db():
    db = get_db()

    version = db.execute(
        'PRAGMA user_version'
    ).fetchone()[0]

    if version > 8:
        raise RuntimeError(
            'Banco de uma versão mais nova. Não será alterado.'
        )

    existing = db.execute(
        "SELECT 1 FROM sqlite_master "
        "WHERE type='table' AND name='people'"
    ).fetchone()

    if existing and version == 4:
        stamp = datetime.now(timezone.utc).strftime(
            '%Y%m%d-%H%M%S-%f'
        )
        backup = Path(
            current_app.config['DATABASE']
        ).with_name(
            'backup-antes-v5-' + stamp + '.sqlite3'
        )
        with closing(sqlite3.connect(backup)) as destination:
            db.backup(destination)

    if existing and version == 5:
        stamp = datetime.now(timezone.utc).strftime(
            '%Y%m%d-%H%M%S-%f'
        )
        backup = Path(
            current_app.config['DATABASE']
        ).with_name(
            'backup-antes-v6-' + stamp + '.sqlite3'
        )
        with closing(sqlite3.connect(backup)) as destination:
            db.backup(destination)

    if existing and version == 6:
        stamp = datetime.now(timezone.utc).strftime(
            '%Y%m%d-%H%M%S-%f'
        )
        backup = Path(
            current_app.config['DATABASE']
        ).with_name(
            'backup-antes-v7-' + stamp + '.sqlite3'
        )
        with closing(sqlite3.connect(backup)) as destination:
            db.backup(destination)

    if existing and version == 7:
        stamp = datetime.now(timezone.utc).strftime(
            '%Y%m%d-%H%M%S-%f'
        )
        backup = Path(
            current_app.config['DATABASE']
        ).with_name(
            'backup-antes-v8-' + stamp + '.sqlite3'
        )
        with closing(sqlite3.connect(backup)) as destination:
            db.backup(destination)

    if existing and version < 2:
        # Backup SQLite consistente antes de qualquer alteração do esquema.
        stamp = datetime.now(timezone.utc).strftime(
            '%Y%m%d-%H%M%S-%f'
        )

        backup = Path(
            current_app.config['DATABASE']
        ).with_name(
            'backup-antes-v2-' + stamp + '.sqlite3'
        )

        with closing(sqlite3.connect(backup)) as destination:
            db.backup(destination)

    catalog = read_catalog(
        current_app.config['CATALOG']
    )

    db.executescript(
        Path(__file__)
        .with_name('schema.sql')
        .read_text(encoding='utf-8')
    )

    additions = {
        'units': {
            'listed': 'INTEGER NOT NULL DEFAULT 0'
        },

        'people': {
            'phone': "TEXT NOT NULL DEFAULT ''",
            'owner_id': 'INTEGER REFERENCES people(id)',
            'approval': "TEXT NOT NULL DEFAULT 'aprovada'",
            'reviewed_by': 'INTEGER REFERENCES people(id)',
            'reviewed_at': 'TEXT'
        },

        'areas': {
            'listed': 'INTEGER NOT NULL DEFAULT 0',
            'code': 'TEXT'
        },

        'permissions': {
            'created_by': 'INTEGER REFERENCES people(id)'
        },

        'access_events': {
            'similarity': 'REAL',
            'algorithm': 'TEXT'
        },

        'packages': {
            'resident_id': 'INTEGER REFERENCES people(id)',
            'carrier': "TEXT NOT NULL DEFAULT ''",
            'package_type': "TEXT NOT NULL DEFAULT 'Encomenda'",
            'note': "TEXT NOT NULL DEFAULT ''",
            'photo_file': 'TEXT',
            'received_by': 'INTEGER REFERENCES people(id)',
            'status': "TEXT NOT NULL DEFAULT 'aguardando'",
            'delivered_at': 'TEXT',
            'delivered_to': 'TEXT',
            'delivered_by': 'INTEGER REFERENCES people(id)',
            'created_at': 'TEXT'
        },

        'expenses': {
            'expense_date': 'TEXT',
            'category': 'TEXT',
            'description': 'TEXT',
            'supplier': "TEXT NOT NULL DEFAULT ''",
            'document_number': "TEXT NOT NULL DEFAULT ''",
            'receipt_file': 'TEXT',
            'amount_cents': 'INTEGER NOT NULL DEFAULT 0',
            'source': "TEXT NOT NULL DEFAULT 'manual'",
            'import_key': 'TEXT',
            'created_by': 'INTEGER REFERENCES people(id)',
            'created_at': 'TEXT'
        },

        'budgets': {
            'month': 'TEXT',
            'category': 'TEXT',
            'amount_cents': 'INTEGER NOT NULL DEFAULT 0',
            'created_by': 'INTEGER REFERENCES people(id)'
        }
    }

    with db:
        for table, columns in additions.items():
            present = {
                row['name']
                for row in db.execute(
                    f'PRAGMA table_info({table})'
                )
            }

            for name, definition in columns.items():
                if name not in present:
                    db.execute(
                        f'ALTER TABLE {table} ADD COLUMN {name} {definition}'
                    )

        people_schema = db.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='people'"
        ).fetchone()['sql']
        if "'supervisor'" not in people_schema or "'porteiro'" not in people_schema:
            stamp = datetime.now(timezone.utc).strftime(
                '%Y%m%d-%H%M%S-%f'
            )
            backup = Path(
                current_app.config['DATABASE']
            ).with_name(
                'backup-antes-v4-' + stamp + '.sqlite3'
            )

            with closing(sqlite3.connect(backup)) as destination:
                db.backup(destination)

            db.execute('PRAGMA foreign_keys=OFF')
            try:
                with db:
                    db.execute('BEGIN IMMEDIATE')
                    db.execute(
                        """
                        CREATE TABLE people_with_staff_roles (
                            id INTEGER PRIMARY KEY,
                            name TEXT NOT NULL,
                            identifier TEXT NOT NULL UNIQUE COLLATE NOCASE,
                            kind TEXT NOT NULL CHECK(
                                kind IN (
                                    'administrador',
                                    'supervisor',
                                    'porteiro',
                                    'morador',
                                    'visitante',
                                    'prestador'
                                )
                            ),
                            unit_id INTEGER REFERENCES units(id),
                            email TEXT UNIQUE COLLATE NOCASE,
                            password_hash TEXT,
                            active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0, 1)),
                            auth_version INTEGER NOT NULL DEFAULT 1,
                            created_at TEXT NOT NULL DEFAULT (
                                strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                            ),
                            phone TEXT NOT NULL DEFAULT '',
                            owner_id INTEGER REFERENCES people_with_staff_roles(id),
                            approval TEXT NOT NULL DEFAULT 'aprovada' CHECK(
                                approval IN ('pendente', 'aprovada', 'rejeitada')
                            ),
                            reviewed_by INTEGER REFERENCES people_with_staff_roles(id),
                            reviewed_at TEXT
                        )
                        """
                    )
                    db.execute(
                        """
                        INSERT INTO people_with_staff_roles(
                            id, name, identifier, kind, unit_id, email, password_hash,
                            active, auth_version, created_at, phone, owner_id,
                            approval, reviewed_by, reviewed_at
                        )
                        SELECT
                            id, name, identifier, kind, unit_id, email, password_hash,
                            active, auth_version, created_at, phone, owner_id,
                            approval, reviewed_by, reviewed_at
                        FROM people
                        """
                    )
                    db.execute('DROP TABLE people')
                    db.execute(
                        'ALTER TABLE people_with_staff_roles RENAME TO people'
                    )
            finally:
                db.execute('PRAGMA foreign_keys=ON')

            violations = db.execute('PRAGMA foreign_key_check').fetchall()
            if violations:
                raise RuntimeError(
                    'Migração v4 encontrou referências inválidas; '
                    'o backup anterior foi preservado.'
                )

        db.execute(
            'CREATE UNIQUE INDEX IF NOT EXISTS expense_import_key '
            'ON expenses(import_key) '
            'WHERE import_key IS NOT NULL'
        )

        db.execute('UPDATE units SET listed=0')

        for name in catalog['unidades']:
            found = db.execute(
                'SELECT id FROM units WHERE name=?',
                (name,)
            ).fetchone()

            # Preserve IDs for an old numeric unit such as "17".
            if not found and re.fullmatch(r'Casa \d+', name):
                number = str(int(name.split()[-1]))

                old = db.execute(
                    'SELECT id FROM units WHERE name=?',
                    (number,)
                ).fetchone()

                if old:
                    db.execute(
                        'UPDATE units SET name=? WHERE id=?',
                        (name, old['id'])
                    )

            db.execute(
                'INSERT OR IGNORE INTO units(name,listed) VALUES (?,1)',
                (name,)
            )

            db.execute(
                'UPDATE units SET listed=1 WHERE name=?',
                (name,)
            )

        db.execute('UPDATE areas SET listed=0')

        for area in catalog['areas']:
            found = db.execute(
                'SELECT id FROM areas '
                'WHERE code=? OR name=? '
                'ORDER BY id LIMIT 1',
                (area['codigo'], area['nome'])
            ).fetchone()

            if found:
                area_id = found['id']

                db.execute(
                    'UPDATE areas SET listed=1,code=? WHERE id=?',
                    (area['codigo'], area_id)
                )
            else:
                area_id = db.execute(
                    'INSERT INTO areas(name,code,listed) VALUES (?,?,1)',
                    (area['nome'], area['codigo'])
                ).lastrowid

            for kind in ('morador', 'visitante', 'prestador'):
                db.execute(
                    'INSERT OR IGNORE INTO area_policy VALUES (?,?,?)',
                    (
                        area_id,
                        kind,
                        int(kind in area['perfis'])
                    )
                )

        if (
            version < 2
            and db.execute(
                "SELECT 1 FROM sqlite_master "
                "WHERE type='table' AND name='face_samples'"
            ).fetchone()
        ):
            # Legacy LBPH samples stay in the pre-migration backup,
            # not in active biometric storage.
            db.execute('DELETE FROM face_samples')

        db.execute('PRAGMA user_version=8')

    db.execute('PRAGMA journal_mode=WAL')
