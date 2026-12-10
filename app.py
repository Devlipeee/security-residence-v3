"""Security Residence V3: páginas, validação e integração dos módulos locais."""
import csv
import hashlib
import io
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time
import textwrap
import unicodedata
from datetime import datetime,timedelta,timezone
from decimal import Decimal,InvalidOperation,ROUND_HALF_UP
from functools import wraps

import click
import numpy as np
from authlib.integrations.flask_client import OAuth, OAuthError
from authlib.jose.errors import JoseError
from flask import Flask,abort,flash,g,jsonify,redirect,render_template,request,Response,send_file,session,url_for
from werkzeug.exceptions import HTTPException
from werkzeug.security import check_password_hash,generate_password_hash
from database import close_db,get_db,init_db
from access import (BAHIA,authorize,eligible_areas,is_admin,local_to_utc,now_utc,policy_allows,require_person,save_grants)
from recognition import FaceEngine,FaceInputError,FaceSetupError,MODEL_ID,identify,rank_candidates


def login_required(admin=False, roles=None):
    def decorator(view):
        @wraps(view)
        def wrapped(*args,**kwargs):
            if g.user is None:
                if request.path.startswith('/api/'): abort(401)
                return redirect(url_for('login'))
            if admin and not is_admin(g.user): abort(403)
            if roles is not None and g.user['kind'] not in roles: abort(403)
            return view(*args,**kwargs)
        return wrapped
    return decorator


def text_field(key,maximum=120,required=True):
    value=request.form.get(key,'').strip()
    if (required and not value) or len(value)>maximum:
        raise ValueError(f'Confira o campo {key}: limite de {maximum} caracteres.')
    return value


def valid_email(value):
    value=value.strip().lower()
    if len(value)>180 or not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',value):
        raise ValueError('Informe um e-mail completo e sem espaços.')
    return value


def valid_password(password,confirmation):
    if not 10<=len(password)<=128: raise ValueError('Use uma senha de 10 a 128 caracteres.')
    if password!=confirmation: raise ValueError('A confirmação da senha está diferente.')
    return generate_password_hash(password)


def listed_unit(db,value):
    row=db.execute('SELECT id FROM units WHERE id=? AND listed=1',(value,)).fetchone()
    if not row: raise ValueError('Selecione uma casa da lista.')
    return row['id']


def finance_pdf(lines):
    def escape_pdf_text(value):
        data=str(value).replace('\r',' ').replace('\n',' ').encode('cp1252','replace')
        escaped=bytearray()
        for byte in data:
            if byte in (40,41,92):
                escaped.extend(b'\\'+bytes((byte,)))
            elif byte < 32 or byte > 126:
                escaped.extend(('\\%03o' % byte).encode('ascii'))
            else:
                escaped.append(byte)
        return bytes(escaped)

    wrapped=[]
    for line in lines:
        parts=textwrap.wrap(str(line),width=92) or ['']
        wrapped.extend(parts)
    if not wrapped:
        wrapped=['Relatorio financeiro']

    pages=[wrapped[index:index+48] for index in range(0,len(wrapped),48)]
    objects={
        1:b'<< /Type /Catalog /Pages 2 0 R >>',
        3:b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>',
    }
    page_ids=[]
    for index,page_lines in enumerate(pages):
        page_id=4+index*2
        content_id=page_id+1
        page_ids.append(page_id)
        commands=[b'BT /F1 10 Tf 48 794 Td 14 TL']
        for line in page_lines:
            commands.extend((b'('+escape_pdf_text(line)+b') Tj',b'T*'))
        commands.append(b'ET')
        stream=b'\n'.join(commands)
        objects[page_id]=(
            b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] '
            b'/Resources << /Font << /F1 3 0 R >> >> '
            +b'/Contents '+str(content_id).encode('ascii')+b' 0 R >>'
        )
        objects[content_id]=(
            b'<< /Length '+str(len(stream)).encode('ascii')
            +b' >>\nstream\n'+stream+b'\nendstream'
        )
    kids=b' '.join(str(page_id).encode('ascii')+b' 0 R' for page_id in page_ids)
    objects[2]=(
        b'<< /Type /Pages /Kids ['+kids+b'] /Count '
        +str(len(page_ids)).encode('ascii')+b' >>'
    )

    output=bytearray(b'%PDF-1.4\n%\xe2\xe3\xcf\xd3\n')
    offsets=[0]
    for object_id in range(1,max(objects)+1):
        offsets.append(len(output))
        output.extend(
            str(object_id).encode('ascii')+b' 0 obj\n'
            +objects[object_id]+b'\nendobj\n'
        )
    xref_offset=len(output)
    output.extend(b'xref\n0 '+str(len(offsets)).encode('ascii')+b'\n')
    output.extend(b'0000000000 65535 f \n')
    for offset in offsets[1:]:
        output.extend(('%010d 00000 n \n' % offset).encode('ascii'))
    output.extend(
        b'trailer\n<< /Size '+str(len(offsets)).encode('ascii')
        +b' /Root 1 0 R >>\nstartxref\n'
        +str(xref_offset).encode('ascii')+b'\n%%EOF'
    )
    return bytes(output)


