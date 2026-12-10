
"""Diagnóstico e importação local. Nunca sobrescreve o banco já existente da v2."""

import argparse
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import platform
import sqlite3
import sys


ROOT = Path(__file__).resolve().parent


def diagnostic():
    lines = [
        'Security Residence V3 — diagnóstico',
        datetime.now(timezone.utc).isoformat(),
        'Sistema: ' + platform.platform(),
        'Python: ' + sys.version.split()[0]
    ]

    success = True

    try:
        import cv2
        import numpy

        from recognition import FaceEngine

        lines += [
            'OpenCV: ' + cv2.__version__,
            'NumPy: ' + numpy.__version__,
            FaceEngine().check()
        ]

    except Exception as exc:
        success = False
        lines += ['FALHA: ' + str(exc)]

    try:
        from database import read_catalog

        data = read_catalog(ROOT / 'condominio.json')

        lines += [
            'Catálogo válido: '
            + str(len(data['unidades']))
            + ' casas, '
            + str(len(data['areas']))
            + ' áreas.'
        ]

    except Exception as exc:
        success = False
        lines += ['FALHA no catálogo: ' + str(exc)]

    lines += [
        'Câmera física: não testada por este diagnóstico.',
        'Nenhuma senha, imagem ou dado pessoal foi incluído neste relatório.'
    ]

    report = '\n'.join(lines) + '\n'

    (ROOT / 'instance').mkdir(exist_ok=True)

    (ROOT / 'instance' / 'relatorio-diagnostico.txt').write_text(
        report,
        encoding='utf-8'
    )

    print(report)

    return 0 if success else 1


def import_database(source):
    source = Path(
        source.strip().strip('"')
    ).expanduser()

    if source.is_dir():
        source = (
            source / 'residence.sqlite3'
            if source.name == 'instance'
            else source / 'instance' / 'residence.sqlite3'
        )

    target = ROOT / 'instance' / 'residence.sqlite3'

    if not source.is_file():
        raise ValueError(
            'Banco anterior não encontrado. '
            'Informe a pasta do projeto anterior ou o arquivo residence.sqlite3.'
        )

    if target.exists():
        raise ValueError(
            'A v2 já possui banco. Importação cancelada para não substituir seus dados.'
        )

    target.parent.mkdir(exist_ok=True)

    staging = target.with_suffix('.importing')

    try:
        # mode=ro prevents accidentally creating/modifying the source.
        # A transação `with connection` não fecha a conexão SQLite.
        # Feche os arquivos antes da migração e do rename, necessário no Windows.

        with closing(
            sqlite3.connect(
                source.resolve().as_uri() + '?mode=ro',
                uri=True
            )
        ) as old:

            if old.execute(
                'PRAGMA integrity_check'
            ).fetchone()[0] != 'ok':
                raise ValueError(
                    'Banco anterior apresentou problema de integridade.'
                )

            tables = {
                r[0]
                for r in old.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }

            if not {
                'people',
                'units',
                'areas',
                'permissions',
                'access_events'
            }.issubset(tables):
                raise ValueError(
                    'Este não é um banco compatível do Security Residence.'
                )

            with closing(sqlite3.connect(staging)) as destination:
                old.backup(destination)

        from app import create_app

        application = create_app({
            'DATABASE': str(staging)
        })

        with application.app_context():
            from database import get_db

            db = get_db()

            if db.execute(
                'PRAGMA foreign_key_check'
            ).fetchone():
                raise ValueError(
                    'Há referências inválidas no banco. '
                    'A importação não será aplicada.'
                )

            db.execute('PRAGMA wal_checkpoint(TRUNCATE)')

        if target.exists():
            raise ValueError(
                'Um banco foi criado enquanto a importação estava em andamento. '
                'Encerre o servidor.'
            )

        staging.rename(target)

        print(
            'Importação concluída. Contas, hashes de senha e histórico preservados.'
        )

        print(
            'Fotos antigas LBPH exigem novo cadastro. '
            'Confira responsáveis e use as áreas do novo catálogo.'
        )

        print(
            'O banco original não foi alterado. '
            'Entre usando sua conta existente.'
        )

    finally:
        for path in (
            staging,
            Path(str(staging) + '-wal'),
            Path(str(staging) + '-shm')
        ):
            if path.exists():
                path.unlink()


def main():
    parser = argparse.ArgumentParser(
        description=__doc__
    )

    parser.add_argument(
        'action',
        choices=['check', 'import-old']
    )

    parser.add_argument(
        'source',
        nargs='?'
    )

    args = parser.parse_args()

    if args.action == 'check':
        return diagnostic()

    print(
        'Encerre o servidor antigo e o novo antes da importação.'
    )

    source = args.source or input(
        'Cole a pasta do projeto anterior (ou o caminho do banco): '
    )

    try:
        import_database(source)
        return 0

    except Exception as exc:
        print(
            'Importação cancelada: ' + str(exc)
        )
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
