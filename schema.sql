
PRAGMA foreign_keys = ON;


CREATE TABLE IF NOT EXISTS units (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    listed INTEGER NOT NULL DEFAULT 1
);


CREATE TABLE IF NOT EXISTS people (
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
    owner_id INTEGER REFERENCES people(id),
    approval TEXT NOT NULL DEFAULT 'aprovada' CHECK(
        approval IN ('pendente', 'aprovada', 'rejeitada')
    ),
    reviewed_by INTEGER REFERENCES people(id),
    reviewed_at TEXT
);

CREATE TABLE IF NOT EXISTS areas (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    active INTEGER NOT NULL DEFAULT 1,
    listed INTEGER NOT NULL DEFAULT 1,
    code TEXT
);


CREATE TABLE IF NOT EXISTS area_policy (
    area_id INTEGER NOT NULL REFERENCES areas(id),
    kind TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY(area_id, kind)
);


CREATE TABLE IF NOT EXISTS permissions (
    person_id INTEGER NOT NULL REFERENCES people(id),
    area_id INTEGER NOT NULL REFERENCES areas(id),
    starts_at TEXT NOT NULL,
    ends_at TEXT NOT NULL,
    created_by INTEGER REFERENCES people(id),
    PRIMARY KEY(person_id, area_id),
    CHECK(ends_at > starts_at)
);

CREATE TABLE IF NOT EXISTS permission_notifications (
    id INTEGER PRIMARY KEY,
    recipient_id INTEGER NOT NULL REFERENCES people(id),
    actor_id INTEGER NOT NULL REFERENCES people(id),
    person_id INTEGER NOT NULL REFERENCES people(id),
    area_id INTEGER NOT NULL REFERENCES areas(id),
    action TEXT NOT NULL CHECK(action IN ('granted', 'revoked')),
    starts_at TEXT NOT NULL,
    ends_at TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (
        strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
    ),
    read_at TEXT
);

CREATE INDEX IF NOT EXISTS permission_notifications_inbox
ON permission_notifications(recipient_id, read_at, id DESC);


CREATE TABLE IF NOT EXISTS face_profiles (
    person_id INTEGER PRIMARY KEY REFERENCES people(id),
    image BLOB NOT NULL,
    embedding BLOB NOT NULL,
    model TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    recorded_by INTEGER NOT NULL REFERENCES people(id),
    notice_acknowledged INTEGER NOT NULL CHECK(notice_acknowledged = 1)
);


CREATE TABLE IF NOT EXISTS access_events (
    id INTEGER PRIMARY KEY,
    person_id INTEGER REFERENCES people(id),
    area_id INTEGER NOT NULL REFERENCES areas(id),
    operator_id INTEGER NOT NULL REFERENCES people(id),
    allowed INTEGER NOT NULL CHECK(allowed IN (0, 1)),
    reason TEXT NOT NULL,
    distance REAL,
    similarity REAL,
    algorithm TEXT,
    created_at TEXT NOT NULL DEFAULT (
        strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
    )
);


CREATE TABLE IF NOT EXISTS login_attempts (
    key TEXT PRIMARY KEY,
    failures INTEGER NOT NULL,
    last_at REAL NOT NULL
);


CREATE INDEX IF NOT EXISTS event_person
ON access_events(person_id, id DESC);


CREATE TABLE IF NOT EXISTS packages (
    id INTEGER PRIMARY KEY,
    unit_id INTEGER NOT NULL REFERENCES units(id),
    resident_id INTEGER REFERENCES people(id),
    carrier TEXT NOT NULL DEFAULT '',
    package_type TEXT NOT NULL DEFAULT 'Encomenda',
    note TEXT NOT NULL DEFAULT '',
    photo_file TEXT,
    received_by INTEGER NOT NULL REFERENCES people(id),
    status TEXT NOT NULL DEFAULT 'aguardando' CHECK(
        status IN ('aguardando', 'entregue')
    ),
    delivered_at TEXT,
    delivered_to TEXT,
    delivered_by INTEGER REFERENCES people(id),
    created_at TEXT NOT NULL DEFAULT (
        strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
    )
);


CREATE INDEX IF NOT EXISTS packages_status
ON packages(status, id DESC);


CREATE TABLE IF NOT EXISTS expenses (
    id INTEGER PRIMARY KEY,
    expense_date TEXT NOT NULL,
    category TEXT NOT NULL,
    description TEXT NOT NULL,
    supplier TEXT NOT NULL DEFAULT '',
    document_number TEXT NOT NULL DEFAULT '',
    receipt_file TEXT,
    amount_cents INTEGER NOT NULL CHECK(amount_cents >= 0),
    source TEXT NOT NULL DEFAULT 'manual' CHECK(
        source IN ('manual', 'csv')
    ),
    import_key TEXT UNIQUE,
    created_by INTEGER NOT NULL REFERENCES people(id),
    created_at TEXT NOT NULL DEFAULT (
        strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
    )
);


