
"""Regras de pertencimento e autorização, independentes da identificação facial."""

from datetime import datetime, timedelta, timezone

from flask import abort


BAHIA = timezone(timedelta(hours=-3))


def now_utc():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def local_to_utc(value):
    try:
        return (
            datetime.strptime(value, '%Y-%m-%dT%H:%M')
            .replace(tzinfo=BAHIA)
            .astimezone(timezone.utc)
            .strftime('%Y-%m-%dT%H:%M:%SZ')
        )
    except (ValueError, TypeError) as exc:
        raise ValueError(
            'Informe uma data e um horário válidos.'
        ) from exc


def is_admin(user):
    return user['kind'] == 'administrador'


def require_person(db, user, person_id, allow_self=False):
    person = db.execute(
        'SELECT * FROM people WHERE id=?',
        (person_id,)
    ).fetchone()

    if not person:
        abort(404)

    if is_admin(user):
        return person

    if allow_self and person['id'] == user['id']:
        return person

    if (
        person['owner_id'] != user['id']
        or person['unit_id'] != user['unit_id']
        or person['password_hash']
    ):
        abort(403)

    return person


def policy_allows(db, kind, area_id):
    return bool(
        db.execute(
            'SELECT 1 FROM area_policy WHERE area_id=? AND kind=? AND enabled=1',
            (area_id, kind)
        ).fetchone()
    )


def eligible_areas(db, kind):
    return db.execute(
        '''
        SELECT a.*
        FROM areas a
        JOIN area_policy p ON p.area_id=a.id
        WHERE a.active=1
          AND a.listed=1
          AND p.kind=?
          AND p.enabled=1
        ORDER BY a.id
        ''',
        (kind,)
    ).fetchall()


def authorize(db, person_id, area_id, instant=None):
    instant = instant or now_utc()

    area = db.execute(
        'SELECT * FROM areas WHERE id=?',
        (area_id,)
    ).fetchone()

    if not area or not area['active'] or not area['listed']:
        return False, 'Área indisponível'

    person = db.execute(
        'SELECT * FROM people WHERE id=?',
        (person_id,)
    ).fetchone()

    if not person:
        return False, 'Pessoa não identificada'

    if not person['active'] or person['approval'] != 'aprovada':
        return False, 'Cadastro não está ativo e aprovado'

    if is_admin(person):
        return True, 'Administrador ativo'

    unit = db.execute(
        'SELECT * FROM units WHERE id=?',
        (person['unit_id'],)
    ).fetchone()

    if not unit or not unit['listed']:
        return False, 'Unidade precisa de revisão administrativa'

    if not policy_allows(db, person['kind'], area_id):
        return False, 'Área não permitida para este perfil'

    # Approved residents with a panel account use the condominium's resident policy.
    if (
        person['kind'] == 'morador'
        and person['password_hash']
        and person['owner_id'] is None
    ):
        return True, 'Morador aprovado para esta área'

    owner = db.execute(
        'SELECT * FROM people WHERE id=?',
        (person['owner_id'],)
    ).fetchone()

    if (
        not owner
        or owner['kind'] != 'morador'
        or not owner['active']
        or owner['approval'] != 'aprovada'
        or owner['unit_id'] != person['unit_id']
    ):
        return False, 'Responsável pela casa indisponível'

    if not policy_allows(db, 'morador', area_id):
        return False, 'Responsável sem acesso a esta área'

    permission = db.execute(
        'SELECT * FROM permissions WHERE person_id=? AND area_id=?',
        (person_id, area_id)
    ).fetchone()

    if not permission:
        return False, 'Sem liberação para esta área'

    if not permission['starts_at'] <= instant < permission['ends_at']:
        return False, 'Fora do horário autorizado'

    return True, 'Liberação vigente do responsável'


def save_grants(db, user, person, form):
    """Chamado dentro da transação da rota: substitui todas as liberações da pessoa."""

    if person['kind'] == 'administrador' or person['password_hash']:
        raise ValueError(
            'Contas de moradores usam as áreas do perfil. '
            'Selecione uma pessoa vinculada à casa.'
        )

    owner = db.execute(
        """
        SELECT *
        FROM people
        WHERE id=?
          AND kind='morador'
          AND active=1
          AND approval='aprovada'
        """,
        (person['owner_id'],)
    ).fetchone()

    if not owner or owner['unit_id'] != person['unit_id']:
        raise ValueError('Selecione um morador responsável válido.')

    selected = form.getlist('areas')

    try:
        ids = set(map(int, selected))
    except (ValueError, TypeError):
        raise ValueError('Selecione áreas válidas.')

    eligible = {
        a['id']
        for a in eligible_areas(db, person['kind'])
        if policy_allows(db, 'morador', a['id'])
    }

    if not ids.issubset(eligible):
        raise ValueError('Uma das áreas não está disponível para este perfil.')

    if form.get('sem_prazo') == '1' and person['kind'] == 'morador':
        start, end = now_utc(), '2099-12-31T23:59:59Z'
    else:
        start = local_to_utc(form.get('inicio'))
        end = local_to_utc(form.get('fim'))

        if end <= start:
            raise ValueError('O término deve ocorrer depois do início.')

    db.execute(
        'DELETE FROM permissions WHERE person_id=?',
        (person['id'],)
    )

    db.executemany(
        '''
        INSERT INTO permissions(
            person_id,
            area_id,
            starts_at,
            ends_at,
            created_by
        )
        VALUES (?, ?, ?, ?, ?)
        ''',
        [
            (person['id'], area_id, start, end, user['id'])
            for area_id in ids
        ]
    )