def create_app(test_config=None):
    app=Flask(__name__,instance_relative_config=True)
    Path(app.instance_path).mkdir(parents=True,exist_ok=True)
    if test_config is None:
        path=Path(app.instance_path)/'secret.key'
        try:
            with path.open('x',encoding='utf-8') as file: file.write(secrets.token_hex(32))
            os.chmod(path,0o600)
        except FileExistsError: pass
        secret=path.read_text(encoding='utf-8').strip()
    else: secret='test-only-secret'
    app.config.from_mapping(
        SECRET_KEY=secret,
        DATABASE=os.getenv(
            'SR_DATABASE',
            str(Path(app.instance_path)/'residence.sqlite3')
        ),
        CATALOG=str(Path(__file__).with_name('condominio.json')),
        MAX_CONTENT_LENGTH=6*1024*1024,
        TEMPLATES_AUTO_RELOAD=True,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE='Lax',
        SESSION_COOKIE_SECURE=os.getenv('SR_SESSION_COOKIE_SECURE','').lower() in ('1','true','yes'),
        PERMANENT_SESSION_LIFETIME=timedelta(hours=2),
        FACE_THRESHOLD=float(os.getenv('SR_FACE_THRESHOLD','0.50')),
        FACE_MARGIN=float(os.getenv('SR_FACE_MARGIN','0.08')),
        GOOGLE_CLIENT_ID=os.getenv('SR_GOOGLE_CLIENT_ID',''),
        GOOGLE_CLIENT_SECRET=os.getenv('SR_GOOGLE_CLIENT_SECRET',''),
        GOOGLE_REDIRECT_URI=os.getenv('SR_GOOGLE_REDIRECT_URI',''),
        APPLE_CLIENT_ID=os.getenv('SR_APPLE_CLIENT_ID',''),
        APPLE_CLIENT_SECRET=os.getenv('SR_APPLE_CLIENT_SECRET',''),
        APPLE_REDIRECT_URI=os.getenv('SR_APPLE_REDIRECT_URI',''),
    )
    if test_config: app.config.update(test_config)
    Path(app.config['DATABASE']).parent.mkdir(parents=True,exist_ok=True)
    if not 0<app.config['FACE_THRESHOLD']<=1 or not 0<=app.config['FACE_MARGIN']<1:
        raise ValueError('Parâmetros SFace inválidos. Remova valores antigos de LBPH: limiar deve estar entre 0 e 1.')
    oauth=OAuth(app)
    oauth_clients={}
    for provider,metadata_url,scope in (
        ('google','https://accounts.google.com/.well-known/openid-configuration','openid email profile'),
        ('apple','https://appleid.apple.com/.well-known/openid-configuration','openid email'),
    ):
        prefix=provider.upper()
        client_id=app.config[f'{prefix}_CLIENT_ID']
        client_secret=app.config[f'{prefix}_CLIENT_SECRET']
        if bool(client_id)!=bool(client_secret):
            raise ValueError(f'Configure ID e segredo do cliente OAuth {provider} juntos.')
        if client_id:
            oauth_clients[provider]=oauth.register(
                name=provider,
                client_id=client_id,
                client_secret=client_secret,
                server_metadata_url=metadata_url,
                client_kwargs={'scope':scope},
            )
    app.extensions['sr_oauth_providers']=oauth_clients
    if 'apple' in oauth_clients:
        if not app.config['SESSION_COOKIE_SECURE']:
            raise ValueError('OAuth Apple exige SR_SESSION_COOKIE_SECURE=1 e HTTPS.')
        app.config['SESSION_COOKIE_SAMESITE']='None'
    app.extensions['face_engine']=FaceEngine()
    app.extensions['face_write_lock']=threading.Lock()
    app.teardown_appcontext(close_db)
    if not app.testing:
        handler=RotatingFileHandler(Path(app.instance_path)/'diagnostico.log',maxBytes=1_000_000,backupCount=2,encoding='utf-8')
        handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
        app.logger.addHandler(handler)
    with app.app_context(): init_db()

    @app.before_request
    def protect_request():
        g.user=None
        if session.get('uid'):
            person=get_db().execute('SELECT * FROM people WHERE id=?',(session['uid'],)).fetchone()
            if person and person['active'] and person['approval']=='aprovada' and person['auth_version']==session.get('version') and person['password_hash']:
                g.user=person
            else: session.clear()
        session.setdefault('csrf',secrets.token_hex(32))
        apple_callback=(
            request.endpoint=='oauth_callback'
            and request.view_args
            and request.view_args.get('provider')=='apple'
            and 'apple' in oauth_clients
        )
        if request.method=='POST' and not apple_callback:
            token=request.headers.get('X-CSRF-Token') or request.form.get('csrf','')
            if not secrets.compare_digest(token,session['csrf']): abort(400,description='Página expirada. Atualize e tente novamente.')

    @app.after_request
    def headers(response):
        response.headers.update({'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','X-Frame-Options':'DENY',
            'Referrer-Policy':'same-origin','Permissions-Policy':'camera=(self), microphone=()',
            'Content-Security-Policy':"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"})
        return response

    @app.context_processor
    def context():
        unit_count=get_db().execute('SELECT COUNT(*) FROM units WHERE listed=1').fetchone()[0]
        unread_notification_count=0
        if g.user and g.user['kind'] in ('administrador','supervisor','porteiro'):
            unread_notification_count=get_db().execute(
                'SELECT COUNT(*) FROM permission_notifications '
                'WHERE recipient_id=? AND read_at IS NULL',
                (g.user['id'],)
            ).fetchone()[0]
        elif g.user and g.user['kind']=='morador':
            unread_notification_count=get_db().execute(
                'SELECT COUNT(*) FROM finance_notifications '
                'WHERE recipient_id=? AND read_at IS NULL',
                (g.user['id'],)
            ).fetchone()[0]
        return {
            'is_admin':is_admin,
            'is_independent_home':unit_count==1,
            'unread_notification_count':unread_notification_count,
            'oauth_providers':tuple(oauth_clients),
            'kinds':{'morador':'Morador da casa','visitante':'Visitante','prestador':'Prestador'}
        }

    def establish_login(person):
        session.clear()
        session.update(
            uid=person['id'],
            version=person['auth_version'],
            csrf=secrets.token_hex(32),
        )
        session.permanent=True

    @app.template_filter('localtime')
    def localtime(value):
        return datetime.strptime(value,'%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc).astimezone(BAHIA).strftime('%d/%m/%Y %H:%M') if value else '—'

    @app.template_filter('inputtime')
    def inputtime(value):
        return datetime.strptime(value,'%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc).astimezone(BAHIA).strftime('%Y-%m-%dT%H:%M') if value else ''

    @app.template_filter('brl')
    def brl(value):
        amount = Decimal(int(value or 0)) / 100
        return 'R$ ' + f'{amount:,.2f}'.replace(',', 'X').replace('.', ',').replace('X', '.')

    @app.errorhandler(Exception)
    def error_page(error):
        if isinstance(error,HTTPException):
            code=error.code
            message={401:'Entre novamente para continuar.',403:'Esta ação não está disponível para seu perfil.',404:'Cadastro ou página não encontrado.',413:'Arquivo muito grande.'}.get(code,error.description)
        else:
            reference=secrets.token_hex(4);code=500
            app.logger.exception('Falha ref=%s',reference)
            message=f'Operação não concluída. Código {reference}. O administrador pode consultar o diagnóstico.'
        if request.path.startswith('/api/'): return jsonify(error=message),code
        return render_template('error.html',title='Não foi possível continuar',message=message),code

    @app.get('/')
    def landing():
        if g.user: return redirect(url_for('dashboard'))
        return render_template('welcome.html',title='Sua casa. Seus acessos.',units=get_db().execute('SELECT * FROM units WHERE listed=1 ORDER BY name').fetchall())

    @app.get('/health')
    def health():
        return jsonify(status='ok',application='security-residence-v3')

    @app.route('/register',methods=['GET','POST'])
    def register():
        if request.method=='GET': return redirect(url_for('landing'))
        db=get_db()
        try:
            name=text_field('nome');email=valid_email(request.form.get('email',''));phone=text_field('telefone',30,False)
            unit=listed_unit(db,request.form.get('unidade'))
            password_hash=valid_password(request.form.get('password',''),request.form.get('confirmation',''))
            if request.form.get('notice')!='1': raise ValueError('Confirme a leitura do aviso de cadastro.')
            # Public form never decides role, activation, ownership or privileges.
            with db:
                db.execute("INSERT INTO people(name,identifier,kind,unit_id,email,password_hash,phone,active,approval) VALUES (?,?,'morador',?,?,?,?,0,'pendente')",
                           (name,'MOR-'+secrets.token_hex(6).upper(),unit,email,password_hash,phone))
            flash('Cadastro recebido. A administração precisa confirmar seu vínculo com a casa antes do primeiro acesso.','success')
            return redirect(url_for('login'))
        except (ValueError,sqlite3.IntegrityError) as exc:
            flash(str(exc) if isinstance(exc,ValueError) else 'Já existe uma conta com este e-mail. Tente entrar ou procure a administração.','error')
        return render_template('welcome.html',title='Criar conta',units=db.execute('SELECT * FROM units WHERE listed=1 ORDER BY name').fetchall()),400

    @app.route('/login',methods=['GET','POST'])
    def login():
        if g.user: return redirect(url_for('dashboard'))
        if request.method=='POST':
            email=request.form.get('email','').strip().lower()[:180]
            db=get_db();instant=time.time()
            keys=[hashlib.sha256(('ip:'+str(request.remote_addr)).encode()).hexdigest(),hashlib.sha256(('account:'+email).encode()).hexdigest()]
            attempts=[db.execute('SELECT * FROM login_attempts WHERE key=?',(key,)).fetchone() for key in keys]
            if any(a and a['failures']>=8 and instant-a['last_at']<300 for a in attempts):
                flash('Muitas tentativas. Aguarde cinco minutos.','error')
                return render_template('login.html',title='Acessar conta'),429
            person=db.execute('SELECT * FROM people WHERE email=?',(email,)).fetchone()
            valid=person and person['password_hash'] and check_password_hash(person['password_hash'],request.form.get('password','')[:256])
            if valid and person['approval']!='aprovada':
                flash('Seu cadastro está aguardando análise ou não foi aprovado. Procure a administração.','error')
                return render_template('login.html',title='Acessar conta'),403
            if valid and person['active'] and person['kind'] in ('administrador','supervisor','porteiro','morador'):
                with db:
                    for key in keys: db.execute('DELETE FROM login_attempts WHERE key=?',(key,))
                establish_login(person)
                return redirect(url_for('dashboard'))
            with db:
                for key,attempt in zip(keys,attempts):
                    count=attempt['failures']+1 if attempt and instant-attempt['last_at']<300 else 1
                    db.execute('INSERT OR REPLACE INTO login_attempts VALUES (?,?,?)',(key,count,instant))
                db.execute('DELETE FROM login_attempts WHERE last_at<?',(instant-86400,))
            flash('E-mail ou senha incorretos, ou conta desativada.','error')
        return render_template('login.html',title='Acessar conta')

    @app.get('/auth/<provider>')
    def oauth_login(provider):
        client=oauth_clients.get(provider)
        if not client: abort(404)
        redirect_uri=app.config.get(f'{provider.upper()}_REDIRECT_URI') or url_for(
            'oauth_callback',provider=provider,_external=True
        )
        options={'nonce':secrets.token_urlsafe(32)}
        if provider=='apple':
            options['response_mode']='form_post'
        return client.authorize_redirect(redirect_uri,**options)

    @app.route('/auth/<provider>/callback',methods=['GET','POST'])
    def oauth_callback(provider):
        client=oauth_clients.get(provider)
        if not client: abort(404)
        if (provider=='apple' and request.method!='POST') or (
            provider=='google' and request.method!='GET'
        ):
            abort(405)
        try:
            token=client.authorize_access_token()
        except (OAuthError,JoseError) as exc:
            app.logger.warning(
                'OAuth callback rejected provider=%s error_type=%s',
                provider,type(exc).__name__
            )
            flash('Não foi possível concluir a autenticação externa. Tente novamente.','error')
            return redirect(url_for('login'))

        claims=token.get('userinfo')
        email=claims.get('email') if claims else None
        verified=claims.get('email_verified') if claims else None
        if not isinstance(email,str) or not (
            verified is True or isinstance(verified,str) and verified.lower()=='true'
        ):
            flash('O provedor não confirmou um e-mail verificado. Use o acesso por senha.','error')
            return redirect(url_for('login'))
        try:
            email=valid_email(email)
        except ValueError:
            flash('O provedor não retornou um e-mail válido. Use o acesso por senha.','error')
            return redirect(url_for('login'))

        person=get_db().execute(
            "SELECT * FROM people WHERE email=? AND kind IN "
            "('administrador','supervisor','porteiro','morador') "
            "AND active=1 AND approval='aprovada' AND password_hash IS NOT NULL",
            (email,)
        ).fetchone()
        if not person:
            flash('Não há uma conta ativa aprovada vinculada a esse e-mail. Use o acesso por senha ou procure a administração.','error')
            return redirect(url_for('login'))
        establish_login(person)
        return redirect(url_for('dashboard'))

    @app.post('/logout')
    def logout(): session.clear();return redirect(url_for('login'))

    @app.get('/notifications')
    @login_required(roles=('administrador','supervisor','porteiro','morador'))
    def notifications_page():
        db=get_db()
        notifications=db.execute(
            'SELECT n.id,n.action,n.starts_at,n.ends_at,n.created_at,n.read_at,'
            'actor.name actor_name,p.name person,a.name area,u.name unit '
            'FROM permission_notifications n '
            'JOIN people actor ON actor.id=n.actor_id '
            'JOIN people p ON p.id=n.person_id '
            'JOIN areas a ON a.id=n.area_id '
            'LEFT JOIN units u ON u.id=actor.unit_id '
            'WHERE n.recipient_id=? '
            'ORDER BY n.read_at IS NOT NULL,n.id DESC',
            (g.user['id'],)
        ).fetchall()
        finance_notifications=[]
        if g.user['kind']=='morador':
            finance_notifications=db.execute(
                'SELECT n.id,n.created_at,n.read_at,c.id charge_id,'
                'c.competence,c.due_date,u.name unit,'
                'COALESCE(SUM(i.amount_cents),0) total_cents '
                'FROM finance_notifications n '
                'JOIN monthly_charges c ON c.id=n.charge_id '
                'JOIN units u ON u.id=c.unit_id '
                'LEFT JOIN charge_items i ON i.charge_id=c.id '
                'WHERE n.recipient_id=? '
                'GROUP BY n.id,c.id,u.id '
                'ORDER BY n.read_at IS NOT NULL,n.id DESC',
                (g.user['id'],)
            ).fetchall()
        unread_count=sum(1 for item in notifications if item['read_at'] is None)
        finance_unread_count=sum(
            1 for item in finance_notifications if item['read_at'] is None
        )
        return render_template(
            'notifications.html',title='Notificações',
            notifications=notifications,unread_count=unread_count,
            finance_notifications=finance_notifications,role=g.user['kind'],
            finance_unread_count=finance_unread_count
        )

    @app.post('/notifications/permissions/read')
    @login_required(roles=('administrador','supervisor','porteiro'))
    def mark_permission_notifications_read():
        db=get_db()
        with db:
            db.execute(
                'UPDATE permission_notifications SET read_at=? '
                'WHERE recipient_id=? AND read_at IS NULL',
                (now_utc(),g.user['id'])
            )
        return redirect(url_for('notifications_page'))

    @app.post('/notifications/finance/read')
    @login_required(roles=('morador',))
    def mark_finance_notifications_read():
        db=get_db()
        with db:
            db.execute(
                'UPDATE finance_notifications SET read_at=? '
                'WHERE recipient_id=? AND read_at IS NULL',
                (now_utc(),g.user['id'])
            )
        return redirect(url_for('notifications_page'))

    @app.get('/dashboard')
    @login_required()
    def dashboard():
        db=get_db();kind=g.user['kind'];admin=is_admin(g.user)
        supervisor=kind=='supervisor';porter=kind=='porteiro'
        package_alerts=[]
        permission_notifications=[]
        if admin or supervisor or porter:
            permission_notifications=db.execute(
                'SELECT n.id,n.action,n.starts_at,n.ends_at,n.created_at,'
                'actor.name actor_name,p.name person,a.name area,u.name unit '
                'FROM permission_notifications n '
                'JOIN people actor ON actor.id=n.actor_id '
                'JOIN people p ON p.id=n.person_id '
                'JOIN areas a ON a.id=n.area_id '
                'LEFT JOIN units u ON u.id=actor.unit_id '
                'WHERE n.recipient_id=? AND n.read_at IS NULL '
                'ORDER BY n.id DESC LIMIT 25',
                (g.user['id'],)
            ).fetchall()
        if admin or supervisor:
            counts={'pessoas':db.execute("SELECT COUNT(*) FROM people WHERE active=1 AND kind NOT IN ('administrador','supervisor','porteiro')").fetchone()[0],
                    'liberados':db.execute('SELECT COUNT(*) FROM access_events WHERE allowed=1').fetchone()[0],
                    'negados':db.execute('SELECT COUNT(*) FROM access_events WHERE allowed=0').fetchone()[0],
                    'encomendas':db.execute("SELECT COUNT(*) FROM packages WHERE status='aguardando'").fetchone()[0]}
            if admin:
                counts['pendentes']=db.execute("SELECT COUNT(*) FROM people WHERE approval='pendente'").fetchone()[0]
            events=db.execute('SELECT e.*,p.name person,a.name area FROM access_events e LEFT JOIN people p ON p.id=e.person_id JOIN areas a ON a.id=e.area_id ORDER BY e.id DESC LIMIT 5').fetchall()
        elif porter:
            counts={'encomendas':db.execute("SELECT COUNT(*) FROM packages WHERE status='aguardando'").fetchone()[0]}
            events=db.execute(
                'SELECT e.*,p.name person,a.name area FROM access_events e '
                'LEFT JOIN people p ON p.id=e.person_id JOIN areas a ON a.id=e.area_id '
                'WHERE e.operator_id=? ORDER BY e.id DESC LIMIT 5',
                (g.user['id'],)
            ).fetchall()
        else:
            counts={'pessoas':db.execute('SELECT COUNT(*) FROM people WHERE owner_id=? AND active=1',(g.user['id'],)).fetchone()[0],
                    'liberacoes':db.execute('SELECT COUNT(DISTINCT x.person_id) FROM permissions x JOIN people p ON p.id=x.person_id WHERE p.owner_id=? AND p.active=1 AND x.starts_at<=? AND x.ends_at>?',(g.user['id'],now_utc(),now_utc())).fetchone()[0],
                    'encomendas':db.execute("SELECT COUNT(*) FROM packages WHERE status='aguardando' AND (unit_id=? OR resident_id=?)",(g.user['unit_id'],g.user['id'])).fetchone()[0]}
            events=[]
            package_alerts=db.execute(
                "SELECT pk.package_type,pk.created_at received_at,pk.carrier,u.name unit "
                "FROM packages pk JOIN units u ON u.id=pk.unit_id "
                "WHERE pk.status='aguardando' AND (pk.unit_id=? OR pk.resident_id=?) "
                "ORDER BY pk.id DESC LIMIT 5",
                (g.user['unit_id'],g.user['id'])
            ).fetchall()
        unit=db.execute('SELECT name FROM units WHERE id=?',(g.user['unit_id'],)).fetchone()
        return render_template('dashboard.html',title='Visão geral' if admin else 'Minha casa',
                               counts=counts,events=events,unit=unit,package_alerts=package_alerts,
                               permission_notifications=permission_notifications)

    @app.route('/account',methods=['GET','POST'])
    @login_required()
    def account():
        db=get_db()
        if request.method=='POST':
            try:
                if not check_password_hash(g.user['password_hash'],request.form.get('current','')):
                    raise ValueError('Informe sua senha atual para confirmar as alterações.')
                if request.form.get('action')=='password':
                    hashed=valid_password(request.form.get('password',''),request.form.get('confirmation',''))
                    db.execute('UPDATE people SET password_hash=?,auth_version=auth_version+1 WHERE id=?',(hashed,g.user['id']))
                else:
                    name=text_field('nome');email=valid_email(request.form.get('email',''));phone=text_field('telefone',30,False)
                    db.execute('UPDATE people SET name=?,email=?,phone=?,auth_version=auth_version+1 WHERE id=?',(name,email,phone,g.user['id']))
                db.commit();session.clear();flash('Alterações salvas. Entre novamente com seus dados atualizados.','success')
                return redirect(url_for('login'))
            except (ValueError,sqlite3.IntegrityError) as exc:
                db.rollback();flash(str(exc) if isinstance(exc,ValueError) else 'Este e-mail já pertence a outra conta.','error')
        unit=db.execute(
            'SELECT id,name FROM units WHERE id=?',
            (g.user['unit_id'],)
        ).fetchone() if g.user['unit_id'] is not None else None
        unit_responsible=bool(
            g.user['kind']=='morador'
            and g.user['password_hash']
            and g.user['owner_id'] is None
            and unit
        )
        unit_residents=[]
        if unit_responsible:
            unit_residents=db.execute(
                'SELECT id,name,identifier,active,'
                'CASE WHEN id=? THEN 1 ELSE 0 END unit_responsible '
                "FROM people WHERE kind='morador' AND unit_id=? "
                'AND (id=? OR owner_id=?) '
                'ORDER BY unit_responsible DESC,name COLLATE NOCASE',
                (
                    g.user['id'],g.user['unit_id'],
                    g.user['id'],g.user['id']
                )
            ).fetchall()
        return render_template(
            'account.html',title='Meus dados',unit=unit,
            unit_responsible=unit_responsible,
            unit_residents=unit_residents
        )

    @app.get('/people')
    @login_required(roles=('administrador','supervisor','morador'))
    def people():
        db=get_db();q=request.args.get('q','').strip()[:100]
        sql="SELECT p.*,u.name unit,o.name owner,f.person_id has_face FROM people p LEFT JOIN units u ON u.id=p.unit_id LEFT JOIN people o ON o.id=p.owner_id LEFT JOIN face_profiles f ON f.person_id=p.id WHERE p.kind NOT IN ('administrador','supervisor','porteiro') AND (p.name LIKE ? OR p.identifier LIKE ?)"
        params=['%'+q+'%','%'+q+'%']
        if g.user['kind']=='morador': sql+=' AND p.owner_id=? AND p.unit_id=?';params += [g.user['id'],g.user['unit_id']]
        rows=db.execute(sql+' ORDER BY p.name',params).fetchall()
        title='Pessoas' if is_admin(g.user) or g.user['kind']=='supervisor' else 'Pessoas da minha casa'
        return render_template('people.html',title=title,people=rows,q=q)

    @app.route('/people/new',methods=['GET','POST'])
    @app.route('/people/<int:person_id>/edit',methods=['GET','POST'])
    @login_required(roles=('administrador','supervisor','morador'))
    def edit_person(person_id=None):
        db=get_db();admin=is_admin(g.user)
        supervisor=g.user['kind']=='supervisor'
        if supervisor:
            if person_id is None: abort(403)
            person=db.execute(
                "SELECT * FROM people WHERE id=? AND kind IN ('morador','visitante','prestador') "
                "AND password_hash IS NULL",
                (person_id,)
            ).fetchone()
            if not person: abort(404)
            if request.method=='POST':
                try:
                    name=text_field('nome')
                    phone=text_field('telefone',30,False)
                    with db:
                        db.execute(
                            'UPDATE people SET name=?,phone=? WHERE id=?',
                            (name,phone,person_id)
                        )
                    app.logger.info(
                        'Common person updated person_id=%s actor_id=%s',
                        person_id,g.user['id']
                    )
                    flash('Dados da pessoa atualizados.','success')
                    return redirect(url_for('people'))
                except ValueError as exc:
                    flash(str(exc),'error')
            return render_template(
                'person_form.html',title='Editar pessoa',person=person,
                primary=False,supervisor=True,owners=[],units=[]
            )

        person=require_person(db,g.user,person_id) if person_id else None
        if person and person['kind'] in ('supervisor','porteiro'):
            abort(404)
        primary=bool(person and person['password_hash'])
        if request.method=='POST':
            try:
                name=text_field('nome');phone=text_field('telefone',30,False)
                if primary:
                    kind=person['kind'];owner_id=None
                    unit_id=listed_unit(db,request.form.get('unidade')) if kind!='administrador' else None
                    email=valid_email(request.form.get('email',''))
                else:
                    kind=request.form.get('perfil')
                    if kind not in ('morador','visitante','prestador'): raise ValueError('Selecione um perfil válido.')
                    owner_id=request.form.get('owner_id') if admin else g.user['id']
                    owner=db.execute("SELECT * FROM people WHERE id=? AND kind='morador' AND active=1 AND approval='aprovada' AND password_hash IS NOT NULL AND owner_id IS NULL",(owner_id,)).fetchone()
                    if not owner: raise ValueError('Escolha o morador responsável pela casa. O cadastro dele precisa estar aprovado.')
                    owner_id=owner['id'];unit_id=listed_unit(db,owner['unit_id']);email=None
                with db:
                    if person:
                        db.execute('UPDATE people SET name=?,phone=?,kind=?,unit_id=?,owner_id=?,email=?,auth_version=auth_version+1 WHERE id=?',(name,phone,kind,unit_id,owner_id,email,person_id))
                        if not primary and (person['owner_id']!=owner_id or person['kind']!=kind): db.execute('DELETE FROM permissions WHERE person_id=?',(person_id,))
                    else:
                        person_id=db.execute('INSERT INTO people(name,identifier,kind,unit_id,owner_id,phone) VALUES (?,?,?,?,?,?)',(name,'PES-'+secrets.token_hex(6).upper(),kind,unit_id,owner_id,phone)).lastrowid
                flash('Cadastro salvo. Cadastre uma foto e defina a liberação.','success')
                return redirect(url_for('people'))
            except (ValueError,sqlite3.IntegrityError) as exc:
                db.rollback();flash(str(exc) if isinstance(exc,ValueError) else 'E-mail já cadastrado ou dados incompatíveis.','error')
        owners=db.execute("SELECT p.id,p.name,u.name unit FROM people p JOIN units u ON u.id=p.unit_id WHERE p.kind='morador' AND p.active=1 AND p.approval='aprovada' AND p.password_hash IS NOT NULL AND p.owner_id IS NULL ORDER BY p.name").fetchall() if admin else []
        return render_template('person_form.html',title='Editar pessoa' if person else 'Adicionar pessoa',person=person,primary=primary,supervisor=False,owners=owners,units=db.execute('SELECT * FROM units WHERE listed=1 ORDER BY name').fetchall())

    @app.post('/people/<int:person_id>/toggle')
    @login_required(roles=('administrador','morador'))
    def toggle_person(person_id):
        db=get_db();person=require_person(db,g.user,person_id)
        if person['kind']=='administrador' or person['approval']!='aprovada': abort(403)
        with db: db.execute('UPDATE people SET active=1-active,auth_version=auth_version+1 WHERE id=?',(person_id,))
        flash('Situação atualizada.','success');return redirect(url_for('people'))

    @app.route('/staff',methods=['GET','POST'])
    @login_required(admin=True)
    def staff():
        db=get_db()
        if request.method=='POST':
            try:
                name=text_field('nome')
                email=valid_email(request.form.get('email',''))
                kind=request.form.get('perfil')
                if kind not in ('supervisor','porteiro'):
                    raise ValueError('Selecione um perfil de equipe válido.')
                password_hash=valid_password(
                    request.form.get('password',''),
                    request.form.get('confirmation','')
                )
                with db:
                    person_id=db.execute(
                        'INSERT INTO people(name,identifier,kind,email,password_hash,approval) '
                        'VALUES (?,?,?,?,?,\'aprovada\')',
                        (name,'STAFF-'+secrets.token_hex(6).upper(),kind,email,password_hash)
                    ).lastrowid
                app.logger.info(
                    'Staff account created person_id=%s actor_id=%s kind=%s',
                    person_id,g.user['id'],kind
                )
                flash('Conta da equipe criada. Informe a senha inicial ao usuário com segurança.','success')
                return redirect(url_for('staff'))
            except ValueError as exc:
                flash(str(exc),'error')
            except sqlite3.IntegrityError:
                db.rollback()
                flash('Este e-mail já pertence a uma conta.','error')
        accounts=db.execute(
            "SELECT id,name,email,kind,active,created_at FROM people "
            "WHERE kind IN ('supervisor','porteiro') ORDER BY kind,name"
        ).fetchall()
        return render_template(
            'staff.html',title='Equipe',accounts=accounts
        )

    @app.post('/staff/<int:person_id>/toggle')
    @login_required(admin=True)
    def toggle_staff(person_id):
        db=get_db()
        person=db.execute(
            "SELECT id,active,kind FROM people WHERE id=? AND kind IN ('supervisor','porteiro')",
            (person_id,)
        ).fetchone()
        if not person: abort(404)
        with db:
            db.execute(
                'UPDATE people SET active=1-active,auth_version=auth_version+1 WHERE id=?',
                (person_id,)
            )
        app.logger.info(
            'Staff account status changed person_id=%s actor_id=%s active=%s',
            person_id,g.user['id'],1-person['active']
        )
        flash('Situação da conta da equipe atualizada.','success')
        return redirect(url_for('staff'))

    @app.get('/requests')
    @login_required(admin=True)
    def requests_page():
        rows=get_db().execute("SELECT p.*,u.name unit FROM people p LEFT JOIN units u ON u.id=p.unit_id WHERE p.kind='morador' AND p.password_hash IS NOT NULL AND (p.reviewed_at IS NOT NULL OR p.approval='pendente') ORDER BY p.id DESC").fetchall()
        return render_template('requests.html',title='Solicitações de moradores',requests=rows)

    @app.post('/requests/<int:person_id>/review')
    @login_required(admin=True)
    def review_request(person_id):
        db=get_db()
        try:
            with db:
                db.execute('BEGIN IMMEDIATE')
                person=db.execute("SELECT * FROM people WHERE id=? AND approval='pendente' AND kind='morador' AND password_hash IS NOT NULL",(person_id,)).fetchone()
                if not person: raise ValueError('Solicitação já analisada ou não encontrada.')
                action=request.form.get('action')
                if action not in ('approve','reject'): abort(400)
                unit_id=listed_unit(db,request.form.get('unidade')) if action=='approve' else person['unit_id']
                db.execute('UPDATE people SET approval=?,active=?,unit_id=?,reviewed_by=?,reviewed_at=?,auth_version=auth_version+1 WHERE id=?',('aprovada' if action=='approve' else 'rejeitada',int(action=='approve'),unit_id,g.user['id'],now_utc(),person_id))
            flash('Solicitação analisada.','success')
        except ValueError as exc: flash(str(exc),'error')
        return redirect(url_for('requests_page'))

    def permission_status_lists(rows, current_utc):
        active, scheduled, history = [], [], []
        for row in rows:
            item = dict(row)
            if not item['area_active']:
                item['status'] = 'Área desativada'
                item['status_class'] = 'indisponivel'
                history.append(item)
            elif (
                item.get('person_active', 1) != 1
                or item.get('person_approval', 'aprovada') != 'aprovada'
            ):
                item['status'] = 'Pessoa inativa'
                item['status_class'] = 'indisponivel'
                history.append(item)
            elif item['ends_at'] <= current_utc:
                item['status'] = 'Encerrada'
                item['status_class'] = 'encerrada'
                history.append(item)
            elif item['starts_at'] > current_utc:
                item['status'] = 'Programada'
                item['status_class'] = 'programada'
                scheduled.append(item)
            else:
                item['status'] = 'Ativa'
                item['status_class'] = 'ativa'
                active.append(item)
        return active, scheduled, history

    def notify_permission_changes(db, actor, person, changes):
        if not changes:
            return
        recipients = db.execute(
            "SELECT id FROM people "
            "WHERE kind IN ('administrador','supervisor','porteiro') "
            "AND active=1 AND approval='aprovada' AND password_hash IS NOT NULL"
        ).fetchall()
        db.executemany(
            'INSERT INTO permission_notifications('
            'recipient_id,actor_id,person_id,area_id,action,starts_at,ends_at'
            ') VALUES (?,?,?,?,?,?,?)',
            [
                (
                    recipient['id'], actor['id'], person['id'], area_id,
                    action, starts_at, ends_at
                )
                for recipient in recipients
                for area_id, action, starts_at, ends_at in changes
            ]
        )

    @app.route('/permissions',methods=['GET','POST'])
    @login_required(roles=('administrador','supervisor','morador'))
    def permissions():
        db=get_db()
        kind=g.user['kind']
        overview=kind in ('administrador','supervisor')
        if request.method=='POST' and kind!='morador':
            abort(403)
        if overview:
            person=None
        else:
            target=request.form.get('person_id',type=int) if request.method=='POST' else request.args.get('person_id',type=int)
            person=require_person(db,g.user,target) if target else None
        if request.method=='POST':
            if not person: abort(400)
            try:
                with db:
                    old_grants = {
                        row['area_id']: (row['starts_at'], row['ends_at'])
                        for row in db.execute(
                            'SELECT area_id,starts_at,ends_at FROM permissions '
                            'WHERE person_id=?',
                            (person['id'],)
                        ).fetchall()
                    }
                    save_grants(db,g.user,person,request.form)
                    new_grants = {
                        row['area_id']: (row['starts_at'], row['ends_at'])
                        for row in db.execute(
                            'SELECT area_id,starts_at,ends_at FROM permissions '
                            'WHERE person_id=?',
                            (person['id'],)
                        ).fetchall()
                    }
                    changes = [
                        (area_id, 'granted', *period)
                        for area_id, period in new_grants.items()
                        if old_grants.get(area_id) != period
                    ]
                    changes.extend(
                        (area_id, 'revoked', *period)
                        for area_id, period in old_grants.items()
                        if area_id not in new_grants
                    )
                    notify_permission_changes(db,g.user,person,changes)
                flash('Liberação salva. Ao vencer o horário, novas entradas serão negadas.','success')
                return redirect(url_for('permissions',person_id=person['id']))
            except ValueError as exc: flash(str(exc),'error')
        options=[]
        if kind=='morador':
            options=db.execute(
                'SELECT p.*,u.name unit FROM people p '
                'LEFT JOIN units u ON u.id=p.unit_id '
                "WHERE p.password_hash IS NULL AND p.kind!='administrador' "
                'AND p.owner_id=? AND p.unit_id=? ORDER BY p.name',
                (g.user['id'],g.user['unit_id'])
            ).fetchall()
        grants=list(db.execute(
            'SELECT x.*,a.name area,a.active area_active,p.active person_active,'
            'p.approval person_approval FROM permissions x '
            'JOIN areas a ON a.id=x.area_id JOIN people p ON p.id=x.person_id '
            'WHERE x.person_id=?',
            (person['id'],)
        ).fetchall()) if person else []
        current_utc=now_utc()
        active_permissions,scheduled_permissions,history_permissions=permission_status_lists(
            grants,current_utc
        )
        overview_active=[]
        overview_scheduled=[]
        overview_history=[]
        if overview:
            overview_rows=db.execute(
                'SELECT p.name person,a.name area,a.active area_active,'
                'p.active person_active,p.approval person_approval,'
                'x.starts_at,x.ends_at FROM permissions x '
                'JOIN people p ON p.id=x.person_id '
                'JOIN areas a ON a.id=x.area_id '
                "WHERE p.password_hash IS NULL "
                "AND p.kind NOT IN ('administrador','supervisor','porteiro') "
                'ORDER BY x.ends_at DESC,p.name,a.name'
            ).fetchall()
            (
                overview_active,
                overview_scheduled,
                overview_history
            )=permission_status_lists(overview_rows,current_utc)
        areas=eligible_areas(db,person['kind']) if person else []
        areas=[a for a in areas if policy_allows(db,'morador',a['id'])]
        return render_template(
            'permissions.html',title='Permissões',person=person,people=options,
            grants=grants,areas=areas,overview=overview,
            active_permissions=active_permissions,
            scheduled_permissions=scheduled_permissions,
            history_permissions=history_permissions,
            overview_active=overview_active,
            overview_scheduled=overview_scheduled,
            overview_history=overview_history,
            selected={x['area_id'] for x in grants},
            current=datetime.now(BAHIA).strftime('%Y-%m-%dT%H:%M')
        )

    @app.post('/permissions/<int:person_id>/revoke')
    @login_required(roles=('morador',))
    def revoke_permissions(person_id):
        db=get_db()
        person=require_person(db,g.user,person_id)
        with db:
            old_grants=db.execute(
                'SELECT area_id,starts_at,ends_at FROM permissions WHERE person_id=?',
                (person_id,)
            ).fetchall()
            db.execute('DELETE FROM permissions WHERE person_id=?',(person_id,))
            notify_permission_changes(
                db,g.user,person,
                [
                    (row['area_id'],'revoked',row['starts_at'],row['ends_at'])
                    for row in old_grants
                ]
            )
        flash('Todas as liberações desta pessoa foram revogadas.','success')
        return redirect(url_for('permissions',person_id=person_id))

    @app.route('/settings',methods=['GET','POST'])
    @login_required(admin=True)
    def settings():
        db=get_db()
        if request.method=='POST':
            try:
                area_id=int(request.form.get('area_id',''))
                if not db.execute('SELECT 1 FROM areas WHERE id=? AND listed=1',(area_id,)).fetchone(): raise ValueError('Selecione uma área do catálogo.')
                allowed=request.form.getlist('perfis')
                if not set(allowed).issubset({'morador','visitante','prestador'}): raise ValueError('Perfil inválido.')
                with db:
                    db.execute('UPDATE areas SET active=? WHERE id=?',(int(request.form.get('active')=='1'),area_id))
                    for kind in ('morador','visitante','prestador'): db.execute('UPDATE area_policy SET enabled=? WHERE area_id=? AND kind=?',(int(kind in allowed),area_id,kind))
                flash('Regras da área atualizadas.','success')
            except ValueError as exc: flash(str(exc),'error')
        return render_template('settings.html',title='Condomínio',units=db.execute('SELECT * FROM units WHERE listed=1 ORDER BY name').fetchall(),areas=db.execute('SELECT * FROM areas WHERE listed=1 ORDER BY id').fetchall(),policies={(r['area_id'],r['kind']) for r in db.execute('SELECT * FROM area_policy WHERE enabled=1')})

    @app.get('/camera')
    @login_required(roles=('administrador','porteiro','morador'))
    def camera():
        person_id=request.args.get('person_id',type=int)
        person=require_person(get_db(),g.user,person_id,allow_self=True) if person_id else None
        if person and g.user['kind'] not in ('administrador','morador'): abort(403)
        if not person and g.user['kind'] not in ('administrador','porteiro'): abort(403)
        has_face=get_db().execute('SELECT 1 FROM face_profiles WHERE person_id=?',(person_id,)).fetchone() if person else None
        return render_template('camera.html',title='Cadastro facial' if person else 'Portaria',person=person,has_face=has_face,areas=get_db().execute('SELECT * FROM areas WHERE active=1 AND listed=1 ORDER BY id').fetchall())

    @app.get('/people/<int:person_id>/photo')
    @login_required(roles=('administrador','morador'))
    def photo(person_id):
        require_person(get_db(),g.user,person_id,allow_self=True)
        row=get_db().execute('SELECT image FROM face_profiles WHERE person_id=?',(person_id,)).fetchone()
        if not row: abort(404)
        return Response(row['image'],mimetype='image/png')

    @app.post('/api/faces/<int:person_id>')
    @login_required(roles=('administrador','morador'))
    def enroll_face(person_id):
        db=get_db();person=require_person(db,g.user,person_id,allow_self=True)
        if not person['active'] or person['approval']!='aprovada': return jsonify(error='Ative e aprove o cadastro antes de coletar a foto.'),400
        data=request.get_json(silent=True)
        if not isinstance(data,dict) or data.get('acknowledged') is not True: return jsonify(error='Confirme que informou a finalidade da coleta à pessoa.'),400
        try:
            image,embedding=app.extensions['face_engine'].prepare(data.get('frame'))
            with app.extensions['face_write_lock']:
                with db:
                    db.execute('BEGIN IMMEDIATE')
                    others=db.execute('SELECT person_id,embedding,model FROM face_profiles WHERE person_id!=?',(person_id,)).fetchall()
                    ranked=rank_candidates(np.frombuffer(embedding,dtype='<f4'),others)
                    if ranked and ranked[0][0]>=app.config['FACE_THRESHOLD']:
                        raise FaceInputError('Este rosto é semelhante a outro cadastro. Procure a administração para verificar a duplicidade.')
                    db.execute('INSERT INTO face_profiles VALUES (?,?,?,?,?,?,1) ON CONFLICT(person_id) DO UPDATE SET image=excluded.image,embedding=excluded.embedding,model=excluded.model,updated_at=excluded.updated_at,recorded_by=excluded.recorded_by,notice_acknowledged=1',
                        (person_id,image,embedding,MODEL_ID,now_utc(),g.user['id']))
            return jsonify(message='Foto validada e salva. Este cadastro possui uma única imagem.',photo_url=url_for('photo',person_id=person_id))
        except FaceInputError as exc: return jsonify(error=str(exc)),422
        except FaceSetupError as exc:
            app.logger.exception('Preparo facial indisponível');return jsonify(error=str(exc)),503
        except Exception:
            reference=secrets.token_hex(4);app.logger.exception('Cadastro facial ref=%s',reference)
            return jsonify(error=f'Não foi possível processar a foto. Código {reference}. Execute o diagnóstico e envie o relatório ao responsável.'),500

    @app.post('/people/<int:person_id>/faces/delete')
    @login_required(roles=('administrador','morador'))
    def delete_face(person_id):
        db=get_db();require_person(db,g.user,person_id,allow_self=True)
        with db: db.execute('DELETE FROM face_profiles WHERE person_id=?',(person_id,))
        flash('Foto e características faciais excluídas.','success');return redirect(url_for('camera',person_id=person_id))

    @app.post('/api/access')
    @login_required(roles=('administrador','porteiro'))
    def check_access():
        data=request.get_json(silent=True)
        if not isinstance(data,dict): abort(400)
        db=get_db()
        try: area_id=int(data.get('area_id'))
        except (ValueError,TypeError): return jsonify(error='Selecione uma área.'),400
        if not db.execute('SELECT 1 FROM areas WHERE id=? AND listed=1',(area_id,)).fetchone(): return jsonify(error='Selecione uma área do condomínio.'),400
        person_id,score,allowed=None,None,False
        try:
            _,embedding=app.extensions['face_engine'].prepare(data.get('frame'))
            rows=db.execute('SELECT person_id,embedding,model FROM face_profiles').fetchall()
            person_id,score,reason=identify(np.frombuffer(embedding,dtype='<f4'),rows,app.config['FACE_THRESHOLD'],app.config['FACE_MARGIN'])
            if person_id is not None: allowed,reason=authorize(db,person_id,area_id)
        except (FaceInputError,FaceSetupError) as exc:
            reason=str(exc)
            if isinstance(exc,FaceSetupError): app.logger.exception('Portaria indisponível')
        except Exception:
            reference=secrets.token_hex(4);app.logger.exception('Portaria ref=%s',reference)
            reason=f'Falha técnica {reference}; consulte o diagnóstico'
        with db:
            db.execute('INSERT INTO access_events(person_id,area_id,operator_id,allowed,reason,similarity,algorithm) VALUES (?,?,?,?,?,?,?)',(person_id,area_id,g.user['id'],int(allowed),reason,score,MODEL_ID))
        row=db.execute('SELECT name FROM people WHERE id=?',(person_id,)).fetchone()
        return jsonify(allowed=bool(allowed),person=row['name'] if row else None,reason=reason,message='Acesso autorizado' if allowed else 'Acesso negado')

    def event_rows(limit,offset=0):
        clauses=[];params=[]
        if request.args.get('outcome') in ('0','1'): clauses.append('e.allowed=?');params.append(request.args['outcome'])
        area=request.args.get('area_id',type=int)
        if area: clauses.append('e.area_id=?');params.append(area)
        sql='SELECT e.*,p.name person,a.name area FROM access_events e LEFT JOIN people p ON p.id=e.person_id JOIN areas a ON a.id=e.area_id'
        if clauses: sql+=' WHERE '+' AND '.join(clauses)
        return get_db().execute(sql+' ORDER BY e.id DESC LIMIT ? OFFSET ?',params+[limit,offset]).fetchall()

    @app.get('/history')
    @login_required(roles=('administrador','supervisor'))
    def history():
        page=min(100000,max(1,request.args.get('page',1,type=int) or 1));rows=event_rows(51,(page-1)*50)
        return render_template('history.html',title='Histórico de acessos',events=rows[:50],more=len(rows)>50,page=page,areas=get_db().execute('SELECT * FROM areas ORDER BY name').fetchall())

    @app.get('/history.csv')
    @login_required(roles=('administrador','supervisor'))
    def export_history():
        output=io.StringIO();writer=csv.writer(output,delimiter=';')
        keys=['id','created_at','person','area','allowed','reason','similarity','algorithm','distance']
        writer.writerow(['Evento','Data UTC','Pessoa','Área','Autorizado','Motivo','Similaridade SFace','Modelo','Distância antiga LBPH'])
        for row in event_rows(10000):
            values=[]
            for key in keys:
                value='' if row[key] is None else str(row[key]);values.append("'"+value if value.startswith(('=','+','-','@','\r','\t')) else value)
            writer.writerow(values)
        return Response('\ufeff'+output.getvalue(),mimetype='text/csv',headers={'Content-Disposition':'attachment; filename=historico.csv'})

    def parse_money(value):
        text=str(value or '').strip().replace('R$','').replace(' ','')
        if not text:
            raise ValueError('Informe um valor.')
        if ',' in text:
            text=text.replace('.','').replace(',','.')
        try:
            amount=Decimal(text).quantize(Decimal('0.01'),rounding=ROUND_HALF_UP)
        except InvalidOperation as exc:
            raise ValueError('Informe um valor monetário válido.') from exc
        if not amount.is_finite() or amount<0 or amount>Decimal('999999999.99'):
            raise ValueError('O valor deve estar entre R$ 0,00 e R$ 999.999.999,99.')
        return int(amount*100)

    def valid_expense_month(value):
        if not re.fullmatch(r'\d{4}-\d{2}',value or ''):
            raise ValueError('Selecione um mês válido.')
        try:
            datetime.strptime(value,'%Y-%m')
        except ValueError as exc:
            raise ValueError('Selecione um mês válido.') from exc
        return value

    def expense_summary(db,month):
        rows=db.execute(
            'SELECT category,SUM(amount_cents) total FROM expenses '
            'WHERE substr(expense_date,1,7)=? GROUP BY category ORDER BY total DESC',
            (month,)
        ).fetchall()
        budgets=db.execute('SELECT category,amount_cents FROM budgets WHERE month=?',(month,)).fetchall()
        budget_map={row['category']:row['amount_cents'] for row in budgets}
        totals={row['category']:row['total'] for row in rows}
        for category in budget_map:
            totals.setdefault(category,0)
        total=sum(row['total'] for row in rows)
        budget_total=sum(budget_map.values())
        max_total=max(list(totals.values())+[1])
        categories=[
            {
                'name':name,
                'total':amount,
                'budget':budget_map.get(name,0),
                'pct':round(amount*100/max_total),
            }
            for name,amount in sorted(
                totals.items(),key=lambda item:(-item[1],normalize_finance_category(item[0]))
            )
        ]
        return total,budget_total,categories

    default_expense_categories=(
        'Água','Energia','Limpeza','Manutenção','Segurança','Jardinagem','Outros'
    )

    def normalize_finance_category(value):
        normalized=unicodedata.normalize('NFKD',str(value))
        normalized=''.join(char for char in normalized if not unicodedata.combining(char))
        return ' '.join(normalized.casefold().split())

    def finance_category_options(db):
        names=set(default_expense_categories)
        names.update(
            row['category'] for row in db.execute(
                'SELECT DISTINCT category FROM expenses WHERE category<>""'
            )
        )
        names.update(
            row['category'] for row in db.execute(
                'SELECT DISTINCT category FROM budgets WHERE category<>""'
            )
        )
        names.update(
            row['category_name'] for row in db.execute(
                'SELECT DISTINCT category_name FROM finance_category_aliases'
            )
        )
        return sorted(names,key=lambda value: normalize_finance_category(value))

    def ensure_month_open(db,month):
        if db.execute(
            'SELECT 1 FROM finance_month_closures WHERE month=?',(month,)
        ).fetchone():
            raise ValueError('Este mês está fechado para alterações.')

    def store_finance_receipt(upload):
        if not upload or not upload.filename:
            return None
        extension=Path(upload.filename).suffix.lower()
        signatures={
            '.pdf':lambda data:data.startswith(b'%PDF-'),
            '.jpg':lambda data:data.startswith(b'\xff\xd8\xff'),
            '.jpeg':lambda data:data.startswith(b'\xff\xd8\xff'),
            '.png':lambda data:data.startswith(b'\x89PNG\r\n\x1a\n'),
            '.webp':lambda data:data.startswith(b'RIFF') and data[8:12]==b'WEBP',
        }
        if extension not in signatures:
            raise ValueError('Comprovante deve ser PDF, JPG, PNG ou WEBP.')
        data=upload.stream.read(5*1024*1024+1)
        if len(data)>5*1024*1024:
            raise ValueError('O comprovante deve ter no máximo 5 MB.')
        if not signatures[extension](data):
            raise ValueError('O conteúdo do comprovante não corresponde ao formato informado.')
        directory=Path(app.instance_path)/'finance-receipts'
        directory.mkdir(parents=True,exist_ok=True)
        filename=secrets.token_hex(24)+extension
        (directory/filename).write_bytes(data)
        return filename

    def store_package_photo(upload):
        if not upload or not upload.filename:
            return None
        extension=Path(upload.filename).suffix.lower()
        signatures={
            '.jpg':lambda data:data.startswith(b'\xff\xd8\xff'),
            '.jpeg':lambda data:data.startswith(b'\xff\xd8\xff'),
            '.png':lambda data:data.startswith(b'\x89PNG\r\n\x1a\n'),
            '.webp':lambda data:data.startswith(b'RIFF') and data[8:12]==b'WEBP',
        }
        if extension not in signatures:
            raise ValueError('A foto deve ser JPG, PNG ou WEBP.')
        data=upload.stream.read(5*1024*1024+1)
        if len(data)>5*1024*1024:
            raise ValueError('A foto deve ter no máximo 5 MB.')
        if not signatures[extension](data):
            raise ValueError('O conteúdo do arquivo não corresponde ao formato de imagem informado.')
        directory=Path(app.instance_path)/'package-photos'
        directory.mkdir(parents=True,exist_ok=True)
        filename=secrets.token_hex(24)+extension
        (directory/filename).write_bytes(data)
        return filename

    def finance_charge_rows(db,month,unit_id=None):
        sql=(
            'SELECT mc.*,u.name unit_name,'
            "'Unidade' unit_type,'' section,"
            "COALESCE((SELECT p.name FROM people p WHERE p.unit_id=mc.unit_id "
            "AND p.kind='morador' AND p.active=1 AND p.approval='aprovada' "
            "AND p.owner_id IS NULL ORDER BY p.id LIMIT 1),'') owner_name,"
            'COALESCE(SUM(ci.amount_cents),0) total_cents '
            'FROM monthly_charges mc JOIN units u ON u.id=mc.unit_id '
            'LEFT JOIN charge_items ci ON ci.charge_id=mc.id '
            'WHERE mc.competence=?'
        )
        params=[month]
        if unit_id is not None:
            sql+=' AND mc.unit_id=?'
            params.append(unit_id)
        sql+=' GROUP BY mc.id ORDER BY u.name'
        result=[]
        today=datetime.now(BAHIA).date().isoformat()
        for row in db.execute(sql,params).fetchall():
            charge=dict(row)
            status=charge['status']
            if status!='pago' and charge['due_date']<today:
                status='atrasado'
            display_status={'pago':'Pago','atrasado':'Atrasado'}.get(status,'Pendente')
            items=db.execute(
                'SELECT * FROM charge_items WHERE charge_id=? ORDER BY id',
                (charge['id'],)
            ).fetchall()
            result.append({
                'charge':charge,
                'items':items,
                'display_status':display_status,
            })
        return result

    def finance_admin_investment_rows(db):
        rows=db.execute(
            'SELECT i.*,COUNT(s.unit_id) unit_count,'
            '(SELECT COUNT(DISTINCT ci.charge_id) FROM charge_items ci '
            "WHERE ci.source_type='investment' AND ci.source_id=i.id) linked_charge_count "
            'FROM investments i LEFT JOIN investment_shares s ON s.investment_id=i.id '
            'GROUP BY i.id ORDER BY i.investment_date DESC,i.id DESC'
        ).fetchall()
        result=[]
        for item in rows:
            shares=db.execute(
                'SELECT s.amount_cents,u.name,u.id unit_id,'
                "'Unidade' unit_type,'' section,"
                "COALESCE((SELECT p.name FROM people p WHERE p.unit_id=u.id "
                "AND p.kind='morador' AND p.active=1 AND p.approval='aprovada' "
                "AND p.owner_id IS NULL ORDER BY p.id LIMIT 1),'') owner_name "
                'FROM investment_shares s JOIN units u ON u.id=s.unit_id '
                'WHERE s.investment_id=? ORDER BY u.name',
                (item['id'],)
            ).fetchall()
            mapped=[]
            for share in shares:
                row=dict(share)
                row['occupancy_status']='ocupada' if row['owner_name'] else 'nao_ocupada'
                row['owner_type']='morador' if row['owner_name'] else 'empresa'
                mapped.append(row)
            result.append({
                'investment':item,
                'shares':mapped,
                'linked_charge_count':item['linked_charge_count'],
            })
        return result

    def finance_resident_investments(db,unit_id):
        if unit_id is None:
            return []
        return db.execute(
            'SELECT i.*,s.amount_cents unit_share,u.name unit_name '
            'FROM investment_shares s JOIN investments i ON i.id=s.investment_id '
            'JOIN units u ON u.id=s.unit_id WHERE s.unit_id=? '
            'ORDER BY i.investment_date DESC,i.id DESC',
            (unit_id,)
        ).fetchall()

    def applicable_condo_fee(db,month):
        return db.execute(
            'SELECT * FROM condo_fees WHERE effective_month<=? '
            'ORDER BY effective_month DESC,id DESC LIMIT 1',
            (month,)
        ).fetchone()

    @app.route('/packages',methods=['GET','POST'])
    @login_required(roles=('administrador','supervisor','porteiro','morador'))
    def packages_page():
        db=get_db()
        admin=is_admin(g.user)
        supervisor=g.user['kind']=='supervisor'
        porter=g.user['kind']=='porteiro'
        can_operate=admin or porter
        if request.method=='POST':
            if not can_operate:
                abort(403)
            photo_name=None
            try:
                unit_id=int(request.form.get('unit_id',''))
                if not db.execute('SELECT 1 FROM units WHERE id=? AND listed=1',(unit_id,)).fetchone():
                    raise ValueError('Selecione uma unidade disponível no catálogo.')
                carrier=text_field('carrier',100,False)
                package_type=text_field('package_type',60,False) or 'Encomenda'
                note=text_field('note',300,False)
                photo_name=store_package_photo(request.files.get('photo'))
                with db:
                    db.execute(
                        'INSERT INTO packages(unit_id,carrier,package_type,note,photo_file,received_by) VALUES (?,?,?,?,?,?)',
                        (unit_id,carrier,package_type,note,photo_name,g.user['id'])
                    )
                flash('Encomenda registrada para a unidade.','success')
                return redirect(url_for('packages_page'))
            except (ValueError,sqlite3.IntegrityError) as exc:
                db.rollback()
                if photo_name:
                    photo_path=Path(app.instance_path)/'package-photos'/photo_name
                    if photo_path.exists():
                        photo_path.unlink()
                flash(str(exc) if isinstance(exc,ValueError) else 'Não foi possível registrar a encomenda.','error')

        if admin or supervisor or porter:
            rows=db.execute(
                'SELECT pk.*,pk.created_at received_at,u.name unit,p.name resident FROM packages pk '
                'JOIN units u ON u.id=pk.unit_id LEFT JOIN people p ON p.id=pk.resident_id '
                'ORDER BY CASE pk.status WHEN \'aguardando\' THEN 0 ELSE 1 END,pk.id DESC LIMIT 200'
            ).fetchall()
            units=db.execute(
                "SELECT u.id,u.name,COALESCE(GROUP_CONCAT(p.name, ', '),'') resident_names "
                "FROM units u LEFT JOIN people p ON p.unit_id=u.id AND p.kind='morador' "
                "AND p.active=1 AND p.approval='aprovada' AND p.owner_id IS NULL "
                "WHERE u.listed=1 GROUP BY u.id ORDER BY u.name"
            ).fetchall() if can_operate else []
            carrier_options=db.execute(
                "SELECT DISTINCT carrier FROM packages WHERE carrier<>'' "
                "ORDER BY carrier LIMIT 50"
            ).fetchall() if can_operate else []
            residents_by_unit={}
            residents=db.execute(
                "SELECT id,name,unit_id FROM people WHERE kind='morador' AND active=1 "
                "AND approval='aprovada' AND unit_id IS NOT NULL ORDER BY name"
            ).fetchall() if porter else []
            if admin:
                residents=db.execute(
                    "SELECT id,name,unit_id FROM people WHERE kind='morador' AND active=1 "
                    "AND approval='aprovada' AND unit_id IS NOT NULL ORDER BY name"
                ).fetchall()
            for resident in residents:
                residents_by_unit.setdefault(resident['unit_id'],[]).append(resident)
        else:
            rows=db.execute(
                'SELECT pk.*,pk.created_at received_at,u.name unit,p.name resident FROM packages pk '
                'JOIN units u ON u.id=pk.unit_id LEFT JOIN people p ON p.id=pk.resident_id '
                'WHERE pk.unit_id=? OR pk.resident_id=? '
                'ORDER BY CASE pk.status WHEN \'aguardando\' THEN 0 ELSE 1 END,pk.id DESC LIMIT 200',
                (g.user['unit_id'],g.user['id'])
            ).fetchall()
            units,carrier_options,residents_by_unit=[],[],{}
        return render_template(
            'packages.html',title='Encomendas',packages=rows,units=units,
            residents_by_unit=residents_by_unit,admin=admin,porter=porter,
            can_operate=can_operate,carrier_options=carrier_options
        )

    @app.post('/packages/<int:package_id>/deliver')
    @login_required(roles=('administrador','porteiro'))
    def deliver_package(package_id):
        db=get_db()
        package=db.execute(
            "SELECT * FROM packages WHERE id=? AND status='aguardando'",(package_id,)
        ).fetchone()
        if not package:
            abort(404)
        resident_id=request.form.get('resident_id',type=int)
        resident=None
        if resident_id:
            resident=db.execute(
                "SELECT id,name FROM people WHERE id=? AND unit_id=? AND kind='morador' "
                "AND active=1 AND approval='aprovada'",
                (resident_id,package['unit_id'])
            ).fetchone()
        if not resident:
            flash('Selecione um morador ativo da unidade para registrar a retirada.','error')
        else:
            with db:
                db.execute(
                    "UPDATE packages SET status='entregue',delivered_at=?,delivered_to=?,delivered_by=? "
                    "WHERE id=? AND status='aguardando'",
                    (now_utc(),resident['name'],g.user['id'],package_id)
                )
            flash('Retirada registrada.','success')
        return redirect(url_for('packages_page'))

    @app.route('/packages/<int:package_id>/photo',methods=['GET'])
    @login_required(roles=('administrador','supervisor','porteiro','morador'))
    def package_photo(package_id):
        package=get_db().execute(
            'SELECT unit_id,resident_id,photo_file FROM packages WHERE id=?',
            (package_id,)
        ).fetchone()
        if not package or not package['photo_file']:
            abort(404)
        if g.user['kind']=='morador' and (
            package['unit_id']!=g.user['unit_id']
            and package['resident_id']!=g.user['id']
        ):
            abort(404)
        filename=package['photo_file']
        match=re.fullmatch(r'([0-9a-f]{48})\.(jpg|jpeg|png|webp)',filename)
        if not match:
            abort(404)
        path=Path(app.instance_path)/'package-photos'/filename
        if not path.is_file():
            abort(404)
        content_types={
            'jpg':'image/jpeg',
            'jpeg':'image/jpeg',
            'png':'image/png',
            'webp':'image/webp',
        }
        return send_file(
            path,as_attachment=False,download_name='foto-encomenda.'+match.group(2),
            mimetype=content_types[match.group(2)],max_age=0
        )

    @app.route('/finances',methods=['GET','POST'])
    @login_required(roles=('administrador','supervisor','morador'))
    def finances():
        db=get_db()
        admin=is_admin(g.user)
        resident=g.user['kind']=='morador'
        today=datetime.now(BAHIA).date().isoformat()
        current_month=datetime.now(BAHIA).strftime('%Y-%m')
        try:
            month=valid_expense_month(request.values.get('month',current_month)[:7])
        except ValueError:
            month=current_month

        if request.method=='POST':
            action=request.form.get('action','')
            try:
                if action in ('simulate','remove_simulation','clear_simulations'):
                    simulation_key='finance_simulations_'+month
                    saved=list(session.get(simulation_key,[]))
                    if action=='simulate':
                        category=text_field('category',60)
                        percent=Decimal(request.form.get('percent','0').replace(',','.'))
                        if not percent.is_finite() or not Decimal('0')<percent<=Decimal('100'):
                            raise ValueError('Informe uma redução entre 0,1 e 100%.')
                        saved=[item for item in saved if item['category']!=category]
                        saved.append({'category':category,'percent':str(percent)})
                        session[simulation_key]=saved[-12:]
                        flash('Cenário adicionado à simulação.','success')
                    elif action=='remove_simulation':
                        category=text_field('category',60)
                        session[simulation_key]=[
                            item for item in saved if item['category']!=category
                        ]
                    else:
                        session.pop(simulation_key,None)
                    return redirect(url_for('finances',month=month))

                if not admin:
                    abort(403)

                if action=='close_month':
                    ensure_month_open(db,month)
                    with db:
                        db.execute(
                            'INSERT INTO finance_month_closures(month,closed_by,closed_at) '
                            'VALUES (?,?,?)',
                            (month,g.user['id'],now_utc())
                        )
                    flash('Mês fechado para novos lançamentos.','success')
                    return redirect(url_for('finances',month=month))

                if action=='expense':
                    expense_date=text_field('date',10)
                    datetime.strptime(expense_date,'%Y-%m-%d')
                    if expense_date>today:
                        raise ValueError('Despesas futuras não podem ser registradas.')
                    expense_month=valid_expense_month(expense_date[:7])
                    ensure_month_open(db,expense_month)
                    category=text_field('category',60)
                    description=text_field('description',160)
                    supplier=text_field('supplier',120,False)
                    document_number=text_field('document_number',60,False)
                    cents=parse_money(request.form.get('amount'))
                    receipt_name=store_finance_receipt(request.files.get('receipt'))
                    saved=False
                    try:
                        with db:
                            db.execute(
                                'INSERT INTO expenses(expense_date,category,description,supplier,'
                                'document_number,receipt_file,amount_cents,created_by) '
                                'VALUES (?,?,?,?,?,?,?,?)',
                                (
                                    expense_date,category,description,supplier,document_number,
                                    receipt_name,cents,g.user['id']
                                )
                            )
                        saved=True
                    finally:
                        if receipt_name and not saved:
                            receipt_path=Path(app.instance_path)/'finance-receipts'/receipt_name
                            if receipt_path.exists():
                                receipt_path.unlink()
                    flash('Despesa registrada.','success')
                    return redirect(url_for('finances',month=expense_month))

                if action=='budget':
                    ensure_month_open(db,month)
                    category=text_field('category',60)
                    cents=parse_money(request.form.get('amount'))
                    with db:
                        db.execute(
                            'INSERT INTO budgets(month,category,amount_cents,created_by) '
                            'VALUES (?,?,?,?) ON CONFLICT(month,category) DO UPDATE SET '
                            'amount_cents=excluded.amount_cents,created_by=excluded.created_by',
                            (month,category,cents,g.user['id'])
                        )
                    flash('Orçamento atualizado.','success')
                    return redirect(url_for('finances',month=month))

                if action=='import':
                    ensure_month_open(db,month)
                    upload=request.files.get('file')
                    if not upload or not upload.filename.lower().endswith('.csv'):
                        raise ValueError('Selecione um arquivo CSV.')
                    raw=upload.read(2*1024*1024+1)
                    if len(raw)>2*1024*1024:
                        raise ValueError('O CSV deve ter no máximo 2 MB.')
                    text=raw.decode('utf-8-sig')
                    try:
                        dialect=csv.Sniffer().sniff(text[:4096],delimiters=';,')
                    except csv.Error:
                        dialect=csv.excel
                        dialect.delimiter=';'
                    reader=csv.DictReader(io.StringIO(text),dialect=dialect)
                    headers={
                        normalize_finance_category(header):header
                        for header in (reader.fieldnames or [])
                    }
                    columns={
                        'date':headers.get('data'),
                        'category':headers.get('categoria'),
                        'description':headers.get('descricao'),
                        'supplier':headers.get('fornecedor'),
                        'document_number':headers.get('documento/nf') or headers.get('documento'),
                        'amount':headers.get('valor'),
                    }
                    if not all(columns[key] for key in ('date','category','description','amount')):
                        raise ValueError('O CSV precisa de Data, Categoria, Descrição e Valor.')

                    known={
                        normalize_finance_category(name):name
                        for name in finance_category_options(db)
                    }
                    known.update({
                        row['normalized_name']:row['category_name']
                        for row in db.execute(
                            'SELECT normalized_name,category_name FROM finance_category_aliases'
                        )
                    })
                    preview_rows=[]
                    for line_number,row in enumerate(reader,start=2):
                        if line_number>2002:
                            raise ValueError('O CSV pode conter no máximo 2.000 despesas.')
                        if not any(value for value in row.values() if value):
                            continue
                        raw_date=str(row.get(columns['date']) or '').strip()
                        try:
                            parsed_date=(
                                datetime.strptime(raw_date,'%d/%m/%Y')
                                if '/' in raw_date else
                                datetime.strptime(raw_date,'%Y-%m-%d')
                            )
                        except ValueError as exc:
                            raise ValueError(f'Data inválida na linha {line_number}.') from exc
                        category=str(row.get(columns['category']) or '').strip()
                        description=str(row.get(columns['description']) or '').strip()
                        supplier=(
                            str(row.get(columns['supplier']) or '').strip()
                            if columns['supplier'] else ''
                        )
                        document_number=(
                            str(row.get(columns['document_number']) or '').strip()
                            if columns['document_number'] else ''
                        )
                        if (
                            not category or len(category)>60 or not description
                            or len(description)>160 or len(supplier)>120
                            or len(document_number)>60
                        ):
                            raise ValueError(
                                f'Confira categoria, descrição e fornecedor na linha {line_number}.'
                            )
                        amount_cents=parse_money(row.get(columns['amount']))
                        normalized=normalize_finance_category(category)
                        preview_rows.append({
                            'line':line_number,
                            'date':parsed_date.strftime('%Y-%m-%d'),
                            'future':parsed_date.date().isoformat()>today,
                            'raw_category':category,
                            'category':known.get(normalized,''),
                            'needs_category':normalized not in known,
                            'description':description,
                            'supplier':supplier,
                            'document_number':document_number,
                            'amount_cents':amount_cents,
                        })
                    if not preview_rows:
                        raise ValueError('O CSV não contém despesas para importar.')
                    token=secrets.token_urlsafe(24)
                    with db:
                        db.execute(
                            'DELETE FROM finance_import_previews WHERE created_at<?',
                            (time.time()-1800,)
                        )
                        db.execute(
                            'INSERT INTO finance_import_previews(token,user_id,month,rows_json,created_at) '
                            'VALUES (?,?,?,?,?)',
                            (
                                token,g.user['id'],month,
                                json.dumps(preview_rows,ensure_ascii=False),time.time()
                            )
                        )
                    return redirect(url_for('finances',month=month,preview=token))

                if action=='confirm_import':
                    token=text_field('preview_token',100)
                    preview=db.execute(
                        'SELECT * FROM finance_import_previews WHERE token=? AND user_id=?',
                        (token,g.user['id'])
                    ).fetchone()
                    if not preview or preview['created_at']<time.time()-1800:
                        raise ValueError('A conferência expirou. Importe o CSV novamente.')
                    rows=json.loads(preview['rows_json'])
                    inserted=skipped=0
                    with db:
                        for item in rows:
                            expense_date=text_field(f"date_{item['line']}",10)
                            datetime.strptime(expense_date,'%Y-%m-%d')
                            if expense_date>today:
                                raise ValueError(
                                    f'A data da linha {item["line"]} ainda está no futuro.'
                                )
                            expense_month=valid_expense_month(expense_date[:7])
                            ensure_month_open(db,expense_month)
                            selected=request.form.get(f"category_{item['line']}",'').strip()
                            if selected=='__new__':
                                category=request.form.get(
                                    f"new_category_{item['line']}",''
                                ).strip()
                                if not category or len(category)>60:
                                    raise ValueError(
                                        f'Informe uma categoria válida na linha {item["line"]}.'
                                    )
                            else:
                                options=finance_category_options(db)
                                category=next(
                                    (
                                        option for option in options
                                        if option==selected
                                    ),
                                    None
                                )
                                if not category:
                                    raise ValueError(
                                        f'Selecione uma categoria válida na linha {item["line"]}.'
                                    )
                            normalized=normalize_finance_category(item['raw_category'])
                            if normalized!=normalize_finance_category(category):
                                db.execute(
                                    'INSERT INTO finance_category_aliases(normalized_name,category_name) '
                                    'VALUES (?,?) ON CONFLICT(normalized_name) DO UPDATE SET '
                                    'category_name=excluded.category_name',
                                    (normalized,category)
                                )
                            import_key=hashlib.sha256(
                                f"{expense_date}|{category.casefold()}|"
                                f"{item['description'].casefold()}|"
                                f"{item['supplier'].casefold()}|{item['amount_cents']}".encode()
                            ).hexdigest()
                            cursor=db.execute(
                                'INSERT OR IGNORE INTO expenses(expense_date,category,description,supplier,'
                                'document_number,amount_cents,source,import_key,created_by) '
                                'VALUES (?,?,?,?,?, ?,\'csv\',?,?)',
                                (
                                    expense_date,category,item['description'],item['supplier'],
                                    item['document_number'],item['amount_cents'],import_key,g.user['id']
                                )
                            )
                            if cursor.rowcount:
                                inserted+=1
                            else:
                                skipped+=1
                        db.execute(
                            'DELETE FROM finance_import_previews WHERE token=?',
                            (token,)
                        )
                    flash(
                        f'Importação concluída: {inserted} incluída(s), '
                        f'{skipped} duplicada(s) ignorada(s).',
                        'success'
                    )
                    return redirect(url_for('finances',month=preview['month']))

                if action=='cancel_import':
                    token=text_field('preview_token',100)
                    with db:
                        db.execute(
                            'DELETE FROM finance_import_previews WHERE token=? AND user_id=?',
                            (token,g.user['id'])
                        )
                    return redirect(url_for('finances',month=month))

                raise ValueError('Ação financeira desconhecida.')
            except (ValueError,InvalidOperation,UnicodeDecodeError,csv.Error) as exc:
                db.rollback()
                flash(str(exc) or 'Confira os dados informados.','error')

        total,budget_total,categories=expense_summary(db,month)
        previous_month=(
            datetime.strptime(month+'-01','%Y-%m-%d')-timedelta(days=1)
        ).strftime('%Y-%m')
        previous_total=db.execute(
            'SELECT COALESCE(SUM(amount_cents),0) FROM expenses WHERE substr(expense_date,1,7)=?',
            (previous_month,)
        ).fetchone()[0]
        budgeted_names={row['name'] for row in categories if row['budget']}
        budgeted_spend=sum(row['total'] for row in categories if row['name'] in budgeted_names)
        budget_usage=round(budgeted_spend*100/budget_total,1) if budget_total else None
        budget_balance=budget_total-budgeted_spend if budget_total else None
        variation=round((total-previous_total)*100/previous_total,1) if previous_total else None
        leader=next((category for category in categories if category['total']),None)
        leader_share=round(leader['total']*100/total,1) if leader and total else 0

        cursor=datetime.strptime(month+'-01','%Y-%m-%d')
        month_names=['Jan','Fev','Mar','Abr','Mai','Jun','Jul','Ago','Set','Out','Nov','Dez']
        trend=[]
        trend_months=[]
        for offset in range(5,-1,-1):
            year=cursor.year
            month_number=cursor.month-offset
            while month_number<=0:
                year-=1
                month_number+=12
            key=f'{year:04d}-{month_number:02d}'
            trend_months.append(key)
            value=db.execute(
                'SELECT COALESCE(SUM(amount_cents),0) FROM expenses WHERE substr(expense_date,1,7)=?',
                (key,)
            ).fetchone()[0]
            trend.append({
                'key':key,
                'label':f'{month_names[month_number-1]}/{str(year)[2:]}',
                'total':value,
            })
        trend_max=max([item['total'] for item in trend]+[1])
        for item in trend:
            item['pct']=round(item['total']*100/trend_max)
        month_indexes={key:index for index,key in enumerate(trend_months)}
        trend_values={
            category['name']:[0]*len(trend_months)
            for category in categories
        }
        placeholders=','.join('?' for _ in trend_months)
        for row in db.execute(
            'SELECT substr(expense_date,1,7) month,category,SUM(amount_cents) total '
            f'FROM expenses WHERE substr(expense_date,1,7) IN ({placeholders}) '
            'GROUP BY substr(expense_date,1,7),category',
            trend_months
        ):
            if row['category'] in trend_values:
                trend_values[row['category']][month_indexes[row['month']]]=row['total']
        category_trends=[
            {'name':name,'values':values}
            for name,values in trend_values.items()
        ]

        simulation_key='finance_simulations_'+month
        simulations=[]
        for item in session.get(simulation_key,[]):
            current=db.execute(
                'SELECT COALESCE(SUM(amount_cents),0) FROM expenses '
                'WHERE substr(expense_date,1,7)=? AND category=?',
                (month,item['category'])
            ).fetchone()[0]
            percent=Decimal(item['percent'])
            saving=int(
                (Decimal(current)*percent/100).quantize(
                    Decimal('1'),rounding=ROUND_HALF_UP
                )
            )
            simulations.append({
                'category':item['category'],
                'percent':format(percent.normalize(),'f'),
                'monthly':saving,
                'annual':saving*12,
            })
        potential_monthly=(
            sum(item['monthly'] for item in simulations)
            if simulations else round(leader['total']*10/100) if leader else 0
        )
        potential_annual=potential_monthly*12
        potential_rate=10

        insights=[]
        if variation is not None:
            insights.append(
                f'As despesas variaram {abs(variation):.1f}% em relação ao mês anterior.'
            )
        if budget_balance is not None:
            insights.append(
                'O orçamento mensal foi ultrapassado.'
                if budget_balance<0 else
                f'Restam {brl(budget_balance)} nas categorias com limite definido.'
            )
        if leader:
            insights.append(
                f'{leader["name"]} representa {leader_share:.1f}% das despesas do mês.'
            )

        month_closed_row=db.execute(
            'SELECT c.*,p.name closed_by_name FROM finance_month_closures c '
            'LEFT JOIN people p ON p.id=c.closed_by WHERE c.month=?',
            (month,)
        ).fetchone()
        month_closed=month_closed_row is not None
        expenses=(
            db.execute(
                'SELECT * FROM expenses WHERE substr(expense_date,1,7)=? '
                'ORDER BY expense_date DESC,id DESC LIMIT 500',
                (month,)
            ).fetchall()
            if admin else []
        )
        preview=None
        preview_token=request.args.get('preview','')
        if preview_token:
            preview_row=db.execute(
                'SELECT * FROM finance_import_previews WHERE token=? AND user_id=?',
                (preview_token,g.user['id'])
            ).fetchone()
            if preview_row and preview_row['created_at']>=time.time()-1800:
                preview={
                    'token':preview_row['token'],
                    'rows':json.loads(preview_row['rows_json']),
                }
            else:
                flash('A conferência expirou. Importe o CSV novamente.','error')

        page=render_template(
            'finances.html',
            title='Custos e transparência',
            admin=admin,
            resident=resident,
            month=month,
            today_date=today,
            total=total,
            budget_total=budget_total,
            previous_total=previous_total,
            categories=categories,
            expenses=expenses,
            budget_usage=budget_usage,
            budget_balance=budget_balance,
            variation=variation,
            leader=leader,
            leader_share=leader_share,
            potential_monthly=potential_monthly,
            potential_annual=potential_annual,
            potential_rate=potential_rate,
            simulations=simulations,
            trend=trend,
            category_trends=category_trends,
            insights=insights,
            month_closed=month_closed,
            closure=month_closed_row,
            can_close_month=admin and not month_closed,
            current_fee=applicable_condo_fee(db,month),
            charge_rows=(
                finance_charge_rows(
                    db,month,g.user['unit_id'] if resident else None
                )
                if admin or resident else []
            ),
            investment_rows=finance_admin_investment_rows(db) if admin else [],
            resident_investment_rows=(
                finance_resident_investments(db,g.user['unit_id'])
                if resident else []
            ),
            expense_category_options=finance_category_options(db),
            supplier_options=db.execute(
                'SELECT DISTINCT supplier FROM expenses WHERE supplier<>"" '
                'ORDER BY supplier LIMIT 100'
            ).fetchall(),
            import_preview=preview,
        )
        return Response(
            page,
            mimetype='text/html',
            headers={'Cache-Control':'no-store'},
        )

    @app.get('/finances/report.pdf')
    @login_required(roles=('administrador','supervisor','morador'))
    def finance_report_pdf():
        db=get_db()
        try:
            month=valid_expense_month(request.args.get('month',''))
        except ValueError:
            abort(400)
        admin=is_admin(g.user)
        total,budget_total,categories=expense_summary(db,month)
        lines=[
            'Security Residence — Relatório financeiro',
            f'Competência: {month[5:7]}/{month[:4]}',
            f'Total de despesas: {brl(total)}',
            f'Orçamento monitorado: {brl(budget_total)}',
            '',
            'Despesas por categoria:',
        ]
        lines.extend(
            f'{item["name"]}: {brl(item["total"])}' for item in categories
        )
        if admin:
            lines.extend(('', 'Lançamentos detalhados:'))
            for item in db.execute(
                'SELECT expense_date,category,description,supplier,document_number,amount_cents '
                'FROM expenses WHERE substr(expense_date,1,7)=? '
                'ORDER BY expense_date,id LIMIT 2000',
                (month,)
            ):
                lines.append(
                    f'{item["expense_date"]} | {item["category"]} | '
                    f'{item["description"]} | {item["supplier"] or "—"} | '
                    f'{item["document_number"] or "—"} | {brl(item["amount_cents"])}'
                )
        else:
            lines.append(
                'Relatório consolidado. Lançamentos individuais e fornecedores '
                'são restritos à administração.'
            )
        return Response(
            finance_pdf(lines),
            mimetype='application/pdf',
            headers={
                'Content-Disposition':f'inline; filename=relatorio-financeiro-{month}.pdf',
                'X-Content-Type-Options':'nosniff',
                'Cache-Control':'no-store',
            }
        )

    @app.post('/finances/condo-fee')
    @login_required(admin=True)
    def save_condo_fee():
        db=get_db()
        try:
            raw_month=text_field('effective_month',7)
            effective_month=datetime.strptime(raw_month,'%m/%Y').strftime('%Y-%m')
            amount=parse_money(request.form.get('amount'))
            due_day=int(request.form.get('due_day',''))
            if amount<=0 or not 1<=due_day<=28:
                raise ValueError('Informe uma taxa positiva e vencimento entre os dias 1 e 28.')
            if db.execute(
                'SELECT 1 FROM monthly_charges WHERE competence>=? LIMIT 1',
                (effective_month,)
            ).fetchone():
                raise ValueError(
                    'Já existem cobranças geradas a partir dessa competência. '
                    'Cadastre a nova vigência para um mês ainda não faturado.'
                )
            with db:
                db.execute(
                    'INSERT INTO condo_fees(effective_month,amount_cents,due_day,created_by) '
                    'VALUES (?,?,?,?)',
                    (effective_month,amount,due_day,g.user['id'])
                )
            flash('Nova vigência da taxa condominial cadastrada.','success')
            return redirect(url_for('finances',month=effective_month))
        except (ValueError,InvalidOperation) as exc:
            db.rollback()
            flash(str(exc),'error')
            return redirect(url_for('finances'))

    @app.post('/finances/charges/generate')
    @login_required(admin=True)
    def generate_monthly_charges():
        db=get_db()
        try:
            raw_month=text_field('competence',7)
            competence=datetime.strptime(raw_month,'%m/%Y').strftime('%Y-%m')
            ensure_month_open(db,competence)
            fee=applicable_condo_fee(db,competence)
            if not fee:
                raise ValueError('Cadastre uma taxa vigente antes de gerar cobranças.')
            units=db.execute(
                'SELECT id FROM units WHERE listed=1 ORDER BY id'
            ).fetchall()
            if not units:
                raise ValueError('Não há unidades disponíveis para gerar cobranças.')
            existing=db.execute(
                'SELECT COUNT(*) FROM monthly_charges WHERE competence=?',
                (competence,)
            ).fetchone()[0]
            if existing:
                raise ValueError('As cobranças desta competência já foram geradas.')
            month_start=datetime.strptime(competence+'-01','%Y-%m-%d')
            next_month=(month_start.replace(day=28)+timedelta(days=4)).replace(day=1)
            due_date=next_month.replace(day=fee['due_day']).strftime('%Y-%m-%d')
            investments=db.execute(
                "SELECT i.*,s.unit_id,s.amount_cents unit_share FROM investments i "
                "JOIN investment_shares s ON s.investment_id=i.id "
                "WHERE i.status IN ('aprovado','executado') ORDER BY i.id"
            ).fetchall()
            current_index=month_start.year*12+month_start.month
            notifications_created=0
            with db:
                for unit in units:
                    charge_id=db.execute(
                        'INSERT INTO monthly_charges(unit_id,competence,due_date,created_by) '
                        'VALUES (?,?,?,?)',
                        (unit['id'],competence,due_date,g.user['id'])
                    ).lastrowid
                    db.execute(
                        'INSERT INTO charge_items(charge_id,item_key,description,amount_cents,'
                        'source_type,source_id) VALUES (?,?,?,?,?,?)',
                        (
                            charge_id,f'fee:{fee["id"]}','Taxa condominial',
                            fee['amount_cents'],'condo_fee',fee['id']
                        )
                    )
                    for investment in investments:
                        if investment['unit_id']!=unit['id']:
                            continue
                        invest_month=datetime.strptime(
                            investment['investment_date'][:7]+'-01','%Y-%m-%d'
                        )
                        first_index=invest_month.year*12+invest_month.month
                        installment=current_index-first_index+1
                        if not 1<=installment<=investment['installments']:
                            continue
                        base,remainder=divmod(
                            investment['unit_share'],investment['installments']
                        )
                        installment_amount=base+(
                            remainder if installment==investment['installments'] else 0
                        )
                        db.execute(
                            'INSERT INTO charge_items(charge_id,item_key,description,amount_cents,'
                            'installment_number,installment_total,source_type,source_id) '
                            'VALUES (?,?,?,?,?,?,?,?)',
                            (
                                charge_id,
                                f'investment:{investment["id"]}:{installment}',
                                investment['title'],installment_amount,installment,
                                investment['installments'],'investment',investment['id']
                            )
                        )
                    recipient=db.execute(
                        "SELECT id FROM people WHERE kind='morador' AND unit_id=? "
                        "AND owner_id IS NULL AND active=1 AND approval='aprovada' "
                        "AND password_hash IS NOT NULL ORDER BY id LIMIT 1",
                        (unit['id'],)
                    ).fetchone()
                    if recipient:
                        db.execute(
                            'INSERT INTO finance_notifications(recipient_id,charge_id) '
                            'VALUES (?,?)',
                            (recipient['id'],charge_id)
                        )
                        notifications_created+=1
            flash(
                f'Cobranças geradas para {len(units)} unidade(s), com vencimento em '
                f'{due_date[8:10]}/{due_date[5:7]}/{due_date[:4]}. '
                f'{notifications_created} responsável(is) receberá(ão) aviso interno.',
                'success'
            )
            return redirect(url_for('finances',month=competence))
        except (ValueError,InvalidOperation) as exc:
            db.rollback()
            flash(str(exc),'error')
            return redirect(url_for('finances'))

    @app.get('/finances/charges/<int:charge_id>.pdf')
    @login_required(roles=('administrador','morador'))
    def charge_document_pdf(charge_id):
        db=get_db()
        charge=db.execute(
            'SELECT c.*,u.name unit_name FROM monthly_charges c '
            'JOIN units u ON u.id=c.unit_id WHERE c.id=?',
            (charge_id,)
        ).fetchone()
        if not charge:
            abort(404)
        if not is_admin(g.user) and charge['unit_id']!=g.user['unit_id']:
            abort(403)
        items=db.execute(
            'SELECT * FROM charge_items WHERE charge_id=? ORDER BY id',
            (charge_id,)
        ).fetchall()
        total=sum(item['amount_cents'] for item in items)
        lines=[
            'Security Residence — Documento de cobrança',
            f'Unidade: {charge["unit_name"]}',
            f'Competência: {charge["competence"][5:7]}/{charge["competence"][:4]}',
            f'Vencimento: {charge["due_date"][8:10]}/{charge["due_date"][5:7]}/{charge["due_date"][:4]}',
            '',
            'Itens:',
        ]
        for item in items:
            suffix=(
                f' — parcela {item["installment_number"]}/{item["installment_total"]}'
                if item['installment_number'] else ''
            )
            lines.append(f'{item["description"]}{suffix}: {brl(item["amount_cents"])}')
        lines.extend(('',f'Total: {brl(total)}',f'Situação: {charge["status"].capitalize()}'))
        if charge['status']!='pago' and charge['due_date']<datetime.now(BAHIA).date().isoformat():
            lines[-1]='Situação: Atrasado'
        return Response(
            finance_pdf(lines),
            mimetype='application/pdf',
            headers={
                'Content-Disposition':f'inline; filename=cobranca-{charge_id}.pdf',
                'X-Content-Type-Options':'nosniff',
                'Cache-Control':'no-store',
            }
        )

    @app.post('/finances/investments')
    @login_required(admin=True)
    def create_investment():
        db=get_db()
        try:
            title=text_field('title',120)
            description=text_field('description',300,False)
            date_value=datetime.strptime(
                text_field('investment_date_br',10),'%d/%m/%Y'
            ).strftime('%Y-%m-%d')
            amount=parse_money(request.form.get('amount'))
            installments=int(request.form.get('installments',''))
            status=request.form.get('status','planejado')
            if amount<=0 or not 1<=installments<=120:
                raise ValueError('Informe um valor positivo e de 1 a 120 parcelas.')
            if status not in ('planejado','aprovado','executado'):
                raise ValueError('Selecione uma situação válida.')
            if status in ('aprovado','executado'):
                start=datetime.strptime(date_value[:7]+'-01','%Y-%m-%d')
                end_index=start.year*12+(start.month-1)+installments
                end_month=f'{end_index//12:04d}-{end_index%12+1:02d}'
                if db.execute(
                    'SELECT 1 FROM monthly_charges WHERE competence>=? AND competence<? LIMIT 1',
                    (date_value[:7],end_month)
                ).fetchone():
                    raise ValueError(
                        'Já existem cobranças no período deste investimento. '
                        'Cadastre-o antes de gerar as cobranças.'
                    )
            units=db.execute(
                'SELECT id FROM units WHERE listed=1 ORDER BY id'
            ).fetchall()
            if not units:
                raise ValueError('Não há unidades disponíveis para rateio.')
            base,remainder=divmod(amount,len(units))
            with db:
                investment_id=db.execute(
                    'INSERT INTO investments(title,description,investment_date,amount_cents,'
                    'installments,status,created_by) VALUES (?,?,?,?,?,?,?)',
                    (title,description,date_value,amount,installments,status,g.user['id'])
                ).lastrowid
                db.executemany(
                    'INSERT INTO investment_shares(investment_id,unit_id,amount_cents) '
                    'VALUES (?,?,?)',
                    [
                        (
                            investment_id,unit['id'],
                            base+(1 if index<remainder else 0)
                        )
                        for index,unit in enumerate(units)
                    ]
                )
            flash(
                f'Benfeitoria cadastrada e rateada entre {len(units)} unidade(s).',
                'success'
            )
        except (ValueError,InvalidOperation,sqlite3.IntegrityError) as exc:
            db.rollback()
            flash(str(exc) or 'Não foi possível cadastrar a benfeitoria.','error')
        return redirect(url_for('finances',month=request.form.get('month','')))

    @app.post('/finances/investments/<int:investment_id>/delete')
    @login_required(admin=True)
    def delete_investment(investment_id):
        db=get_db()
        investment=db.execute(
            'SELECT id FROM investments WHERE id=?',(investment_id,)
        ).fetchone()
        if not investment:
            abort(404)
        linked=db.execute(
            "SELECT COUNT(*) FROM charge_items WHERE source_type='investment' AND source_id=?",
            (investment_id,)
        ).fetchone()[0]
        if linked:
            flash(
                'Exclusão bloqueada: há cobranças vinculadas a esta benfeitoria.',
                'error'
            )
        else:
            with db:
                db.execute('DELETE FROM investments WHERE id=?',(investment_id,))
            flash('Benfeitoria excluída.','success')
        return redirect(url_for('finances',month=request.form.get('month','')))

    @app.get('/finances/expenses/<int:expense_id>/receipt')
    @login_required(admin=True)
    def finance_receipt(expense_id):
        row=get_db().execute(
            'SELECT receipt_file FROM expenses WHERE id=?',(expense_id,)
        ).fetchone()
        if not row:
            abort(404)
        filename=row['receipt_file']
        if not filename or Path(filename).name!=filename:
            abort(404)
        path=Path(app.instance_path)/'finance-receipts'/filename
        if not path.is_file():
            abort(404)
        response=send_file(
            path,
            as_attachment=True,
            download_name='comprovante'+path.suffix.lower(),
            mimetype={
                '.pdf':'application/pdf',
                '.jpg':'image/jpeg',
                '.jpeg':'image/jpeg',
                '.png':'image/png',
                '.webp':'image/webp',
            }.get(path.suffix.lower(),'application/octet-stream')
        )
        response.headers['X-Content-Type-Options']='nosniff'
        response.headers['Cache-Control']='no-store'
        return response

    @app.post('/finances/expenses/<int:expense_id>/receipt')
    @login_required(admin=True)
    def attach_expense_receipt(expense_id):
        db=get_db()
        expense=db.execute(
            'SELECT * FROM expenses WHERE id=?',(expense_id,)
        ).fetchone()
        if not expense:
            abort(404)
        try:
            ensure_month_open(db,expense['expense_date'][:7])
            receipt_name=store_finance_receipt(request.files.get('receipt'))
            if not receipt_name:
                raise ValueError('Selecione um comprovante.')
            old_name=expense['receipt_file']
            saved=False
            try:
                with db:
                    db.execute(
                        'UPDATE expenses SET receipt_file=? WHERE id=?',
                        (receipt_name,expense_id)
                    )
                saved=True
            finally:
                if not saved:
                    receipt_path=Path(app.instance_path)/'finance-receipts'/receipt_name
                    if receipt_path.exists():
                        receipt_path.unlink()
            if old_name and Path(old_name).name==old_name:
                old_path=Path(app.instance_path)/'finance-receipts'/old_name
                if old_path.exists():
                    old_path.unlink()
            flash('Comprovante anexado.','success')
        except ValueError as exc:
            db.rollback()
            flash(str(exc),'error')
        return redirect(url_for('finances',month=expense['expense_date'][:7]))

    @app.get('/diagnostic')
    @login_required(admin=True)
    def diagnostic():
        try: status=app.extensions['face_engine'].check();ok=True
        except Exception as exc:
            app.logger.exception('Diagnóstico facial');status=str(exc) if isinstance(exc,FaceSetupError) else 'Falha técnica. Execute diagnostico_windows.bat e consulte instance/diagnostico.log.';ok=False
        return render_template('diagnostic.html',title='Diagnóstico',status=status,ok=ok)

    @app.cli.command('seed-demo')
    def seed_demo():
        database=Path(app.config['DATABASE']).resolve()
        default_database=(Path(app.instance_path)/'residence.sqlite3').resolve()
        if not os.getenv('SR_DATABASE') or database==default_database:
            raise click.ClickException(
                'Defina SR_DATABASE=instance\\demo.sqlite3 para usar '
                'um banco de demonstração separado.'
            )

        db=get_db()
        tables=(
            'people','face_profiles','access_events','permissions',
            'permission_notifications','login_attempts','packages','expenses',
            'budgets','finance_month_closures','condo_fees','monthly_charges',
            'charge_items','finance_notifications','investments',
            'investment_shares','finance_category_aliases','finance_import_previews'
        )
        has_records=any(
            db.execute(f'SELECT 1 FROM {table} LIMIT 1').fetchone()
            for table in tables
        )
        if has_records:
            raise click.ClickException(
                'O banco selecionado não está vazio. Os dados existentes '
                'foram preservados; escolha um banco de demonstração novo.'
            )

        accounts=(
            (
                'Porteiro de demonstração',
                'DEMO-PORTEIRO',
                'porteiro',
                'porteiro01@securityresidence.com',
                'Porteiro123',
            ),
            (
                'Supervisor de demonstração',
                'DEMO-SUPERVISOR',
                'supervisor',
                'supervisor@securityresidence.com',
                'Supervisor123',
            ),
            (
                'Administrador de demonstração',
                'DEMO-ADMIN',
                'administrador',
                'Admin123@adm.com',
                'Admin12345',
            ),
        )
        resident_accounts=(
            ('Morador Casa 10','DEMO-MORADOR-10','morador10@example.test','Morador10!','Casa 10'),
            ('Morador Casa 19','DEMO-MORADOR-19','morador19@example.test','Morador19!','Casa 19'),
            ('Morador Casa 27','DEMO-MORADOR-27','morador27@example.test','Morador27!','Casa 27'),
            ('Morador Casa 34','DEMO-MORADOR-34','morador34@example.test','Morador34!','Casa 34'),
            ('Morador Casa 41','DEMO-MORADOR-41','morador41@example.test','Morador41!','Casa 41'),
            ('Morador Casa 49','DEMO-MORADOR-49','morador49@example.test','Morador49!','Casa 49'),
        )
        try:
            with db:
                for name,identifier,kind,email,password in accounts:
                    password_hash=valid_password(password,password)
                    db.execute(
                        'INSERT INTO people(name,identifier,kind,email,password_hash) '
                        'VALUES (?,?,?,?,?)',
                        (
                            name,identifier,kind,email,
                            password_hash
                        )
                    )
                for name,identifier,email,password,unit_name in resident_accounts:
                    unit=db.execute(
                        'SELECT id FROM units WHERE name=? AND listed=1',
                        (unit_name,)
                    ).fetchone()
                    if not unit:
                        raise ValueError(
                            f'A unidade de demonstração {unit_name} não existe.'
                        )
                    db.execute(
                        "INSERT INTO people(name,identifier,kind,unit_id,email,password_hash) "
                        "VALUES (?,?,'morador',?,?,?)",
                        (
                            name,identifier,unit['id'],email,
                            generate_password_hash(password)
                        )
                    )
        except (ValueError,sqlite3.IntegrityError) as exc:
            db.rollback()
            raise click.ClickException(
                'Não foi possível criar as contas de demonstração.'
            ) from exc

        click.echo(
            'Contas de demonstração de equipe e moradores criadas no banco selecionado. '
            'Use apenas localmente; as credenciais são públicas.'
        )

    @app.cli.command('create-admin')
    @click.option('--email',prompt='E-mail do administrador')
    @click.option('--name',prompt='Nome',default='Administrador')
    @click.password_option(confirmation_prompt=True)
    def create_admin(email,name,password):
        try: email=valid_email(email);hashed=valid_password(password,password)
        except ValueError as exc: raise click.ClickException(str(exc))
        db=get_db()
        if db.execute("SELECT 1 FROM people WHERE kind='administrador'").fetchone(): raise click.ClickException('Administrador já existe. Use reset-password se necessário.')
        try:
            with db: db.execute("INSERT INTO people(name,identifier,kind,email,password_hash) VALUES (?,?,'administrador',?,?)",(name,'ADMIN-'+secrets.token_hex(4),email,hashed))
        except sqlite3.IntegrityError: raise click.ClickException('Este e-mail já está cadastrado.')
        click.echo('Administrador criado. Entre pela página de login.')

    @app.cli.command('reset-password')
    @click.option('--email',prompt='E-mail')
    @click.password_option(confirmation_prompt=True)
    def reset_password(email,password):
        try: hashed=valid_password(password,password)
        except ValueError as exc: raise click.ClickException(str(exc))
        db=get_db();row=db.execute('SELECT id FROM people WHERE email=? AND password_hash IS NOT NULL',(email.strip().lower(),)).fetchone()
        if not row: raise click.ClickException('Conta não encontrada.')
        with db: db.execute('UPDATE people SET password_hash=?,auth_version=auth_version+1 WHERE id=?',(hashed,row['id']))
        click.echo('Senha redefinida; sessões anteriores invalidadas.')
    return app


if __name__=='__main__':
    from waitress import serve
    logging.basicConfig(level=logging.INFO)
    application=create_app()
    print('Security Residence V3 — http://127.0.0.1:5000 — Ctrl+C para encerrar')
    serve(application,host='127.0.0.1',port=5000,threads=4)