CREATE INDEX IF NOT EXISTS expenses_date
ON expenses(expense_date, id DESC);


CREATE TABLE IF NOT EXISTS budgets (
    month TEXT NOT NULL,
    category TEXT NOT NULL,
    amount_cents INTEGER NOT NULL CHECK(amount_cents >= 0),
    created_by INTEGER NOT NULL REFERENCES people(id),
    PRIMARY KEY(month, category)
);


CREATE TABLE IF NOT EXISTS finance_month_closures (
    month TEXT PRIMARY KEY,
    closed_by INTEGER NOT NULL REFERENCES people(id),
    closed_at TEXT NOT NULL
);


CREATE TABLE IF NOT EXISTS condo_fees (
    id INTEGER PRIMARY KEY,
    effective_month TEXT NOT NULL,
    amount_cents INTEGER NOT NULL CHECK(amount_cents >= 0),
    due_day INTEGER NOT NULL CHECK(due_day BETWEEN 1 AND 28),
    created_by INTEGER NOT NULL REFERENCES people(id),
    created_at TEXT NOT NULL DEFAULT (
        strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
    )
);


CREATE INDEX IF NOT EXISTS condo_fees_effective
ON condo_fees(effective_month DESC, id DESC);


CREATE TABLE IF NOT EXISTS monthly_charges (
    id INTEGER PRIMARY KEY,
    unit_id INTEGER NOT NULL REFERENCES units(id),
    competence TEXT NOT NULL,
    due_date TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pendente'
        CHECK(status IN ('pendente', 'pago', 'atrasado')),
    created_by INTEGER NOT NULL REFERENCES people(id),
    created_at TEXT NOT NULL DEFAULT (
        strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
    ),
    UNIQUE(unit_id, competence)
);

CREATE TABLE IF NOT EXISTS finance_notifications (
    id INTEGER PRIMARY KEY,
    recipient_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    charge_id INTEGER NOT NULL REFERENCES monthly_charges(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL DEFAULT (
        strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
    ),
    read_at TEXT,
    UNIQUE(recipient_id, charge_id)
);

CREATE INDEX IF NOT EXISTS finance_notifications_inbox
ON finance_notifications(recipient_id, read_at, id DESC);


CREATE TABLE IF NOT EXISTS charge_items (
    id INTEGER PRIMARY KEY,
    charge_id INTEGER NOT NULL REFERENCES monthly_charges(id) ON DELETE CASCADE,
    item_key TEXT NOT NULL,
    description TEXT NOT NULL,
    amount_cents INTEGER NOT NULL CHECK(amount_cents >= 0),
    installment_number INTEGER,
    installment_total INTEGER,
    source_type TEXT NOT NULL CHECK(source_type IN ('condo_fee', 'investment')),
    source_id INTEGER NOT NULL,
    UNIQUE(charge_id, item_key)
);


CREATE TABLE IF NOT EXISTS investments (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    investment_date TEXT NOT NULL,
    amount_cents INTEGER NOT NULL CHECK(amount_cents >= 0),
    installments INTEGER NOT NULL CHECK(installments BETWEEN 1 AND 120),
    status TEXT NOT NULL DEFAULT 'planejado'
        CHECK(status IN ('planejado', 'aprovado', 'executado')),
    created_by INTEGER NOT NULL REFERENCES people(id),
    created_at TEXT NOT NULL DEFAULT (
        strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
    )
);


CREATE TABLE IF NOT EXISTS investment_shares (
    investment_id INTEGER NOT NULL REFERENCES investments(id) ON DELETE CASCADE,
    unit_id INTEGER NOT NULL REFERENCES units(id),
    amount_cents INTEGER NOT NULL CHECK(amount_cents >= 0),
    PRIMARY KEY(investment_id, unit_id)
);


CREATE TABLE IF NOT EXISTS finance_category_aliases (
    normalized_name TEXT PRIMARY KEY,
    category_name TEXT NOT NULL
);


CREATE TABLE IF NOT EXISTS finance_import_previews (
    token TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    month TEXT NOT NULL,
    rows_json TEXT NOT NULL,
    created_at REAL NOT NULL
);


CREATE INDEX IF NOT EXISTS finance_import_previews_created
ON finance_import_previews(created_at);
